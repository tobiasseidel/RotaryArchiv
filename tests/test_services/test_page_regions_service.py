"""Tests für page_regions_service - public regions für den Document-Viewer.

TDD: Tests beschreiben zuerst das Verhalten des neuen /api/v1 Regions-Endpoints.
"""

from datetime import datetime

import pytest

from src.rotary_archiv.core.models import (
    BBox,
    Document,
    DocumentPage,
    DocumentStatus,
    DocumentUnit,
    ErschliessungsBox,
    OCRResult,
    OCRSource,
    Story,
)
from src.rotary_archiv.services.page_regions_service import (
    PageRegionsNotFoundError,
    get_page_regions,
)

# ─── Fixtures / Helfer ──────────────────────────────────────────────────────


def _make_doc(db, filename="protokoll.pdf"):
    doc = Document(
        filename=filename,
        file_path=f"/data/{filename}",
        file_type="application/pdf",
        status=DocumentStatus.UPLOADED,
        is_composite=0,
    )
    db.add(doc)
    db.commit()
    db.refresh(doc)
    return doc


def _make_page(db, doc, page_number=1, extracted=True):
    page = DocumentPage(
        document_id=doc.id,
        page_number=page_number,
        file_path=f"scans/{doc.id}/{page_number}.png" if extracted else None,
        file_type="png",
        is_extracted=extracted,
    )
    db.add(page)
    db.commit()
    db.refresh(page)
    return page


def _make_unit(db, doc, page_ids, public=True, title="Protokoll"):
    unit = DocumentUnit(
        document_id=doc.id,
        page_ids=page_ids,
        title=title,
        is_public=public,
        persons=[],
        date=datetime(1931, 5, 12),
    )
    db.add(unit)
    db.commit()
    db.refresh(unit)
    return unit


def _make_ocr(
    db,
    doc,
    page,
    bbox_data,
    source=OCRSource.OLLAMA_VISION,
    image_width=694,
    image_height=1000,
):
    ocr = OCRResult(
        document_id=doc.id,
        document_page_id=page.id,
        source=source,
        text="irgendwas",
        bbox_data=bbox_data,
        image_width=image_width,
        image_height=image_height,
    )
    db.add(ocr)
    db.commit()
    db.refresh(ocr)
    return ocr


def _box(text="Zeile", pixel=(500, 100, 900, 200), box_type=None, review=None, **extra):
    item = {
        "text": text,
        "bbox": [0.1, 0.1, 0.9, 0.9],
        "bbox_pixel": list(pixel),
    }
    if box_type:
        item["box_type"] = box_type
    if review:
        item["review_status"] = review
    item.update(extra)
    return item


# ─── Fundamentals ───────────────────────────────────────────────────────────


@pytest.mark.unit
class TestPageRegionsNotFound:
    def test_unknown_unit(self, db_session):
        with pytest.raises(PageRegionsNotFoundError):
            get_page_regions(db_session, unit_id=9999, page_number=1)

    def test_private_unit_is_not_public(self, db_session):
        doc = _make_doc(db_session)
        page = _make_page(db_session, doc)
        _make_unit(db_session, doc, [page.id], public=False)
        unit_id = db_session.query(DocumentUnit).first().id
        with pytest.raises(PageRegionsNotFoundError):
            get_page_regions(db_session, unit_id=unit_id, page_number=1)

    def test_page_number_not_in_unit(self, db_session):
        doc = _make_doc(db_session)
        page = _make_page(db_session, doc)
        unit = _make_unit(db_session, doc, [page.id])
        with pytest.raises(PageRegionsNotFoundError):
            get_page_regions(db_session, unit_id=unit.id, page_number=7)


# ─── Text-Boxen (OCR) ───────────────────────────────────────────────────────


