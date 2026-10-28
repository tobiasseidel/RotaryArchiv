"""Ortsaufklaerung fuer Notiz-Boxen -- gebuendelt statt je Note.

Beide Story-Endpunkte (`/api/stories/{id}` und `/api/v1/stories/{slug}`)
brauchen pro verknuepfter Note dieselbe Auskunft: auf welcher Seite liegt sie,
in welchem Dokument, mit welcher Seitennummer. Die naive Umsetzung fragt das
pro Note einzeln ab -- zwei bis drei SELECTs je Note, also N+1.

Seit Schritt 1 steht `bboxes.page_id` gefuellt, deshalb genuegt eine Abfrage
ueber `DocumentPage`. Der alte Umweg ueber `ocr_results` bleibt als
Rueckfallebene erhalten: `page_id` ist nullable, persoenliche Notizen ohne
OCR-Bezug haben keine, und die Migration, die es fuellt, kann auf einer
Bestands-Instanz fehlschlagen -- ohne Rueckfallebene wuerde dann jede Note
ihre Seitenangabe verlieren, ohne dass jemandem eine Meldung auffiele.
"""

from typing import NamedTuple

from sqlalchemy.orm import Session

from src.rotary_archiv.core.models import BBox, DocumentPage, OCRResult


class Ort(NamedTuple):
    """Wo eine Box liegt. Alle Felder koennen None sein."""

    page_id: int | None
    document_id: int | None
    page_number: int | None


OHNE_ORT = Ort(None, None, None)


def note_orte(db: Session, bboxes: list[BBox]) -> dict[int, Ort]:
    """Mappt bbox_id -> Ort in hoechstens zwei Abfragen.

    Rueckfaellt auf ``OHNE_ORT`` fuer Boxen ohne Seitenbezug, damit die
    Aufrufer nicht jedes Mal pruefen muessen, ob eine Note aufgelost werden
    konnte.
    """
    if not bboxes:
        return {}

    orte: dict[int, Ort] = {}

    # Schritt 1: page_id ist gefuellt -- eine Abfrage traegt alle Notes.
    page_ids = {b.page_id for b in bboxes if b.page_id is not None}
    seiteje_id: dict[int, tuple[int | None, int | None]] = {}
    if page_ids:
        for page_id, document_id, page_number in db.query(
            DocumentPage.id, DocumentPage.document_id, DocumentPage.page_number
        ).filter(DocumentPage.id.in_(page_ids)):
            seiteje_id[page_id] = (document_id, page_number)
    for bbox in bboxes:
        if bbox.page_id is not None:
            dokument, seite = seiteje_id.get(bbox.page_id, (None, None))
            orte[bbox.id] = Ort(bbox.page_id, dokument, seite)

    # Rueckfallebene fuer Boxen ohne page_id (persoenliche Notiz ohne OCR-Bezug
    # oder Migration noch nicht gelaufen). Einziger Zweck: dieselbe Information
    # wie bisher liefern, nur gebuendelt.
    offen = [b.id for b in bboxes if b.page_id is None]
    if offen:
        for bbox_id, page_id, document_id, page_number in (
            db.query(
                BBox.id,
                DocumentPage.id,
                DocumentPage.document_id,
                DocumentPage.page_number,
            )
            .join(OCRResult, OCRResult.id == BBox.ocr_result_id)
            .join(DocumentPage, DocumentPage.id == OCRResult.document_page_id)
            .filter(BBox.id.in_(offen))
        ):
            orte[bbox_id] = Ort(page_id, document_id, page_number)

    for bbox in bboxes:
        orte.setdefault(bbox.id, OHNE_ORT)
    return orte
