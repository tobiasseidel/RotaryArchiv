"""Tests für die Admin-Seitenliste und den Page-Viewer.

Endpoints:
- GET /api/pages          -> alle Seiten aus PDFs (paginiert, filterbar)
- GET /api/pages/{id}/viewer -> Seitenbild + Boxen inkl. Review-Status
"""

import json

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from src.rotary_archiv.api.pages import require_page_view
from src.rotary_archiv.core.database import get_db
from src.rotary_archiv.core.models import (
    Base,
    BBox,
    Document,
    DocumentPage,
    DocumentStatus,
    DocumentUnit,
    ErschliessungsBox,
    OCRResult,
    OCRSource,
)
from src.rotary_archiv.main import app

client = TestClient(app)

IMAGE_W, IMAGE_H = 1000, 1414

_BBOX_DATA = [
    {  # 0: bestätigte Textbox
        "text": "Sitzungsbeginn",
        "bbox_pixel": [100, 141, 500, 200],
        "bbox": [0.1, 0.1, 0.5, 0.14],
        "review_status": "confirmed",
        "box_type": "ocr",
    },
    {  # 1: Halluzination (jenseits der Skala -> wird verworfen)
        "text": "Halluzination",
        "bbox_pixel": [5000, 5000, 6000, 6000],
        "review_status": "pending",
        "box_type": "ocr",
    },
    {  # 2: Ignore-Region
        "text": "",
        "bbox_pixel": [0, 0, 1000, 50],
        "review_status": "pending",
        "box_type": "ignore_region",
    },
    {  # 3: Notiz (Kommentar) -> wird aus der BBox-Tabelle gezeigt
        "text": "",
        "bbox_pixel": [100, 600, 500, 700],
        "review_status": None,
        "box_type": "note",
        "note_author": "Tobias Seidel",
        "note_text": "Randnotiz",
    },
    {  # 4: abgelehnte Textbox
        "text": "falsch erkannt",
        "bbox_pixel": [100, 900, 400, 950],
        "review_status": "rejected",
        "box_type": "ocr",
    },
]


@pytest.fixture(autouse=True)
def _db():
    """In-Memory-Datenbank + Auth-Override für die Dauer eines Tests."""
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine)()

    def _override_db():
        yield session

    app.dependency_overrides[get_db] = _override_db
    app.dependency_overrides[require_page_view] = lambda: None
    try:
        yield session
    finally:
        app.dependency_overrides.pop(get_db, None)
        app.dependency_overrides.pop(require_page_view, None)
        session.close()
        engine.dispose()


def _seed(db) -> dict:
    """Dokument 1 (3 Seiten) und Dokument 2 (1 Seite) + Units/Boxen."""
    doc1 = Document(
        filename="protokoll_1932.pdf",
        file_path="uploads/protokoll_1932.pdf",
        file_type="application/pdf",
        status=DocumentStatus.UPLOADED,
        title="Protokoll 1932",
    )
    doc2 = Document(
        filename="einladung.pdf",
        file_path="uploads/einladung.pdf",
        file_type="application/pdf",
        status=DocumentStatus.UPLOADED,
    )
    db.add_all([doc1, doc2])
    db.commit()

    pages = []
    for number in (1, 2, 3):
        page = DocumentPage(
            document_id=doc1.id,
            page_number=number,
            file_path=f"pages/{doc1.id}/{number}.png",
            file_type="png",
            is_extracted=True,
        )
        db.add(page)
        pages.append(page)
    page4 = DocumentPage(
        document_id=doc2.id,
        page_number=1,
        file_path="pages/x/1.png",
        file_type="png",
        is_extracted=True,
    )
    db.add(page4)
    db.commit()

    # Seite 1: OCR mit Boxen (PDF_NATIVE -> echte Pixel)
    ocr_bbox = OCRResult(
        document_id=doc1.id,
        document_page_id=pages[0].id,
        source=OCRSource.PDF_NATIVE,
        text="Sitzungsbeginn",
        bbox_data=json.dumps(_BBOX_DATA),
        image_width=IMAGE_W,
        image_height=IMAGE_H,
    )
    # Seite 2: OCR mit Boxen
    ocr_page2 = OCRResult(
        document_id=doc1.id,
        document_page_id=pages[1].id,
        source=OCRSource.PDF_NATIVE,
        text="Zweite Seite",
        bbox_data=json.dumps([_BBOX_DATA[0]]),
        image_width=IMAGE_W,
        image_height=IMAGE_H,
    )
    # Dokument 2 / Seite 4: OCR ohne Boxen
    ocr_plain = OCRResult(
        document_id=doc2.id,
        document_page_id=page4.id,
        source=OCRSource.TESSERACT,
        text="nur Text, keine Boxen",
    )
    db.add_all([ocr_bbox, ocr_page2, ocr_plain])
    db.commit()

    # Notiz + Entity-Box auf Seite 1
    db.add(
        BBox(
            ocr_result_id=ocr_bbox.id,
            page_id=pages[0].id,
            box_type="note",
            bbox_pixel=[100, 600, 500, 700],
            note_author="Tobias Seidel",
            note_text="Randnotiz",
            shared=True,
        )
    )
    db.add(
        ErschliessungsBox(
            document_page_id=pages[0].id,
            bbox=[0.1, 0.2, 0.3, 0.25],
            box_type="entity",
            entity_type="person",
            name="Heinrich Arnhold",
        )
    )

    # Unit aus den ersten zwei Seiten (Seite 3 bleibt unzugeordnet)
    db.add(DocumentUnit(document_id=doc1.id, page_ids=[pages[0].id, pages[1].id]))
    db.commit()

    return {
        "doc1": doc1,
        "doc2": doc2,
        "pages": pages,
        "page4": page4,
    }