@pytest.mark.unit
class TestTextRegions:
    def test_text_boxes_normalized_by_1000_scale(self, db_session):
        """OLLAMA_VISION-Koordinaten liegen auf 0-1000-Skala, nicht in Pixeln."""
        doc = _make_doc(db_session)
        page = _make_page(db_session, doc)
        unit = _make_unit(db_session, doc, [page.id])
        _make_ocr(
            db_session,
            doc,
            page,
            [_box("Sitzungsbeginn", pixel=[500, 100, 900, 200])],
        )

        result = get_page_regions(db_session, unit_id=unit.id, page_number=1)
        regions = result["regions"]
        assert len(regions) == 1
        assert regions[0]["kind"] == "text"
        assert regions[0]["text"] == "Sitzungsbeginn"
        # 500/1000, 100/1000, 900/1000, 200/1000 - NICHT geteilt durch 694/1000
        assert regions[0]["bbox"] == pytest.approx([0.5, 0.1, 0.9, 0.2])

    def test_pdf_native_boxes_use_pixel_dimensions(self, db_session):
        """PDF_NATIVE liefert echte Pixel -> Normierung durch Bildmaße."""
        doc = _make_doc(db_session)
        page = _make_page(db_session, doc)
        unit = _make_unit(db_session, doc, [page.id])
        _make_ocr(
            db_session,
            doc,
            page,
            [_box("Beschluss", pixel=[130, 194, 653, 968])],
            source=OCRSource.PDF_NATIVE,
            image_width=1306,
            image_height=1937,
        )

        result = get_page_regions(db_session, unit_id=unit.id, page_number=1)
        region = result["regions"][0]
        expected = [
            130 / 1306,
            194 / 1937,
            653 / 1306,
            968 / 1937,
        ]
        assert region["bbox"] == pytest.approx(expected, abs=1e-6)

    def test_rejected_and_ignored_boxes_are_hidden(self, db_session):
        doc = _make_doc(db_session)
        page = _make_page(db_session, doc)
        unit = _make_unit(db_session, doc, [page.id])
        _make_ocr(
            db_session,
            doc,
            page,
            [
                _box("gut", pixel=[10, 10, 100, 40]),
                _box("schlecht", pixel=[10, 50, 100, 80], review="rejected"),
                _box("egal", pixel=[10, 90, 100, 120], review="ignored"),
            ],
        )

        result = get_page_regions(db_session, unit_id=unit.id, page_number=1)
        texts = [r["text"] for r in result["regions"]]
        assert texts == ["gut"]

    def test_ignore_regions_are_hidden(self, db_session):
        doc = _make_doc(db_session)
        page = _make_page(db_session, doc)
        unit = _make_unit(db_session, doc, [page.id])
        _make_ocr(
            db_session,
            doc,
            page,
            [
                _box("", pixel=[10, 10, 100, 40], box_type="ignore_region"),
                _box("Text", pixel=[10, 50, 100, 80]),
            ],
        )

        result = get_page_regions(db_session, unit_id=unit.id, page_number=1)
        assert len(result["regions"]) == 1
        assert result["regions"][0]["kind"] == "text"

    def test_empty_text_boxes_are_skipped(self, db_session):
        doc = _make_doc(db_session)
        page = _make_page(db_session, doc)
        unit = _make_unit(db_session, doc, [page.id])
        _make_ocr(
            db_session,
            doc,
            page,
            [_box("", pixel=[10, 10, 100, 40]), _box("   ", pixel=[10, 50, 100, 80])],
        )

        result = get_page_regions(db_session, unit_id=unit.id, page_number=1)
        assert result["regions"] == []
        assert result["counts"]["text"] == 0

    def test_out_of_range_coords_are_clamped(self, db_session):
        """Leicht überlaufende Koordinaten werden auf 0..1 begrenzt."""
        doc = _make_doc(db_session)
        page = _make_page(db_session, doc)
        unit = _make_unit(db_session, doc, [page.id])
        _make_ocr(
            db_session,
            doc,
            page,
            [_box("über Rand", pixel=[100, 100, 1050, 1050])],
        )

        result = get_page_regions(db_session, unit_id=unit.id, page_number=1)
        bbox = result["regions"][0]["bbox"]
        assert max(bbox) <= 1.0
        assert min(bbox) >= 0.0
        assert bbox[2] == 1.0 and bbox[3] == 1.0  # wurde wirklich begrenzt

    def test_garbage_boxes_are_dropped(self, db_session):
        """Koordinaten weit jenseits der Skala sind Halluzinationen."""
        doc = _make_doc(db_session)
        page = _make_page(db_session, doc)
        unit = _make_unit(db_session, doc, [page.id])
        _make_ocr(
            db_session,
            doc,
            page,
            [
                _box("Quatsch", pixel=[100, 100, 4200, 3100]),
                _box("okay", pixel=[100, 100, 600, 300]),
            ],
        )

        result = get_page_regions(db_session, unit_id=unit.id, page_number=1)
        assert [r["text"] for r in result["regions"]] == ["okay"]

    def test_scale_is_the_long_edge(self, db_session):
        """Seiten mit abweichenden Maßen (z.B. 1600x2304) nutzen die lange Kante."""
        doc = _make_doc(db_session)
        page = _make_page(db_session, doc)
        unit = _make_unit(db_session, doc, [page.id])
        _make_ocr(
            db_session,
            doc,
            page,
            [_box("Kopfzeile", pixel=[866, 157, 1606, 194])],
            image_width=1600,
            image_height=2304,
        )

        result = get_page_regions(db_session, unit_id=unit.id, page_number=1)
        region = result["regions"][0]
        expected = [866 / 2304, 157 / 2304, 1606 / 2304, 194 / 2304]
        assert region["bbox"] == pytest.approx(expected, abs=1e-6)

    def test_flooded_page_is_capped(self, db_session):
        """Halluzinations-Stürme werden auf MAX_REGIONS_PER_PAGE begrenzt."""
        from src.rotary_archiv.services.page_regions_service import (
            MAX_REGIONS_PER_PAGE,
        )

        doc = _make_doc(db_session)
        page = _make_page(db_session, doc)
        unit = _make_unit(db_session, doc, [page.id])
        boxes = [
            _box(f"zeile {i}", pixel=[10, 10 + i, 600, 40 + i])
            for i in range(MAX_REGIONS_PER_PAGE + 100)
        ]
        _make_ocr(db_session, doc, page, boxes)

        result = get_page_regions(db_session, unit_id=unit.id, page_number=1)
        assert len(result["regions"]) == MAX_REGIONS_PER_PAGE

    def test_degenerate_boxes_are_skipped(self, db_session):
        doc = _make_doc(db_session)
        page = _make_page(db_session, doc)
        unit = _make_unit(db_session, doc, [page.id])
        _make_ocr(
            db_session,
            doc,
            page,
            [_box("null", pixel=[100, 100, 100, 100])],
        )

        result = get_page_regions(db_session, unit_id=unit.id, page_number=1)
        assert result["regions"] == []

    def test_review_fields_are_never_exposed(self, db_session):
        """Public-API darf keine internen Review-Felder preisgeben."""
        doc = _make_doc(db_session)
        page = _make_page(db_session, doc)
        unit = _make_unit(db_session, doc, [page.id])
        _make_ocr(
            db_session,
            doc,
            page,
            [
                _box(
                    "Text",
                    pixel=[10, 10, 100, 40],
                    review="confirmed",
                    reviewed_by="admin",
                    ocr_results={"tesseract": "anderer text"},
                    differences=["a != b"],
                )
            ],
        )

        region = get_page_regions(db_session, unit_id=unit.id, page_number=1)[
            "regions"
        ][0]
        assert set(region.keys()) <= {
            "id",
            "kind",
            "bbox",
            "text",
            "label",
            "author",
            "person_slug",
            "story_slug",
            "story_title",
        }


