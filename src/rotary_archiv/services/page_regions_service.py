"""Page Regions Service - öffentliche Regions-Boxen pro Seite.

Liefert die datenbankseitig vorhandenen Boxen einer Seite in einer
redigierten Form für den Document-Viewer im User-Frontend:

- Text-Boxen (OCR) ohne interne Review-Status/Engine-Diffs
- geteilte Notizen (shared=True)
- Boxen publizierter Stories
- Erschließungs-Entity-Boxen (Personen-/Orts-Erwähnungen)

Koordinaten-Handling (wichtig, historisch gewachsen):
- OLLAMA_VISION (DeepSeek-OCR) liefert Koordinaten auf einer Skala, die der
  LÄNGSTEN BILDKANTE entspricht (max(image_width, image_height)), NICHT in
  Pixeln. Typische Seiten sind auf die lange Kante 1000 skaliert, es gibt
  aber auch Ergebnisse mit z.B. 1600x2304 (Skala 2304).
  Nachweis über 3.653 saubere OCR-Ergebnisse: max(Koordinate)/längste Kante
  liegt bei p99 <= 1.0; Querseiten (z.B. 1000x707) hätten mit Bildhöhe als
  Skala y-Werte > 1.
  (Der Admin-Leaflet-Faktor 0.7 ist die Näherung bildbreite/1.43 und trifft
  das nur bei Seitenbreite ~700px - Querseiten und unskalierte Seiten gehen
  dort falsch.)
- PDF_NATIVE liefert echte Pixel -> Normierung durch image_width/height.
- Gespeicherte "normalisierte" Werte (bbox) entstehen als pixel/Bildmaß,
  werden also um den Faktor bildmaß/skalenbasis korrigiert.
- Deutlich über der Skala liegende Boxen (Faktor > 1.1) sind Halluzinationen
  und werden verworfen; leichte Überläufe werden auf 0..1 begrenzt.
"""

from __future__ import annotations

import json

from sqlalchemy import or_
from sqlalchemy.orm import Session

from src.rotary_archiv.core.models import (
    BBox,
    Document,
    DocumentPage,
    DocumentUnit,
    ErschliessungsBox,
    OCRResult,
    OCRSource,
    Story,
)
from src.rotary_archiv.utils.ocr_result_loading import (
    get_best_ocr_result_with_bbox_for_page,
)

# ─── Constants ───────────────────────────────────────────────────────────────

LLM_COORD_SCALE = 1000.0  # Fallback, wenn keine Bildmaße vorliegen
MAX_REGIONS_PER_PAGE = 500  # Schutz vor Halluzinations-Stürmen (OCR >4000 Boxen)
_COORD_TOLERANCE = 1.1  # Werte darüber sind Halluzinationen und werden verworfen

_HIDDEN_BOX_TYPES = {"ignore_region", "region", "note"}  # note: nur via BBox-Tabelle
_HIDDEN_REVIEW_STATUSES = {"rejected", "ignored"}

_REGION_KINDS = ("text", "note", "story", "entity")


# ─── Exceptions ──────────────────────────────────────────────────────────────


class PageRegionsNotFoundError(Exception):
    """Keine öffentliche Unit oder Seite nicht Teil der Unit."""

    def __init__(self, unit_id: int, page_number: int):
        self.unit_id = unit_id
        self.page_number = page_number
        super().__init__(
            f"Keine öffentliche Seite {page_number} für Dokument {unit_id}"
        )


# ─── Helpers ─────────────────────────────────────────────────────────────────


def _name_to_slug(name: str) -> str:
    import re

    s = name.lower().strip()
    s = re.sub(r"[^a-z0-9\s-]", "", s)
    s = re.sub(r"[\s-]+", "-", s)
    return s.strip("-")


def _load_bbox_data(ocr_result: OCRResult | None) -> list[dict]:
    if not ocr_result or not ocr_result.bbox_data:
        return []
    raw = ocr_result.bbox_data
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except (TypeError, ValueError):
            return []
    if not isinstance(raw, list):
        return []
    return [item for item in raw if isinstance(item, dict)]


