"""
Zentrale Ladelogik für das „beste“ OCRResult mit bbox_data pro Seite.
Bevorzugt OLLAMA_VISION, dann PDF_NATIVE, sonst neuestes nach created_at.
"""

import json

from sqlalchemy import case
from sqlalchemy.orm import Session

from src.rotary_archiv.core.models import OCRResult, OCRSource


def get_best_ocr_result_with_bbox_for_page(
    db: Session, page_id: int
) -> OCRResult | None:
    """
    Hole das bevorzugte OCRResult mit bbox_data für eine Seite.
    Priorität: OLLAMA_VISION > PDF_NATIVE > neuestes (created_at).
    """
    return best_ocr_results_with_bbox_for_pages(db, [page_id]).get(page_id)


def best_ocr_results_with_bbox_for_pages(
    db: Session, page_ids: list[int]
) -> dict[int, OCRResult]:
    """Wie `get_best_ocr_result_with_bbox_for_page`, aber für viele Seiten.

    Eine Abfrage statt einer je Seite. Die Rangfolge je Seite ist identisch:
    sortiert nach Seite, dann Priorität, dann Alter -- und die erste Zeile
    je Seite ist die beste.

    Warum überhaupt gebündelt: der Volltextsuchendpunkt des Viewers ruft
    diese Abfrage für jede gelieferte Trefferseite auf. Bei 500 Seiten sind
    das 500 SELECTs, gemessen 1,5 s, von denen der Suchindex selbst 61 ms
    braucht. Der N+1 war dort der einzige Kostenfaktor.
    """
    if not page_ids:
        return {}
    source_priority = case(
        (OCRResult.source == OCRSource.OLLAMA_VISION, 0),
        (OCRResult.source == OCRSource.PDF_NATIVE, 1),
        else_=2,
    )
    zeilen = (
        db.query(OCRResult)
        .filter(
            OCRResult.document_page_id.in_(page_ids),
            OCRResult.bbox_data.isnot(None),
        )
        .order_by(
            OCRResult.document_page_id,
            source_priority.asc(),
            OCRResult.created_at.desc(),
        )
        .all()
    )
    bestes: dict[int, OCRResult] = {}
    for ocr_result in zeilen:
        # Sortiert -- die erste Zeile je Seite gewinnt.
        bestes.setdefault(ocr_result.document_page_id, ocr_result)
    return bestes


def get_pdf_native_text_for_page(db: Session, page_id: int) -> str | None:
    """
    Hole den nativen PDF-Seitentext (eine Box pro Seite) für Auto-Review.
    Returns None wenn kein PDF_NATIVE-Result mit bbox_data existiert.
    """
    ocr_result = (
        db.query(OCRResult)
        .filter(
            OCRResult.document_page_id == page_id,
            OCRResult.source == OCRSource.PDF_NATIVE,
            OCRResult.bbox_data.isnot(None),
        )
        .first()
    )
    if not ocr_result or not ocr_result.bbox_data:
        return None
    raw = ocr_result.bbox_data
    if isinstance(raw, list):
        bbox_data = raw
    elif isinstance(raw, str):
        try:
            bbox_data = json.loads(raw)
        except (TypeError, ValueError):
            return None
    else:
        return None
    if not bbox_data or not isinstance(bbox_data, list):
        return None
    text = bbox_data[0].get("text", "") if isinstance(bbox_data[0], dict) else ""
    return text.strip() or None