# ─── Notizen ────────────────────────────────────────────────────────────────


@pytest.mark.unit
class TestNoteRegions:
    def _note(self, db, ocr, shared, text="Hinweis", pixel=(200, 300, 600, 360)):
        note = BBox(
            ocr_result_id=ocr.id,
            box_type="note",
            note_text=text,
            note_author="editor",
            shared=shared,
            bbox_pixel=list(pixel),
            bbox=[0.1, 0.1, 0.9, 0.9],
        )
        db.add(note)
        db.commit()
        db.refresh(note)
        return note

    def test_shared_note_is_included(self, db_session):
        doc = _make_doc(db_session)
        page = _make_page(db_session, doc)
        unit = _make_unit(db_session, doc, [page.id])
        ocr = _make_ocr(db_session, doc, page, [_box()])
        note = self._note(db_session, ocr, shared=True)

        result = get_page_regions(db_session, unit_id=unit.id, page_number=1)
        notes = [r for r in result["regions"] if r["kind"] == "note"]
        assert len(notes) == 1
        assert notes[0]["text"] == "Hinweis"
        assert notes[0]["id"] == f"n{note.id}"
        # 200/1000 auf der 0-1000-Skala
        assert notes[0]["bbox"] == pytest.approx([0.2, 0.3, 0.6, 0.36])

    def test_private_note_is_excluded(self, db_session):
        doc = _make_doc(db_session)
        page = _make_page(db_session, doc)
        unit = _make_unit(db_session, doc, [page.id])
        ocr = _make_ocr(db_session, doc, page, [_box()])
        self._note(db_session, ocr, shared=False, text="nur für mich")

        result = get_page_regions(db_session, unit_id=unit.id, page_number=1)
        assert all(r["kind"] != "note" for r in result["regions"])

    def test_note_without_geometry_is_excluded(self, db_session):
        doc = _make_doc(db_session)
        page = _make_page(db_session, doc)
        unit = _make_unit(db_session, doc, [page.id])
        ocr = _make_ocr(db_session, doc, page, [_box()])
        note = BBox(
            ocr_result_id=ocr.id,
            box_type="note",
            note_text="textlos auf der Seite",
            shared=True,
        )
        db_session.add(note)
        db_session.commit()

        result = get_page_regions(db_session, unit_id=unit.id, page_number=1)
        assert all(r["kind"] != "note" for r in result["regions"])