def _scale_for(ocr_result: OCRResult | None) -> tuple[float, float]:
    """Basis, durch die Koordinaten geteilt werden, um 0..1 zu erhalten."""
    if ocr_result is None:
        return (LLM_COORD_SCALE, LLM_COORD_SCALE)
    if ocr_result.source == OCRSource.OLLAMA_VISION:
        # DeepSeek-OCR: Skala = längste Kante (isotrop, beide Achsen).
        w = float(ocr_result.image_width or 0)
        h = float(ocr_result.image_height or 0)
        long_edge = max(w, h)
        if long_edge <= 0:
            return (LLM_COORD_SCALE, LLM_COORD_SCALE)
        return (long_edge, long_edge)
    if ocr_result.image_width and ocr_result.image_height:
        return (float(ocr_result.image_width), float(ocr_result.image_height))
    return (LLM_COORD_SCALE, LLM_COORD_SCALE)


def _page_ocr_context(db: Session, page: DocumentPage) -> OCRResult | None:
    """Bestes OCRResult mit bbox_data, sonst irgendein Result der Seite
    (für Bildmaße/Quelle, falls keine Boxen existieren)."""
    best = get_best_ocr_result_with_bbox_for_page(db, page.id)
    if best:
        return best
    return (
        db.query(OCRResult)
        .filter(OCRResult.document_page_id == page.id)
        .order_by(OCRResult.created_at.desc())
        .first()
    )


def _normalize_geometry(
    pixel: list | None,
    normalized: list | None,
    scale: tuple[float, float],
    dims: tuple[float, float],
) -> list[float] | None:
    """Rechnet Pixel- oder gespeicherte Normalwerte auf 0..1 (y von oben).

    - pixel: Koordinaten in der Skala `scale` (längste Kante bei OLLAMA_VISION,
      Bildmaße bei PDF_NATIVE).
    - normalized: gespeicherte Werte der Form pixel/bildmaß -> Faktor dims/scale.
    """
    scale_x, scale_y = scale
    if pixel and len(pixel) == 4:
        try:
            vals = [
                float(pixel[0]) / scale_x,
                float(pixel[1]) / scale_y,
                float(pixel[2]) / scale_x,
                float(pixel[3]) / scale_y,
            ]
        except (TypeError, ValueError):
            return None
    elif normalized and len(normalized) == 4:
        dim_x, dim_y = dims
        try:
            # gespeichert = pixel/bildmaß  =>  wahr = gespeichert * bildmaß/skala
            factor_x = (dim_x or scale_x) / scale_x
            factor_y = (dim_y or scale_y) / scale_y
            vals = [
                float(normalized[0]) * factor_x,
                float(normalized[1]) * factor_y,
                float(normalized[2]) * factor_x,
                float(normalized[3]) * factor_y,
            ]
        except (TypeError, ValueError):
            return None
    else:
        return None

    # Deutliche Überläufe sind Halluzinationen (OCR liefert teils 4x Skala).
    if min(vals) < -(_COORD_TOLERANCE - 1.0) or max(vals) > _COORD_TOLERANCE:
        return None
    x1, y1, x2, y2 = (max(0.0, min(v, 1.0)) for v in vals)
    if x2 - x1 < 1e-4 or y2 - y1 < 1e-4:
        return None
    return [round(x1, 6), round(y1, 6), round(x2, 6), round(y2, 6)]


def _dims_for(ocr_result: OCRResult | None) -> tuple[float, float]:
    if not ocr_result:
        return (0.0, 0.0)
    return (float(ocr_result.image_width or 0), float(ocr_result.image_height or 0))


def _bbox_ocr_context(bbox: BBox, fallback: OCRResult | None) -> OCRResult | None:
    if bbox.ocr_result is not None and (
        bbox.ocr_result.image_width or bbox.ocr_result.source
    ):
        return bbox.ocr_result
    return fallback


def _sort_key(region: dict) -> tuple[float, float]:
    bbox = region["bbox"]
    return (bbox[1], bbox[0])


# ─── Service ─────────────────────────────────────────────────────────────────