@pytest.mark.api
@pytest.mark.unit
class TestPageList:
    def test_requires_login(self, _db):
        """Ohne Session gibt es 401 (Auth-Dependency greift)."""
        app.dependency_overrides.pop(require_page_view, None)
        try:
            response = client.get("/api/pages")
        finally:
            app.dependency_overrides[require_page_view] = lambda: None
        assert response.status_code == 401

    def test_lists_all_pages_including_without_ocr(self, _db):
        _seed(_db)

        response = client.get("/api/pages")
        assert response.status_code == 200
        data = response.json()

        assert data["total"] == 4
        assert len(data["pages"]) == 4

        by_id = {entry["id"]: entry for entry in data["pages"]}
        page3 = next(p for p in data["pages"] if p["page_number"] == 3)

        # Seite 3: kein OCR, kein BBox, keine Unit
        assert page3["has_ocr"] is False
        assert page3["has_bbox"] is False
        assert page3["assigned"] is False
        assert page3["unit_ids"] == []

        # Seite 2 des zweiten Dokuments: OCR ohne Boxen
        page4 = next(
            p for p in data["pages"] if p["document_filename"] == "einladung.pdf"
        )
        assert page4["has_ocr"] is True
        assert page4["has_bbox"] is False

        # OCR-Seiten sind markiert, Seite 1+2 gehören zur Unit
        assert any(entry["has_bbox"] for entry in data["pages"])
        assert all(entry["preview_url"] for entry in data["pages"])
        assert any(entry["assigned"] for entry in data["pages"])
        assert by_id  # Dict-Bau hat funktioniert

    def test_has_bbox_filter(self, _db):
        _seed(_db)

        with_bbox = client.get("/api/pages", params={"has_bbox": True}).json()
        without_bbox = client.get("/api/pages", params={"has_bbox": False}).json()

        assert with_bbox["total"] == 2
        assert all(entry["has_bbox"] for entry in with_bbox["pages"])
        assert without_bbox["total"] == 2
        assert all(not entry["has_bbox"] for entry in without_bbox["pages"])

    def test_has_ocr_filter(self, _db):
        _seed(_db)

        with_ocr = client.get("/api/pages", params={"has_ocr": True}).json()
        without_ocr = client.get("/api/pages", params={"has_ocr": False}).json()

        assert with_ocr["total"] == 3
        assert without_ocr["total"] == 1
        assert all(entry["has_ocr"] for entry in with_ocr["pages"])
        assert all(not entry["has_ocr"] for entry in without_ocr["pages"])

    def test_only_unassigned_filter(self, _db):
        _seed(_db)

        data = client.get("/api/pages", params={"only_unassigned": True}).json()

        assert data["total"] == 2  # Seite 3 (Dok. 1) + Seite 1 (Dok. 2)
        assert all(not entry["assigned"] for entry in data["pages"])

    def test_search_and_pagination(self, _db):
        _seed(_db)

        found = client.get("/api/pages", params={"q": "einladung"}).json()
        assert found["total"] == 1
        assert found["pages"][0]["document_filename"] == "einladung.pdf"
        assert found["pages"][0]["has_ocr"] is True

        page_a = client.get("/api/pages", params={"limit": 2, "offset": 0}).json()
        page_b = client.get("/api/pages", params={"limit": 2, "offset": 2}).json()
        assert page_a["total"] == page_b["total"] == 4
        assert len(page_a["pages"]) == 2
        assert len(page_b["pages"]) == 2
        ids_a = {entry["id"] for entry in page_a["pages"]}
        ids_b = {entry["id"] for entry in page_b["pages"]}
        assert not ids_a & ids_b

    def test_document_filter_and_sort(self, _db):
        seeded = _seed(_db)

        data = client.get(
            "/api/pages",
            params={"document_id": seeded["doc1"].id, "sort": "document"},
        ).json()
        assert data["total"] == 3
        assert [entry["page_number"] for entry in data["pages"]] == [1, 2, 3]
        assert all(
            entry["document_title"] == "Protokoll 1932" for entry in data["pages"]
        )

    def test_unknown_document_returns_empty(self, _db):
        _seed(_db)
        data = client.get("/api/pages", params={"document_id": 99999}).json()
        assert data["total"] == 0
        assert data["pages"] == []