# ─── Story-Boxen ────────────────────────────────────────────────────────────


@pytest.mark.unit
class TestStoryRegions:
    def test_published_story_box_is_included(self, db_session):
        doc = _make_doc(db_session)
        page = _make_page(db_session, doc)
        unit = _make_unit(db_session, doc, [page.id])
        ocr = _make_ocr(db_session, doc, page, [_box()])
        story = Story(
            slug="gruendung",
            title="Die Gründung",
            is_published=True,
            body="...",
        )
        db_session.add(story)
        db_session.commit()
        db_session.refresh(story)

        box = BBox(
            ocr_result_id=ocr.id,
            box_type="note",
            story_id=story.id,
            note_text="Hier wurde gegründet",
            shared=False,
            bbox_pixel=[300, 400, 700, 470],
        )
        db_session.add(box)
        db_session.commit()
        db_session.refresh(box)

        result = get_page_regions(db_session, unit_id=unit.id, page_number=1)
        stories = [r for r in result["regions"] if r["kind"] == "story"]
        assert len(stories) == 1
        assert stories[0]["story_slug"] == "gruendung"
        assert stories[0]["story_title"] == "Die Gründung"
        assert stories[0]["id"] == f"s{box.id}"

    def test_unpublished_story_box_is_excluded(self, db_session):
        doc = _make_doc(db_session)
        page = _make_page(db_session, doc)
        unit = _make_unit(db_session, doc, [page.id])
        ocr = _make_ocr(db_session, doc, page, [_box()])
        story = Story(
            slug="entwurf",
            title="Entwurf",
            is_published=False,
            body="...",
        )
        db_session.add(story)
        db_session.commit()
        db_session.refresh(story)
        db_session.add(
            BBox(
                ocr_result_id=ocr.id,
                box_type="note",
                story_id=story.id,
                note_text="noch nicht fertig",
                bbox_pixel=[300, 400, 700, 470],
            )
        )
        db_session.commit()

        result = get_page_regions(db_session, unit_id=unit.id, page_number=1)
        assert all(r["kind"] != "story" for r in result["regions"])


# ─── Erschließungs-Boxen ────────────────────────────────────────────────────