def get_page_regions(db: Session, unit_id: int, page_number: int) -> dict:
    """Redigierte Regions-Boxen einer Seite einer öffentlichen DocumentUnit."""
    unit = (
        db.query(DocumentUnit)
        .filter(
            DocumentUnit.id == unit_id,
            DocumentUnit.is_public.is_(True),
        )
        .first()
    )
    if not unit:
        raise PageRegionsNotFoundError(unit_id, page_number)

    page = None
    if unit.page_ids:
        page = (
            db.query(DocumentPage)
            .filter(
                DocumentPage.id.in_(unit.page_ids),
                DocumentPage.page_number == page_number,
            )
            .first()
        )
    if not page:
        raise PageRegionsNotFoundError(unit_id, page_number)

    ctx = _page_ocr_context(db, page)
    scale = _scale_for(ctx)
    dims = _dims_for(ctx)

    regions: list[dict] = []

    # ── Text-Boxen aus dem besten OCRResult (bbox_data JSON) ──
    ocr_result = get_best_ocr_result_with_bbox_for_page(db, page.id)
    if ocr_result:
        box_scale = _scale_for(ocr_result)
        box_dims = _dims_for(ocr_result)
        text_count = 0
        for idx, item in enumerate(_load_bbox_data(ocr_result)):
            if text_count >= MAX_REGIONS_PER_PAGE:
                # Halluzinations-Stürme (teils >4000 Boxen) für den Viewer kappen.
                break
            box_type = item.get("box_type") or "ocr"
            if box_type in _HIDDEN_BOX_TYPES:
                continue
            if (item.get("review_status") or "pending") in _HIDDEN_REVIEW_STATUSES:
                continue
            if item.get("persistent_multibox_region") or item.get("multibox_region"):
                continue
            text = (item.get("text") or "").strip()
            if not text:
                continue
            bbox = _normalize_geometry(
                pixel=item.get("bbox_pixel"),
                normalized=item.get("bbox"),
                scale=box_scale,
                dims=box_dims,
            )
            if not bbox:
                continue
            text_count += 1
            regions.append(
                {
                    "id": f"t{ocr_result.id}:{idx}",
                    "kind": "text",
                    "bbox": bbox,
                    "text": text,
                    "label": None,
                    "author": None,
                    "person_slug": None,
                    "story_slug": None,
                    "story_title": None,
                }
            )

    # ── Notizen & Story-Boxen aus der BBox-Tabelle ──
    ocr_ids = [
        row[0]
        for row in db.query(OCRResult.id)
        .filter(OCRResult.document_page_id == page.id)
        .all()
    ]
    note_query = db.query(BBox).filter(
        or_(BBox.page_id == page.id, BBox.ocr_result_id.in_(ocr_ids))
    )
    published_stories: dict[int, Story] = {}
    for bbox_row in note_query.all():
        if bbox_row.story_id:
            story = published_stories.get(bbox_row.story_id)
            if story is None:
                story = (
                    db.query(Story)
                    .filter(
                        Story.id == bbox_row.story_id,
                        Story.is_published.is_(True),
                    )
                    .first()
                )
                published_stories[bbox_row.story_id] = story
            if not story:
                continue
            kind = "story"
            story_slug = story.slug
            story_title = story.title
        elif bbox_row.box_type == "note" and bbox_row.shared:
            kind = "note"
            story_slug = None
            story_title = None
        else:
            continue

        row_ctx = _bbox_ocr_context(bbox_row, ctx)
        geometry = _normalize_geometry(
            pixel=bbox_row.bbox_pixel,
            normalized=bbox_row.bbox,
            scale=_scale_for(row_ctx),
            dims=_dims_for(row_ctx),
        )
        if not geometry:
            continue

        text = (bbox_row.note_text or bbox_row.text or "").strip() or None
        prefix = "s" if kind == "story" else "n"
        regions.append(
            {
                "id": f"{prefix}{bbox_row.id}",
                "kind": kind,
                "bbox": geometry,
                "text": text,
                "label": None,
                "author": bbox_row.note_author if kind == "note" else None,
                "person_slug": None,
                "story_slug": story_slug,
                "story_title": story_title,
            }
        )

    # ── Erschließungs-Entity-Boxen ──
    entity_boxes = (
        db.query(ErschliessungsBox)
        .filter(
            ErschliessungsBox.document_page_id == page.id,
            ErschliessungsBox.box_type == "entity",
        )
        .all()
    )
    for entity in entity_boxes:
        geometry = _normalize_geometry(
            pixel=None,
            normalized=entity.bbox,
            scale=scale,
            dims=dims,
        )
        if not geometry:
            continue
        name = (entity.name or "").strip() or None
        regions.append(
            {
                "id": f"e{entity.id}",
                "kind": "entity",
                "bbox": geometry,
                "text": None,
                "label": name,
                "author": None,
                "person_slug": _name_to_slug(name)
                if name and entity.entity_type == "person"
                else None,
                "story_slug": None,
                "story_title": None,
            }
        )

    regions.sort(key=_sort_key)

    counts = {kind: 0 for kind in _REGION_KINDS}
    for region in regions:
        counts[region["kind"]] += 1

    image_url = None
    if page.file_path and page.is_extracted:
        image_url = f"/scans/{page.document_id}/{page.page_number}.png"

    return {
        "page_id": page.id,
        "page_number": page.page_number,
        "document_id": page.document_id,
        "image_url": image_url,
        "counts": counts,
        "regions": regions,
    }