@pytest.mark.api
@pytest.mark.unit
class TestPageViewer:
    def test_requires_login(self, _db):
        seeded = _seed(_db)
        page_id = seeded["pages"][0].id
        app.dependency_overrides.pop(require_page_view, None)
        try:
            response = client.get(f"/api/pages/{page_id}/viewer")
        finally:
            app.dependency_overrides[require_page_view] = lambda: None
        assert response.status_code == 401

    def test_returns_regions_with_status(self, _db):
        seeded = _seed(_db)
        page_id = seeded["pages"][0].id

        response = client.get(f"/api/pages/{page_id}/viewer")
        assert response.status_code == 200
        data = response.json()

        assert data["page_id"] == page_id
        assert data["document_id"] == seeded["doc1"].id
        assert data["document_title"] == "Protokoll 1932"
        assert data["page_number"] == 1
        assert data["image_url"] == f"/api/pages/{page_id}/preview"
        assert data["image_width"] == IMAGE_W
        assert data["image_height"] == IMAGE_H
        assert data["source"] == "pdf_native"
        assert data["ocr_count"] == 1
        assert data["total_boxes"] == len(_BBOX_DATA)
        assert data["dropped"] == 1  # Halluzination
        assert data["truncated"] is False

        # 2 Textboxen (confirmed/rejected) + 1 Ignore-Region + Notiz + Entity
        assert data["rendered"] == 5
        assert data["kind_counts"] == {
            "text": 2,
            "ignore": 1,
            "note": 1,
            "story": 0,
            "entity": 1,
        }
        assert data["status_counts"] == {"confirmed": 1, "pending": 1, "rejected": 1}

        regions = data["regions"]
        # Lesereihenfolge: y aufsteigend
        ys = [region["bbox"][1] for region in regions]
        assert ys == sorted(ys)

        confirmed = next(r for r in regions if r["status"] == "confirmed")
        assert confirmed["index"] == 0
        assert confirmed["kind"] == "text"
        assert confirmed["text"] == "Sitzungsbeginn"
        # PDF_NATIVE: bbox_pixel / Bildmaß (auf 6 Nachkommastellen gerundet)
        assert confirmed["bbox"] == [
            pytest.approx(100 / IMAGE_W, abs=1e-6),
            pytest.approx(141 / IMAGE_H, abs=1e-6),
            pytest.approx(500 / IMAGE_W, abs=1e-6),
            pytest.approx(200 / IMAGE_H, abs=1e-6),
        ]

        rejected = next(r for r in regions if r["status"] == "rejected")
        assert rejected["index"] == 4

        note = next(r for r in regions if r["kind"] == "note")
        assert note["author"] == "Tobias Seidel"
        assert note["index"] is None  # keine Review-Aktionen auf BBox-Notizen

        entity = next(r for r in regions if r["kind"] == "entity")
        assert entity["label"] == "Heinrich Arnhold"
        assert entity["bbox"] == [0.1, 0.2, 0.3, 0.25]

        # Alle Regionen liegen innerhalb 0..1
        for region in regions:
            x1, y1, x2, y2 = region["bbox"]
            assert 0.0 <= x1 < x2 <= 1.0
            assert 0.0 <= y1 < y2 <= 1.0

    def test_page_without_boxes(self, _db):
        seeded = _seed(_db)

        response = client.get(f"/api/pages/{seeded['page4'].id}/viewer")
        assert response.status_code == 200
        data = response.json()
        assert data["regions"] == []
        assert data["total_boxes"] == 0
        assert data["rendered"] == 0
        assert data["kind_counts"]["text"] == 0

    def test_unknown_page_is_404(self, _db):
        _seed(_db)
        response = client.get("/api/pages/99999/viewer")
        assert response.status_code == 404