@pytest.mark.unit
class TestEntityRegions:
    def test_entity_box_with_person_slug(self, db_session):
        doc = _make_doc(db_session)
        page = _make_page(db_session, doc)
        unit = _make_unit(db_session, doc, [page.id])
        _make_ocr(db_session, doc, page, [_box()])
        db_session.add(
            ErschliessungsBox(
                document_page_id=page.id,
                box_type="entity",
                entity_type="person",
                name="Max Mustermann",
                # gespeichert als pixel/dims (wie vom Admin-Viewer erzeugt)
                bbox=[0.4, 0.467, 0.73, 0.481],
            )
        )
        db_session.commit()

        result = get_page_regions(db_session, unit_id=unit.id, page_number=1)
        entities = [r for r in result["regions"] if r["kind"] == "entity"]
        assert len(entities) == 1
        assert entities[0]["label"] == "Max Mustermann"
        assert entities[0]["person_slug"] == "max-mustermann"

    def test_entity_box_without_name_has_no_slug(self, db_session):
        doc = _make_doc(db_session)
        page = _make_page(db_session, doc)
        unit = _make_unit(db_session, doc, [page.id])
        _make_ocr(db_session, doc, page, [_box()])
        db_session.add(
            ErschliessungsBox(
                document_page_id=page.id,
                box_type="entity",
                entity_type="place",
                name=None,
                bbox=[0.4, 0.467, 0.73, 0.481],
            )
        )
        db_session.commit()

        result = get_page_regions(db_session, unit_id=unit.id, page_number=1)
        entities = [r for r in result["regions"] if r["kind"] == "entity"]
        assert len(entities) == 1
        assert entities[0]["person_slug"] is None


# ─── Response-Shape ─────────────────────────────────────────────────────────


@pytest.mark.unit
class TestResponseShape:
    def test_meta_fields(self, db_session):
        doc = _make_doc(db_session)
        page = _make_page(db_session, doc)
        unit = _make_unit(db_session, doc, [page.id])
        _make_ocr(db_session, doc, page, [_box("Text", pixel=[10, 10, 900, 900])])

        result = get_page_regions(db_session, unit_id=unit.id, page_number=1)
        assert result["page_id"] == page.id
        assert result["page_number"] == 1
        assert result["document_id"] == doc.id
        assert result["image_url"] == f"/scans/{doc.id}/1.png"
        assert result["counts"] == {"text": 1, "note": 0, "story": 0, "entity": 0}

    def test_image_url_none_when_not_extracted(self, db_session):
        doc = _make_doc(db_session)
        page = _make_page(db_session, doc, extracted=False)
        unit = _make_unit(db_session, doc, [page.id])
        _make_ocr(db_session, doc, page, [_box("Text", pixel=[10, 10, 900, 900])])

        result = get_page_regions(db_session, unit_id=unit.id, page_number=1)
        assert result["image_url"] is None

    def test_no_ocr_result_yields_empty_regions(self, db_session):
        doc = _make_doc(db_session)
        page = _make_page(db_session, doc)
        unit = _make_unit(db_session, doc, [page.id])

        result = get_page_regions(db_session, unit_id=unit.id, page_number=1)
        assert result["regions"] == []
        assert result["counts"] == {"text": 0, "note": 0, "story": 0, "entity": 0}

    def test_region_ids_are_stable_and_unique(self, db_session):
        doc = _make_doc(db_session)
        page = _make_page(db_session, doc)
        unit = _make_unit(db_session, doc, [page.id])
        _make_ocr(
            db_session,
            doc,
            page,
            [_box("a", pixel=[10, 10, 100, 40]), _box("b", pixel=[10, 50, 100, 80])],
        )

        first = get_page_regions(db_session, unit_id=unit.id, page_number=1)
        second = get_page_regions(db_session, unit_id=unit.id, page_number=1)
        ids1 = [r["id"] for r in first["regions"]]
        ids2 = [r["id"] for r in second["regions"]]
        assert ids1 == ids2
        assert len(set(ids1)) == len(ids1)