# ─── Admin-Viewer (ohne Redaktion) ──────────────────────────────────────────

MAX_ADMIN_REGIONS_PER_PAGE = 2000  # Schutz vor Halluzinations-Stürmen
DEFAULT_REVIEW_STATUS = "pending"

# Region-Künsten, die der Admin-Viewer zeigen kann
_ADMIN_REGION_KINDS = ("text", "ignore", "note", "story", "entity")


class PageViewerNotFoundError(Exception):
    """Die angefragte Seite existiert nicht."""

    def __init__(self, page_id: int):
        self.page_id = page_id
        super().__init__(f"Seite {page_id} nicht gefunden")


def _admin_region(
    *,
    id: str,
    source: str,
    index: int | None,
    kind: str,
    bbox: list[float],
    text: str | None = None,
    status: str | None = None,
    box_type: str | None = None,
    note_author: str | None = None,
    note_text: str | None = None,
    persistent: bool = False,
    label: str | None = None,
    author: str | None = None,
    story_slug: str | None = None,
    story_title: str | None = None,
    person_slug: str | None = None,
) -> dict:
    """Einheitliches Regions-Dict (Felder kompatibel zum public Viewer)."""
    return {
        "id": id,
        "source": source,
        "index": index,
        "kind": kind,
        "bbox": bbox,
        "text": text,
        "status": status,
        "box_type": box_type,
        "note_author": note_author,
        "note_text": note_text,
        "persistent": persistent,
        "label": label,
        "author": author,
        "story_slug": story_slug,
        "story_title": story_title,
        "person_slug": person_slug,
    }


def get_page_viewer(db: Session, page_id: int) -> dict:
    """Boxen einer Seite für den Admin-Page-Viewer.

    Anders als get_page_regions wird hier NICHT redigiert:

    - alle Boxen aus bbox_data, auch abgelehnte/ignorierte und
      Ignore-Regionen, inkl. review_status und bbox_index (für Review-API)
    - Notiz- und Story-Boxen aus der BBox-Tabelle (Quelle der Notizen,
      bbox_data enthält davon keine eigenen Einträge)
    - Erschließungs-Entity-Boxen

    Koordinaten werden wie im public Viewer auf 0..1 normiert (y von oben)
    und in Lesereihenfolge (oben→unten, links→rechts) sortiert.
    """
    page = db.query(DocumentPage).filter(DocumentPage.id == page_id).first()
    if not page:
        raise PageViewerNotFoundError(page_id)

    document = db.query(Document).filter(Document.id == page.document_id).first()

    page_ctx = _page_ocr_context(db, page)
    ocr_result = get_best_ocr_result_with_bbox_for_page(db, page.id)
    items = _load_bbox_data(ocr_result)

    regions: list[dict] = []
    kind_counts: dict[str, int] = {kind: 0 for kind in _ADMIN_REGION_KINDS}
    status_counts: dict[str, int] = {}
    dropped = 0
    truncated = False

    def _add(region: dict) -> None:
        kind_counts[region["kind"]] = kind_counts.get(region["kind"], 0) + 1
        regions.append(region)

    # ── Alle Boxen aus bbox_data (Review-Quelle) ──
    box_scale = _scale_for(ocr_result)
    box_dims = _dims_for(ocr_result)
    for idx, item in enumerate(items):
        box_type = item.get("box_type") or "ocr"
        if box_type == "note":
            # Notizen kommen aus der BBox-Tabelle (public-Konvention),
            # dort stehen Autor/Datum vollständiger.
            continue

        if len(regions) >= MAX_ADMIN_REGIONS_PER_PAGE:
            truncated = True
            break

        status = str(item.get("review_status") or DEFAULT_REVIEW_STATUS)

        geometry = _normalize_geometry(
            pixel=item.get("bbox_pixel"),
            normalized=item.get("bbox"),
            scale=box_scale,
            dims=box_dims,
        )
        if not geometry:
            dropped += 1
            continue

        # Status nur für tatsächlich gezeigte Boxen zählen, damit die
        # Filter-Zähler im Viewer exakt zu den sichtbaren Boxen passen.
        status_counts[status] = status_counts.get(status, 0) + 1

        kind = "ignore" if box_type in ("ignore_region", "region") else "text"
        _add(
            _admin_region(
                id=f"b{idx}",
                source="bbox_data",
                index=idx,
                kind=kind,
                bbox=geometry,
                text=(item.get("text") or "").strip() or None,
                status=status,
                box_type=box_type,
                note_author=item.get("note_author"),
                note_text=item.get("note_text"),
                persistent=bool(
                    item.get("persistent_multibox_region")
                    or item.get("multibox_region")
                ),
            )
        )

    # ── Notiz- und Story-Boxen aus der BBox-Tabelle ──
    ocr_ids = [
        row[0]
        for row in db.query(OCRResult.id)
        .filter(OCRResult.document_page_id == page.id)
        .all()
    ]
    note_query = db.query(BBox).filter(
        or_(BBox.page_id == page.id, BBox.ocr_result_id.in_(ocr_ids))
    )
    stories: dict[int, Story | None] = {}
    for bbox_row in note_query.all():
        if bbox_row.box_type != "note" and not bbox_row.story_id:
            continue  # ocr/ignore_region-Duplikate zu bbox_data
        if len(regions) >= MAX_ADMIN_REGIONS_PER_PAGE:
            truncated = True
            break

        row_ctx = _bbox_ocr_context(bbox_row, page_ctx)
        geometry = _normalize_geometry(
            pixel=bbox_row.bbox_pixel,
            normalized=bbox_row.bbox,
            scale=_scale_for(row_ctx),
            dims=_dims_for(row_ctx),
        )
        if not geometry:
            dropped += 1
            continue

        story = None
        if bbox_row.story_id:
            if bbox_row.story_id not in stories:
                stories[bbox_row.story_id] = (
                    db.query(Story).filter(Story.id == bbox_row.story_id).first()
                )
            story = stories[bbox_row.story_id]

        text = (bbox_row.note_text or bbox_row.text or "").strip() or None
        _add(
            _admin_region(
                id=f"n{bbox_row.id}",
                source="bbox",
                index=None,
                kind="story" if story else "note",
                bbox=geometry,
                text=text,
                status=None,
                box_type=bbox_row.box_type,
                note_author=bbox_row.note_author,
                note_text=bbox_row.note_text,
                author=bbox_row.note_author,
                story_slug=story.slug if story else None,
                story_title=story.title if story else None,
                label=story.title if story else None,
            )
        )

    # ── Erschließungs-Entity-Boxen ──
    entity_boxes = (
        db.query(ErschliessungsBox)
        .filter(
            ErschliessungsBox.document_page_id == page.id,
            ErschliessungsBox.box_type == "entity",
        )
        .all()
    )
    for entity in entity_boxes:
        if len(regions) >= MAX_ADMIN_REGIONS_PER_PAGE:
            truncated = True
            break
        geometry = _normalize_geometry(
            pixel=None,
            normalized=entity.bbox,
            scale=_scale_for(page_ctx),
            dims=_dims_for(page_ctx),
        )
        if not geometry:
            dropped += 1
            continue
        name = (entity.name or "").strip() or None
        _add(
            _admin_region(
                id=f"e{entity.id}",
                source="entity",
                index=None,
                kind="entity",
                bbox=geometry,
                text=None,
                label=name,
                person_slug=_name_to_slug(name)
                if name and entity.entity_type == "person"
                else None,
            )
        )

    regions.sort(key=_sort_key)

    image_width = int((page_ctx.image_width or 0) if page_ctx else 0)
    image_height = int((page_ctx.image_height or 0) if page_ctx else 0)
    source = None
    if ocr_result is not None and ocr_result.source is not None:
        source = getattr(ocr_result.source, "value", str(ocr_result.source))
    ocr_count = (
        db.query(OCRResult.id).filter(OCRResult.document_page_id == page.id).count()
    )

    return {
        "page_id": page.id,
        "document_id": page.document_id,
        "document_title": (document.title or document.filename) if document else "",
        "page_number": page.page_number,
        "image_url": f"/api/pages/{page.id}/preview",
        "image_width": image_width,
        "image_height": image_height,
        "deskew_angle": page.deskew_angle,
        "source": source,
        "ocr_count": ocr_count,
        "total_boxes": len(items),
        "rendered": len(regions),
        "dropped": dropped,
        "truncated": truncated,
        "kind_counts": kind_counts,
        "status_counts": status_counts,
        "regions": regions,
    }
