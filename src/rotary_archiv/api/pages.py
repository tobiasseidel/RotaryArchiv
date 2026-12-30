"""
API Endpoints für Dokument-Seiten
"""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import json
import logging
import os
from pathlib import Path
import tempfile
import traceback

from fastapi import APIRouter, Depends, HTTPException, Query, status
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel
from sqlalchemy import String, cast, func, or_
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

try:
    from PIL import Image

    PIL_AVAILABLE = True
except ImportError:
    PIL_AVAILABLE = False

from src.rotary_archiv.api.auth import require_permission
from src.rotary_archiv.api.schemas import (
    OCRResultResponse,
    PageInspectResponse,
    PageListEntry,
    PageListResponse,
    PageSearchHit,
    PageSearchPage,
    PageSearchResponse,
    PageViewerResponse,
)
from src.rotary_archiv.config import settings
from src.rotary_archiv.core.database import get_db
from src.rotary_archiv.core.models import (
    Document,
    DocumentPage,
    DocumentStatus,
    DocumentUnit,
    OCRJob,
    OCRJobStatus,
    OCRResult,
    Story,
)
from src.rotary_archiv.core.permissions import Permissions
from src.rotary_archiv.services import word_search
from src.rotary_archiv.services.page_regions_service import (
    PageViewerNotFoundError,
    _load_bbox_data,
)
from src.rotary_archiv.services.page_regions_service import (
    get_page_viewer as build_page_viewer_data,
)
from src.rotary_archiv.utils.bbox_reading_order import sort_bboxes_reading_order
from src.rotary_archiv.utils.file_handler import get_file_path
from src.rotary_archiv.utils.image_utils import deskew_image, detect_skew_angle
from src.rotary_archiv.utils.ocr_result_loading import (
    best_ocr_results_with_bbox_for_pages,
    get_best_ocr_result_with_bbox_for_page,
)
from src.rotary_archiv.utils.pdf_export import (
    DEFAULT_TEXT_OPACITY,
    EXPORT_DPI,
    REPORTLAB_AVAILABLE,
    build_page_pdf,
)
from src.rotary_archiv.utils.pdf_splitter import PDF2IMAGE_AVAILABLE, PDFSplitter
from src.rotary_archiv.utils.pdf_utils import extract_page_as_image

router = APIRouter(prefix="/api/pages", tags=["pages"])

# Seiten-Viewer & Seitenliste sind nur nach Login erreichbar (admin/editor/viewer).
require_page_view = require_permission(Permissions.PAGE_VIEW)


class MergePagesRequest(BaseModel):
    """Request für Seiten-Zusammenführung"""

    page_ids: list[int]
    title: str | None = None


class ExportPdfRequest(BaseModel):
    """Request für mehrseitigen PDF-Export (stellt Job in Queue)."""

    page_ids: list[int]


class ExportPdfJobResponse(BaseModel):
    """Response nach Anlegen eines PDF-Export-Jobs."""

    job_id: int
    status: str
    message: str


class ExportJobListItem(BaseModel):
    """Ein Eintrag in der Liste der PDF-Export-Jobs."""

    id: int
    status: str
    progress: float
    current_step: str | None
    created_at: str
    completed_at: str | None
    page_count: int
    has_output: bool = False
    error_message: str | None


@router.post("/export-pdf", response_model=ExportPdfJobResponse)
def export_pages_pdf(
    request: ExportPdfRequest,
    db: Session = Depends(get_db),
    _user=Depends(require_permission(Permissions.PAGE_EXPORT)),
):
    """
    Stellt einen mehrseitigen PDF-Export in die Worker-Queue.
    Ergebnis nach Abschluss unter GET /api/pages/export-jobs und Download dort.
    """
    if not REPORTLAB_AVAILABLE:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="ReportLab ist für PDF-Export nicht verfügbar",
        )
    if not request.page_ids:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="page_ids darf nicht leer sein",
        )
    first_page = (
        db.query(DocumentPage).filter(DocumentPage.id == request.page_ids[0]).first()
    )
    if not first_page:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Seite {request.page_ids[0]} nicht gefunden",
        )
    for page_id in request.page_ids:
        page = db.query(DocumentPage).filter(DocumentPage.id == page_id).first()
        if not page:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Seite {page_id} nicht gefunden",
            )
    job = OCRJob(
        document_id=first_page.document_id,
        document_page_id=None,
        job_type="pdf_export",
        status=OCRJobStatus.PENDING,
        language="deu+eng",
        use_correction=False,
        job_params={"page_ids": request.page_ids},
    )
    db.add(job)
    db.commit()
    db.refresh(job)
    return ExportPdfJobResponse(
        job_id=job.id,
        status=job.status.value,
        message="PDF-Export wurde in die Queue gestellt. Fortschritt unter „PDF-Exporte“.",
    )


@router.get("/export-jobs", response_model=list[ExportJobListItem])
def list_export_jobs(
    status_filter: str | None = Query(
        None, description="Filter: PENDING, RUNNING, COMPLETED, FAILED"
    ),
    limit: int = Query(50, le=200),
    db: Session = Depends(get_db),
    _user=Depends(require_page_view),
):
    """Liste der PDF-Export-Jobs (für View „PDF-Exporte“)."""
    query = db.query(OCRJob).filter(OCRJob.job_type == "pdf_export")
    if status_filter:
        try:
            status_enum = OCRJobStatus(status_filter)
            query = query.filter(OCRJob.status == status_enum)
        except ValueError:
            pass
    jobs = query.order_by(OCRJob.created_at.desc()).limit(limit).all()
    result = []
    for job in jobs:
        params = job.job_params or {}
        page_ids = params.get("page_ids") or []
        output_path = params.get("output_file_path")
        result.append(
            ExportJobListItem(
                id=job.id,
                status=job.status.value,
                progress=job.progress or 0.0,
                current_step=job.current_step,
                created_at=job.created_at.isoformat() if job.created_at else "",
                completed_at=job.completed_at.isoformat() if job.completed_at else None,
                page_count=len(page_ids),
                has_output=bool(output_path),
                error_message=job.error_message,
            )
        )
    return result


@router.get("/export-jobs/{job_id}/download")
def download_export_job(
    job_id: int,
    db: Session = Depends(get_db),
    _user=Depends(require_permission(Permissions.PAGE_EXPORT)),
):
    """Download der fertigen PDF-Datei (nur bei COMPLETED)."""
    job = db.query(OCRJob).filter(OCRJob.id == job_id).first()
    if not job or job.job_type != "pdf_export":
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Export-Job nicht gefunden",
        )
    if job.status != OCRJobStatus.COMPLETED:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Export noch nicht abgeschlossen",
        )
    params = job.job_params or {}
    output_path = params.get("output_file_path")
    if not output_path or not isinstance(output_path, str):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Keine Export-Datei vorhanden",
        )
    docs_root = Path(settings.documents_path).resolve()
    if ".." in output_path or output_path.startswith("/"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Ungültiger Pfad",
        )
    full_path = (docs_root / output_path).resolve()
    if not str(full_path).startswith(str(docs_root)):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Ungültiger Pfad",
        )
    if not full_path.exists():
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Export-Datei nicht mehr vorhanden",
        )
    filename = full_path.name
    return FileResponse(
        path=str(full_path),
        media_type="application/pdf",
        filename=filename,
    )


@router.post("/document/{document_id}/extract")
def extract_pages(
    document_id: int,
    output_format: str = "image",  # Standard: "image" für Vorschau
    db: Session = Depends(get_db),
    _user=Depends(require_permission(Permissions.PAGE_EXTRACT)),
):
    """
    Extrahiere Seiten aus einem PDF-Dokument
    """
    document = db.query(Document).filter(Document.id == document_id).first()
    if not document:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Dokument nicht gefunden"
        )

    if (
        document.file_type.lower() != "application/pdf"
        and not document.filename.lower().endswith(".pdf")
    ):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Nur PDF-Dateien können in Seiten extrahiert werden",
        )

    try:
        # Prüfe ob Datei existiert
        file_path = get_file_path(document.file_path)
        if not file_path.exists():
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Datei nicht gefunden",
            )

        # Extrahiere Seiten
        splitter = PDFSplitter()
        pages_info = splitter.extract_pages(str(file_path), output_format)

        # Speichere Seiten in Datenbank
        created_pages = []
        for page_info in pages_info:
            db_page = DocumentPage(
                document_id=document_id,
                page_number=page_info["page_number"],
                file_path=page_info["file_path"],
                file_type=page_info["file_type"],
            )
            db.add(db_page)
            created_pages.append(db_page)

        db.commit()

        # Refresh für IDs
        for page in created_pages:
            db.refresh(page)

        return {
            "document_id": document_id,
            "pages": [
                {
                    "id": page.id,
                    "page_number": page.page_number,
                    "file_path": page.file_path,
                    "file_type": page.file_type,
                }
                for page in created_pages
            ],
            "total_pages": len(created_pages),
        }

    except HTTPException:
        raise
    except FileNotFoundError as e:
        logging.error(f"Datei nicht gefunden: {e!s}")
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail=f"Datei nicht gefunden: {e!s}"
        ) from e
    except MemoryError as e:
        logging.error("Nicht genug Speicher für große PDF-Datei")
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail="PDF-Datei ist zu groß. Bitte verwende eine kleinere Datei oder reduziere die DPI-Einstellung.",
        ) from e
    except TimeoutError as e:
        logging.error("Timeout bei PDF-Verarbeitung")
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_504_GATEWAY_TIMEOUT,
            detail="PDF-Verarbeitung dauerte zu lange. Bitte versuche es mit einer kleineren Datei.",
        ) from e
    except Exception as e:
        error_msg = str(e)
        logging.error(f"Seiten-Extraktion Fehler: {error_msg}")
        logging.error(traceback.format_exc())
        db.rollback()

        # Spezifische Fehlermeldungen
        if "poppler" in error_msg.lower() or "pdftoppm" in error_msg.lower():
            detail = f"Poppler-Fehler: {error_msg}\nBitte prüfe die Poppler-Installation und POPPLER_PATH in .env"
        elif "memory" in error_msg.lower() or "speicher" in error_msg.lower():
            detail = (
                f"Speicherfehler: Die PDF-Datei ist möglicherweise zu groß. {error_msg}"
            )
        else:
            detail = f"Fehler beim Extrahieren der Seiten: {error_msg}"

        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=detail
        ) from e


@router.get("/deskew-overview")
def get_deskew_overview(
    document_id: int | None = Query(
        None, description="Optional: nur Seiten dieses Dokuments"
    ),
    db: Session = Depends(get_db),
    _user=Depends(require_page_view),
):
    """
    Übersicht aller Seiten mit Deskew-Winkel (und optional Anteil BBoxen mit Winkelkorrektur).

    Returns:
        Liste: page_id, document_id, document_title, page_number, deskew_angle,
               bbox_count, bbox_with_deskew_count, bbox_with_deskew_pct
    """

    query = (
        db.query(DocumentPage)
        .join(Document, Document.id == DocumentPage.document_id)
        .order_by(DocumentPage.document_id, DocumentPage.page_number)
    )
    if document_id is not None:
        query = query.filter(DocumentPage.document_id == document_id)
    pages = query.all()

    result = []
    for page in pages:
        doc = page.document
        document_title = (
            (doc.title or doc.filename or f"Dokument #{page.document_id}")
            if doc
            else f"Dokument #{page.document_id}"
        )

        # Bestes OCRResult mit bbox_data für BBox-Statistik (OLLAMA_VISION oder PDF_NATIVE)
        ocr_result = get_best_ocr_result_with_bbox_for_page(db, page.id)
        bbox_count = 0
        bbox_with_deskew_count = 0
        if ocr_result and ocr_result.bbox_data:
            bbox_list = (
                ocr_result.bbox_data
                if isinstance(ocr_result.bbox_data, list)
                else json.loads(ocr_result.bbox_data)
                if isinstance(ocr_result.bbox_data, str)
                else []
            )

            # Nur BBoxen mit gültigen Koordinaten zählen (wie in Page Inspect dargestellt)
            def _has_valid_coords(b):
                bp = (
                    b.get("bbox_pixel")
                    if isinstance(b.get("bbox_pixel"), (list, tuple))
                    else None
                )
                br = b.get("bbox") if isinstance(b.get("bbox"), (list, tuple)) else None
                return (bp and len(bp) >= 4) or (br and len(br) >= 4)

            bbox_count_total = len(bbox_list)
            bbox_list_valid = [b for b in bbox_list if _has_valid_coords(b)]
            bbox_count = len(bbox_list_valid)
            bbox_with_deskew_count = sum(
                1 for b in bbox_list_valid if b.get("deskew_angle") is not None
            )
        else:
            bbox_count_total = 0
            bbox_count = 0
            bbox_with_deskew_count = 0
        bbox_with_deskew_pct = (
            round(bbox_with_deskew_count / bbox_count * 100.0, 1)
            if bbox_count
            else None
        )

        result.append(
            {
                "page_id": page.id,
                "document_id": page.document_id,
                "document_title": document_title,
                "page_number": page.page_number,
                "deskew_angle": round(page.deskew_angle, 2)
                if page.deskew_angle is not None
                else None,
                "bbox_count": bbox_count,
                "bbox_count_total": bbox_count_total,
                "bbox_with_deskew_count": bbox_with_deskew_count,
                "bbox_with_deskew_pct": bbox_with_deskew_pct,
            }
        )

    return {"pages": result}


@router.post("/measure-deskew-batch")
def measure_deskew_batch(
    document_id: int | None = Query(
        None, description="Optional: nur Seiten dieses Dokuments"
    ),
    db: Session = Depends(get_db),
    _user=Depends(require_permission(Permissions.PAGE_EXPORT)),
):
    """
    Misst den Seitenwinkel (Skew) für alle Seiten, die noch keinen deskew_angle haben,
    und speichert den Winkel in DocumentPage.deskew_angle.
    """
    query = (
        db.query(DocumentPage)
        .filter(DocumentPage.deskew_angle.is_(None))
        .order_by(DocumentPage.document_id, DocumentPage.page_number)
    )
    if document_id is not None:
        query = query.filter(DocumentPage.document_id == document_id)
    pages = query.all()

    measured = []
    errors = []

    for page in pages:
        try:
            img = _load_page_as_pil(page, db, dpi=200)
            angle = detect_skew_angle(img)
            page.deskew_angle = round(angle, 4)
            measured.append({"page_id": page.id, "angle": page.deskew_angle})
        except Exception as e:
            errors.append({"page_id": page.id, "error": str(e)})
            logging.warning("Deskew messen Seite %s: %s", page.id, e)

    if measured:
        db.commit()

    return {
        "measured": len(measured),
        "page_ids": [m["page_id"] for m in measured],
        "errors": errors,
    }


@router.get("/document/{document_id}")
def get_document_pages(
    document_id: int,
    db: Session = Depends(get_db),
    _user=Depends(require_page_view),
):
    """
    Hole alle Seiten eines Dokuments
    """
    document = db.query(Document).filter(Document.id == document_id).first()
    if not document:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Dokument nicht gefunden"
        )

    pages = (
        db.query(DocumentPage)
        .filter(DocumentPage.document_id == document_id)
        .order_by(DocumentPage.page_number)
        .all()
    )

    return {
        "document_id": document_id,
        "pages": [
            {
                "id": page.id,
                "page_number": page.page_number,
                "file_type": page.file_type,
                "ocr_text": page.ocr_text,
                "created_at": page.created_at.isoformat(),
            }
            for page in pages
        ],
    }


@router.get("/review")
def get_review_pages(
    db: Session = Depends(get_db),
    _user=Depends(require_page_view),
):
    """
    Hole alle verarbeiteten Seiten mit OCR-Ergebnissen für Review

    Returns:
        Liste von Seiten mit Dokument-Info und OCR-Status
    """
    import logging

    from sqlalchemy import func

    try:
        # Vereinfachte Abfrage: Hole alle Seiten, die OCR-Ergebnisse haben
        # Verwende eine Subquery für bessere Performance
        pages_with_ocr = (
            db.query(DocumentPage)
            .join(Document, DocumentPage.document_id == Document.id)
            .join(OCRResult, OCRResult.document_page_id == DocumentPage.id)
            .group_by(DocumentPage.id)
            .having(func.count(OCRResult.id) > 0)
            .order_by(DocumentPage.created_at.desc())
            .all()
        )

        result = []
        for page in pages_with_ocr:
            # Hole Dokument-Info
            document = (
                db.query(Document).filter(Document.id == page.document_id).first()
            )
            if not document:
                continue

            # Zähle OCR-Ergebnisse für diese Seite
            ocr_results = (
                db.query(OCRResult).filter(OCRResult.document_page_id == page.id).all()
            )
            ocr_count = len(ocr_results)

            # Finde letztes OCR-Datum
            last_ocr_at = None
            if ocr_results:
                last_ocr_at = max(r.created_at for r in ocr_results)

            # Prüfe ob BBox-Daten vorhanden sind
            has_bbox = any(r.bbox_data is not None for r in ocr_results)

            result.append(
                {
                    "page_id": page.id,
                    "document_id": page.document_id,
                    "document_title": document.title or document.filename,
                    "page_number": page.page_number,
                    "ocr_result_count": ocr_count,
                    "has_bbox": has_bbox,
                    "last_ocr_at": last_ocr_at.isoformat() if last_ocr_at else None,
                    "created_at": page.created_at.isoformat(),
                }
            )

        logging.info(
            f"Review-Endpoint: {len(result)} Seiten mit OCR-Ergebnissen gefunden"
        )
        return {"pages": result}

    except Exception as e:
        logging.error(f"Fehler im Review-Endpoint: {e}", exc_info=True)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Fehler beim Laden der Review-Seiten: {e!s}",
        ) from None


_PAGE_SORTS = {
    "recent": (DocumentPage.created_at.desc(), DocumentPage.id.desc()),
    "oldest": (DocumentPage.created_at.asc(), DocumentPage.id.asc()),
    "document": (
        Document.filename.asc(),
        DocumentPage.page_number.asc(),
        DocumentPage.id.asc(),
    ),
}


def _page_units_map(db: Session) -> dict[int, list[int]]:
    """page_id -> [unit_id, ...] aus den JSON-`page_ids` der Units."""
    mapping: dict[int, list[int]] = {}
    for unit_id, page_ids in db.query(DocumentUnit.id, DocumentUnit.page_ids).all():
        for pid in page_ids or []:
            try:
                mapping.setdefault(int(pid), []).append(unit_id)
            except (TypeError, ValueError):
                continue
    return mapping


def _story_page_ids(db: Session, story_id: int) -> list[int]:
    """Admin-Seiten der Quellenbelege einer Story (Kontext `ctx=story`).

    Story -> verknüpfte BBox-Notes -> OCRResult -> DocumentPage, wie in
    `/api/v1/stories/{slug}` aufgelöst. Notizen ohne Text sind keine Belege.
    """
    story = db.query(Story).filter(Story.id == story_id).first()
    if not story:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Story nicht gefunden"
        )

    notes = [bbox for bbox in story.notes or [] if bbox.note_text]
    if not notes:
        return []

    page_ids: set[int] = set()

    # Pfad 1: Notizbox mit direktem Seitenbezug (BBox.page_id).
    page_ids.update(int(bbox.page_id) for bbox in notes if bbox.page_id is not None)

    # Pfad 2: ueber das OCR-Ergebnis der Box (Story-Belege in bbox_data).
    note_ids = [bbox.ocr_result_id for bbox in notes if bbox.ocr_result_id]
    if note_ids:
        ocr_pages = (
            db.query(OCRResult.document_page_id)
            .filter(OCRResult.id.in_(note_ids))
            .all()
        )
        page_ids.update(int(pid) for (pid,) in ocr_pages if pid)

    return sorted(page_ids)


# ─── Volltext-Treffer für den Suchkontext (ctx=search) ──────────────────────

_SEARCH_MAX_PAGES = 500


def _snippet_around(
    text: str, term: str, window: int = 70, pos: int | None = None
) -> str:
    """Ausschnitt um die erste Nennung, Zeilenumbrüche geglättet.

    `pos` ist eine bereits gefundene Position, z.B. aus `word_search.treffer_in_kasten`.
    Die stammt aus der normalisierten Suche und zeigt auf das erste Einzelwort --
    ohne sie würde hier der rohe Begriff nicht gefunden und der Ausschnitt finge
    am Textanfang an, statt bei der eigentlichen Fundstelle.
    """
    flat = " ".join(text.split())
    idx = flat.lower().find(term.lower()) if pos is None else pos
    if idx < 0:
        return flat[: window * 2]
    start = max(0, idx - window)
    end = min(len(flat), idx + len(term) + window)
    snippet = flat[start:end]
    if start > 0:
        snippet = "…" + snippet
    if end < len(flat):
        snippet += "…"
    return snippet


def _page_search_hits(
    page: DocumentPage,
    term: str,
    ocr_with_bbox: OCRResult | None,
    ocr_texts: list[str],
    anfrage: word_search.Anfrage | None = None,
) -> list[dict]:
    """Treffer einer Seite.

    Zuerst in den Boxen der bbox_data (Region-ID `b<idx>` - dieselbe
    Nummerierung, die der Viewer nachher zeigt), sonst im Volltext der
    Seite ohne Boxbezug (Region-ID None).

    `anfrage` ist die zerlegte Suchanfrage. Sie wird übergeben, weil die
    Seitenauswahl ueber sie entscheidet - die Trefferfindung muss derselben
    Regel folgen, sonst erscheint eine Seite in der Liste, ohne dass
    irgendeine Box markiert werden kann. Bei einer Wortgruppe markiert
    `treffer_in_kasten` nur eine Box, die die Gruppe vollstaendig traegt;
    eine Seite mit verstreuten Einzelwoertern bekommt zwar einen Treffer,
    aber keine markierte Box - genau das ist der Unterschied zwischen
    „woanders auf der Seite" und „hier".
    """
    anfrage = anfrage or word_search.anfrage_aus(term)
    if anfrage is None:
        return []
    hits: list[dict] = []

    for idx, item in enumerate(_load_bbox_data(ocr_with_bbox)):
        if (item.get("box_type") or "ocr") == "note":
            continue  # Notizen sind Annotationen, keine Volltext-Treffer
        text = (item.get("text") or "").strip()
        if not text:
            continue
        flat = " ".join(text.split())
        pos = word_search.treffer_in_kasten(flat, anfrage)
        if pos is None:
            continue
        hits.append(
            {
                "page_id": page.id,
                "region_id": f"b{idx}",
                "snippet": _snippet_around(text, term, pos=pos),
            }
        )
    if hits:
        return hits

    for text in [*ocr_texts, page.ocr_text]:
        if not text:
            continue
        flat = " ".join(text.split())
        pos = word_search.treffer_in_kasten(flat, anfrage)
        if pos is None:
            continue
        hits.append(
            {
                "page_id": page.id,
                "region_id": None,
                "snippet": _snippet_around(text, term, pos=pos),
            }
        )
        break
    return hits


def _leere_suche(
    term: str, quelle: str, schluessel: list[str], modus: str
) -> PageSearchResponse:
    """Antwort ohne Treffer, aber mit Angabe des beschrittenen Wegs.

    Ein Suchbegriff ohne Treffer ist keine Ausnahme, sondern Normalfall -- und
    auch dann soll zu sehen sein, welcher Weg gegangen wurde, sonst ist
    „keine Treffer" nicht von „Worttabelle leer, Fallback liefert nichts"
    zu unterscheiden.
    """
    return PageSearchResponse(
        q=term,
        total_pages=0,
        total_hits=0,
        truncated=False,
        pages=[],
        hits=[],
        quelle=quelle,
        schluessel=schluessel,
        modus=modus,
    )


@router.get("/search", response_model=PageSearchResponse)
def search_pages_for_viewer(
    q: str = Query(
        ..., min_length=2, max_length=200, description="Volltextsuchbegriff (OCR)"
    ),
    limit: int = Query(
        300, ge=1, le=_SEARCH_MAX_PAGES, description="Max. Seiten im Suchkontext"
    ),
    db: Session = Depends(get_db),
    _user=Depends(require_page_view),
) -> PageSearchResponse:
    """Volltext-Treffer pro Seite für den Suchkontext des Admin Viewers.

    Anders als /api/pages (dort wird `q` nur gegen Titel/Dateiname geprüft)
    wird hier das OCR pro Seite durchsucht. Liefert die Seiten mit Treffer
    in Dokumentreihenfolge, je Seite die Trefferanzahl und eine flache
    Trefferliste mit Admin-Region-ID für den Box-Fokus.
    """
    term = q.strip()
    # Zwei Wege, und der benutzte wird im Response mitgeliefert: der Index
    # durchsucht bboxes.text (LLM-Boxtext), der Rueckfall ilike durchsucht
    # ocr_results.text (Tesseract). Wer nur eine Trefferzahl sieht, kann nicht
    # beurteilen, welche Quelle dahintersteht.
    anfrage = word_search.anfrage_aus(term)
    if anfrage is None:
        # Ausdruecklich abfangen. `leer` heisst: aus dem Begriff ist kein
        # Vergleichsschluessel gewinnbar (z.B. "..."). Faellt er stattdessen
        # in den ilike-Zweig, sucht dieser nach dem Teilstring "%...%" und
        # liefert 185 Seiten -- eine Trefferliste fuer etwas, das gar kein
        # Suchbegriff ist.
        return _leere_suche(term, word_search.QUELLE_LEER, [], word_search.MODUS_WORT)

    treffer = word_search.suche(db, term)

    if not treffer.page_ids and treffer.quelle != word_search.QUELLE_ILIKE:
        return _leere_suche(term, treffer.quelle, treffer.schluessel, treffer.modus)

    if treffer.quelle == word_search.QUELLE_INDEX:
        # page_ids stehen fest; die Seiten werden weiter unten ohnehin gebraucht
        # (Titel, Vorschau, OCR-Metadaten). Leer ist bereits oben abgefangen.
        total_pages = len(treffer.page_ids)
        base = (
            db.query(DocumentPage, Document)
            .join(Document, DocumentPage.document_id == Document.id)
            .filter(DocumentPage.id.in_(treffer.page_ids))
        )
    else:
        pattern = f"%{term}%"
        ocr_match = (
            db.query(OCRResult.id)
            .filter(
                OCRResult.document_page_id == DocumentPage.id,
                OCRResult.text.ilike(pattern),
            )
            .exists()
        )
        base = (
            db.query(DocumentPage, Document)
            .join(Document, DocumentPage.document_id == Document.id)
            .filter(or_(DocumentPage.ocr_text.ilike(pattern), ocr_match))
        )
        total_pages = base.count()

    rows = base.order_by(*_PAGE_SORTS["document"]).limit(limit).all()
    page_ids = [page.id for page, _ in rows]

    # OCR-Metadaten in Bulk (wie in list_all_pages).
    ocr_counts: dict[int, int] = {}
    last_ocr: dict[int, datetime] = {}
    bbox_ids: set[int] = set()
    ocr_texts: dict[int, list[str]] = {}
    if page_ids:
        for pid, cnt, last in (
            db.query(
                OCRResult.document_page_id,
                func.count(OCRResult.id),
                func.max(OCRResult.created_at),
            )
            .filter(OCRResult.document_page_id.in_(page_ids))
            .group_by(OCRResult.document_page_id)
            .all()
        ):
            ocr_counts[pid] = cnt
            last_ocr[pid] = last
        bbox_ids = {
            row[0]
            for row in db.query(OCRResult.document_page_id)
            .filter(
                OCRResult.document_page_id.in_(page_ids),
                OCRResult.bbox_data.isnot(None),
            )
            .distinct()
            .all()
        }
        for pid, text in (
            db.query(OCRResult.document_page_id, OCRResult.text)
            .filter(OCRResult.document_page_id.in_(page_ids))
            .all()
        ):
            ocr_texts.setdefault(pid, []).append(text)
    # Bündelt statt je Seite eine Abfrage: sonst sind bei 500 Trefferseiten
    # 500 SELECTs, die den Suchindex (61 ms) um Faktor 25 übertönen.
    beste_ocr = best_ocr_results_with_bbox_for_pages(db, page_ids)

    units_by_page = _page_units_map(db)

    hits: list[PageSearchHit] = []
    entries: list[PageSearchPage] = []
    for page, document in rows:
        page_hits = _page_search_hits(
            page,
            term,
            beste_ocr.get(page.id),
            ocr_texts.get(page.id, []),
            anfrage,
        )
        hits.extend(PageSearchHit(**hit) for hit in page_hits)

        unit_ids = units_by_page.get(page.id, [])
        entries.append(
            PageSearchPage(
                id=page.id,
                document_id=document.id,
                document_title=document.title or document.filename,
                document_filename=document.filename,
                page_number=page.page_number,
                file_type=page.file_type,
                is_extracted=bool(page.is_extracted),
                has_ocr=ocr_counts.get(page.id, 0) > 0,
                has_bbox=page.id in bbox_ids,
                ocr_count=ocr_counts.get(page.id, 0),
                last_ocr_at=last_ocr.get(page.id),
                unit_ids=unit_ids,
                assigned=bool(unit_ids),
                preview_url=f"/api/pages/{page.id}/preview",
                created_at=page.created_at,
                hit_count=len(page_hits),
            )
        )

    return PageSearchResponse(
        q=term,
        total_pages=total_pages,
        total_hits=len(hits),
        truncated=total_pages > len(rows),
        pages=entries,
        hits=hits,
        quelle=treffer.quelle,
        schluessel=treffer.schluessel,
        modus=treffer.modus,
    )


@router.get("", response_model=PageListResponse)
def list_all_pages(
    limit: int = Query(60, ge=1, le=200),
    offset: int = Query(0, ge=0),
    document_id: int | None = Query(None, description="Nur Seiten eines Dokuments"),
    unit_id: int | None = Query(
        None, description="Nur Seiten einer DocumentUnit (page_ids der Unit)"
    ),
    story_id: int | None = Query(
        None, description="Nur Seiten mit Quellenbelegen einer Story (ctx=story)"
    ),
    q: str | None = Query(None, description="Suche in Titel/Dateiname oder Seiten-ID"),
    has_bbox: bool | None = Query(
        None, description="Nur Seiten mit (true) bzw. ohne (false) BBox-Daten"
    ),
    has_ocr: bool | None = Query(
        None, description="Nur Seiten mit (true) bzw. ohne (false) OCR-Ergebnis"
    ),
    only_unassigned: bool = Query(
        False, description="Nur Seiten, die in keiner DocumentUnit stecken"
    ),
    sort: str = Query("recent", pattern="^(recent|oldest|document)$"),
    db: Session = Depends(get_db),
    _user=Depends(require_page_view),
) -> PageListResponse:
    """Alle Seiten aus den PDFs (paginiert) - auch ohne OCR und ohne Unit.

    Grundlage des Admin Page Viewers: jede extrahierte Seite, unabhängig
    davon, ob daraus eine (veröffentlichte) Dokument-Unit wurde.
    """
    query = db.query(DocumentPage, Document).join(
        Document, DocumentPage.document_id == Document.id
    )

    if document_id is not None:
        query = query.filter(DocumentPage.document_id == document_id)

    if unit_id is not None:
        unit = db.query(DocumentUnit).filter(DocumentUnit.id == unit_id).first()
        if not unit:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="Unit nicht gefunden"
            )
        query = query.filter(DocumentPage.id.in_(unit.page_ids or []))

    if story_id is not None:
        # 404 bei unbekannter Story analog zu unit_id.
        query = query.filter(DocumentPage.id.in_(_story_page_ids(db, story_id)))

    if q and q.strip():
        term = f"%{q.strip()}%"
        query = query.filter(
            or_(
                Document.filename.ilike(term),
                Document.title.ilike(term),
                cast(DocumentPage.id, String).like(term),
            )
        )

    if has_bbox is not None:
        bbox_exists = (
            db.query(OCRResult.id)
            .filter(
                OCRResult.document_page_id == DocumentPage.id,
                OCRResult.bbox_data.isnot(None),
            )
            .exists()
        )
        query = query.filter(bbox_exists if has_bbox else ~bbox_exists)

    if has_ocr is not None:
        ocr_exists = (
            db.query(OCRResult.id)
            .filter(OCRResult.document_page_id == DocumentPage.id)
            .exists()
        )
        query = query.filter(ocr_exists if has_ocr else ~ocr_exists)

    units_by_page = _page_units_map(db)
    if only_unassigned and units_by_page:
        query = query.filter(DocumentPage.id.notin_(list(units_by_page)))

    total = query.count()
    rows = query.order_by(*_PAGE_SORTS[sort]).offset(offset).limit(limit).all()

    # OCR-Metadaten nur für den sichtbaren Ausschnitt (3 Queries statt N).
    page_ids = [page.id for page, _ in rows]
    ocr_counts: dict[int, int] = {}
    last_ocr: dict[int, datetime] = {}
    bbox_ids: set[int] = set()
    if page_ids:
        for pid, cnt, last in (
            db.query(
                OCRResult.document_page_id,
                func.count(OCRResult.id),
                func.max(OCRResult.created_at),
            )
            .filter(OCRResult.document_page_id.in_(page_ids))
            .group_by(OCRResult.document_page_id)
            .all()
        ):
            ocr_counts[pid] = cnt
            last_ocr[pid] = last
        bbox_ids = {
            row[0]
            for row in db.query(OCRResult.document_page_id)
            .filter(
                OCRResult.document_page_id.in_(page_ids),
                OCRResult.bbox_data.isnot(None),
            )
            .distinct()
            .all()
        }

    entries = []
    for page, document in rows:
        unit_ids = units_by_page.get(page.id, [])
        entries.append(
            PageListEntry(
                id=page.id,
                document_id=document.id,
                document_title=document.title or document.filename,
                document_filename=document.filename,
                page_number=page.page_number,
                file_type=page.file_type,
                is_extracted=bool(page.is_extracted),
                has_ocr=ocr_counts.get(page.id, 0) > 0,
                has_bbox=page.id in bbox_ids,
                ocr_count=ocr_counts.get(page.id, 0),
                last_ocr_at=last_ocr.get(page.id),
                unit_ids=unit_ids,
                assigned=bool(unit_ids),
                preview_url=f"/api/pages/{page.id}/preview",
                created_at=page.created_at,
            )
        )

    return PageListResponse(total=total, limit=limit, offset=offset, pages=entries)


@router.get("/{page_id}/viewer", response_model=PageViewerResponse)
def get_page_viewer(
    page_id: int,
    db: Session = Depends(get_db),
    _user=Depends(require_page_view),
) -> PageViewerResponse:
    """Seitenbild + alle Boxen inkl. Review-Status für den Admin-Viewer."""
    try:
        return build_page_viewer_data(db, page_id)
    except PageViewerNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Seite nicht gefunden"
        ) from exc


def _preview_cache_dir() -> Path:
    """Ordner für gecachte Vorschau-Bilder.

    Liegt neben dem bestehenden Image-Cache (`image_cache_path`, Standard
    `./data/image_cache`) → Standard `./data/preview_cache`.
    """
    cache_dir = Path(settings.image_cache_path).resolve().parent / "preview_cache"
    cache_dir.mkdir(parents=True, exist_ok=True)
    return cache_dir


def _write_preview_cache(cache_path: Path, img) -> None:
    """Vorschau-Bild atomar in die Cache-Datei schreiben.

    Zuerst in eine `.tmp`-Datei, dann `os.replace` - so kann beim Absturz
    keine unvollständige PNG-Datei im Cache liegen bleiben (die würde
    sonst dauerhaft ausgeliefert).
    """
    tmp_path = cache_path.with_name(cache_path.name + ".tmp")
    try:
        img.save(tmp_path, "PNG")
        os.replace(tmp_path, cache_path)
    finally:
        if tmp_path.exists():
            tmp_path.unlink()


def _build_page_preview(
    page_id: int,
    thumbnail: bool,
    db: Session,
):
    """
    Hole Vorschau-Bild einer Seite (gecacht) -- synchrone Render-Logik.

    Die Cache-Datei liegt unter `data/preview_cache/` und trägt alle
    Render-Parameter im Namen (`preview_{page_id}_{deskew*100}[_thumb].png`),
    damit eine geänderte Deskew-Angabe automatisch invalidiert.

    Args:
        page_id: ID der Seite
        thumbnail: Wenn True, erstelle kleineres Thumbnail (400x400px)
    """
    page = db.query(DocumentPage).filter(DocumentPage.id == page_id).first()
    if not page:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Seite nicht gefunden"
        )

    # Parameter, die das gerenderte Bild beeinflussen → alle im Cache-Namen
    deskew = page.deskew_angle or 0.0
    make_thumb = bool(thumbnail and PIL_AVAILABLE)
    cache_name = f"preview_{page_id}_{round(deskew * 100)}"
    if make_thumb:
        cache_name += "_thumb"
    cache_path = _preview_cache_dir() / f"{cache_name}.png"
    headers = {"Cache-Control": "private, max-age=86400"}
    download_name = f"page_{page.page_number}{'_thumb' if make_thumb else ''}.png"

    def _png_response() -> FileResponse:
        return FileResponse(
            path=str(cache_path),
            media_type="image/png",
            filename=download_name,
            headers=headers,
        )

    # Cache-Treffer: direkt ausliefern, kein Rendering nötig
    if cache_path.exists():
        return _png_response()

    def _render_png(img) -> FileResponse:
        _write_preview_cache(cache_path, img)
        return _png_response()

    # Thumbnails brauchen keine 150-dpi-Zwischenstufe: 72 dpi reichen
    # fuer 200 px Vorschaubilder deutlich schneller.
    render_dpi = 72 if make_thumb else 150

    # Wenn deskew_angle gesetzt: laden, begradigen (Drehpunkt 0,0), ggf. Thumbnail, ausliefern
    if page.deskew_angle is not None:
        img = _load_page_as_pil(page, db, dpi=render_dpi)
        img = deskew_image(img, page.deskew_angle)
        if make_thumb:
            from src.rotary_archiv.utils.pdf_utils import create_page_thumbnail

            img = create_page_thumbnail(img, size=(200, 200))
        return _render_png(img)

    # Prüfe ob Seite ein file_path hat (extrahierte Seite) oder virtuell ist
    if page.file_path:
        # Normale Seite mit extrahierter Datei
        file_path = get_file_path(page.file_path)
        if not file_path.exists():
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Seiten-Datei nicht gefunden",
            )

        # Wenn es ein Bild ist, direkt zurückgeben
        if page.file_type and page.file_type.lower() in [
            "image/png",
            "image/jpeg",
            "image/jpg",
        ]:
            return FileResponse(
                path=str(file_path),
                media_type=page.file_type,
                filename=f"page_{page.page_number}.{file_path.suffix[1:]}",
                headers=headers,
            )
    else:
        # Virtuelle Seite - extrahiere direkt aus PDF
        document = db.query(Document).filter(Document.id == page.document_id).first()
        if not document:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="Dokument nicht gefunden"
            )

        pdf_path = get_file_path(document.file_path)
        if not pdf_path.exists():
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="PDF-Datei nicht gefunden",
            )

        # Extrahiere Seite direkt aus PDF
        try:
            if not PDF2IMAGE_AVAILABLE:
                raise HTTPException(
                    status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                    detail="pdf2image ist nicht verfügbar. Bitte installieren: pip install pdf2image",
                )

            from src.rotary_archiv.utils.pdf_utils import extract_page_as_image

            img = extract_page_as_image(str(pdf_path), page.page_number, dpi=render_dpi)

            # Wenn Thumbnail gewünscht
            if make_thumb:
                from src.rotary_archiv.utils.pdf_utils import create_page_thumbnail

                thumbnail_size = 200
                img = create_page_thumbnail(img, size=(thumbnail_size, thumbnail_size))

            return _render_png(img)
        except Exception as e:
            logging.error(
                f"Fehler beim Extrahieren der Seite aus PDF: {e}", exc_info=True
            )
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail=f"Fehler beim Extrahieren der Seite: {e!s}",
            ) from None

    # Wenn es ein PDF ist (extrahierte PDF-Seite), konvertiere zu Bild für Vorschau
    if page.file_type == "pdf" or str(file_path).endswith(".pdf"):
        try:
            # Versuche PDF zu Bild zu konvertieren
            if PDF2IMAGE_AVAILABLE:
                from pdf2image import convert_from_path

                # Verwende benutzerdefinierten Poppler-Pfad falls konfiguriert
                convert_kwargs = {
                    "first_page": page.page_number,
                    "last_page": page.page_number,
                    "dpi": render_dpi,
                }
                if settings.poppler_path:
                    poppler_path = Path(settings.poppler_path)
                    if poppler_path.exists():
                        convert_kwargs["poppler_path"] = str(poppler_path)

                images = convert_from_path(str(file_path), **convert_kwargs)
                if images:
                    img = images[0]

                    # Wenn Thumbnail gewünscht
                    if make_thumb:
                        from src.rotary_archiv.utils.pdf_utils import (
                            create_page_thumbnail,
                        )

                        thumbnail_size = 200
                        img = create_page_thumbnail(
                            img, size=(thumbnail_size, thumbnail_size)
                        )

                    return _render_png(img)
        except Exception as e:
            logging.warning(f"PDF zu Bild Konvertierung fehlgeschlagen: {e}")
            # Fallback: PDF direkt zurückgeben
            return FileResponse(
                path=str(file_path),
                media_type="application/pdf",
                filename=f"page_{page.page_number}.pdf",
                headers=headers,
            )

    # Bestimme Media-Type für Bilder
    if page.file_type in ["png", "jpg", "jpeg"]:
        media_type = f"image/{page.file_type}"

        # Wenn Thumbnail gewünscht und es ein Bild ist
        if make_thumb:
            try:
                img = Image.open(file_path)
                # Erstelle Thumbnail (200x200px)
                from src.rotary_archiv.utils.pdf_utils import create_page_thumbnail

                thumbnail_size = 200
                img = create_page_thumbnail(img, size=(thumbnail_size, thumbnail_size))

                return _render_png(img)
            except ImportError:
                # PIL nicht verfügbar, verwende Original
                pass
            except Exception as e:
                logging.warning(
                    f"Thumbnail-Erstellung fehlgeschlagen: {e}, verwende Original"
                )
    else:
        media_type = "application/pdf"

    return FileResponse(
        path=str(file_path),
        media_type=media_type,
        filename=f"page_{page.page_number}.{page.file_type}",
        headers=headers,
    )


# Eigener, kleiner Executor nur fuer Preview-Renderings. Cache-Treffer
# werden direkt auf dem Event-Loop-Pfad ausgeliefert; nur echte
# Cache-Misses (Poppler/Pillow) landen hier und haengen damit nicht den
# allgemeinen FastAPI-Threadpool fuer /auth/me, Jobs usw. zu.
_PREVIEW_EXECUTOR = ThreadPoolExecutor(
    max_workers=max(1, settings.preview_render_workers),
    thread_name_prefix="preview-render",
)


@router.get("/{page_id}/preview")
async def get_page_preview(
    page_id: int,
    thumbnail: bool = False,
    db: Session = Depends(get_db),
    _user=Depends(require_page_view),
):
    """Vorschau-Bild einer Seite (gecacht, Renderings parallel begrenzt)."""
    page = await run_in_threadpool(
        lambda: db.query(DocumentPage).filter(DocumentPage.id == page_id).first()
    )
    if not page:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Seite nicht gefunden"
        )

    deskew = page.deskew_angle or 0.0
    make_thumb = bool(thumbnail and PIL_AVAILABLE)
    cache_name = f"preview_{page_id}_{round(deskew * 100)}"
    if make_thumb:
        cache_name += "_thumb"
    cache_path = _preview_cache_dir() / f"{cache_name}.png"

    # Cache-Treffer ohne Wartezeit in der Render-Queue.
    if cache_path.exists():
        return FileResponse(
            path=str(cache_path),
            media_type="image/png",
            filename=f"page_{page.page_number}{'_thumb' if make_thumb else ''}.png",
            headers={"Cache-Control": "private, max-age=86400"},
        )

    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(
        _PREVIEW_EXECUTOR, _build_page_preview, page_id, thumbnail, db
    )


def _load_page_as_pil(page: DocumentPage, db: Session, dpi: int = 150) -> "Image.Image":
    """Lädt eine DocumentPage als PIL Image. Erfordert PIL; bei PDF pdf2image."""
    if not PIL_AVAILABLE:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="PIL/Pillow ist nicht verfügbar",
        )
    if not page.file_path:
        document = db.query(Document).filter(Document.id == page.document_id).first()
        if not document:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="Dokument nicht gefunden"
            )
        pdf_path = get_file_path(document.file_path)
        if not pdf_path.exists():
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="PDF nicht gefunden",
            )
        if not PDF2IMAGE_AVAILABLE:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="pdf2image ist für PDF-Extraktion nötig",
            )
        return extract_page_as_image(str(pdf_path), page.page_number, dpi=dpi)
    fp = get_file_path(page.file_path)
    if not fp.exists():
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Seiten-Datei nicht gefunden",
        )
    is_img = (
        page.file_type
        and page.file_type.lower() in ("image/png", "image/jpeg", "image/jpg")
    ) or str(fp).lower().endswith((".png", ".jpg", ".jpeg"))
    if is_img:
        return Image.open(fp).convert("RGB")
    if str(fp).lower().endswith(".pdf") or (
        page.file_type and "pdf" in (page.file_type or "").lower()
    ):
        if not PDF2IMAGE_AVAILABLE:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="pdf2image ist für PDF-Konvertierung nötig",
            )
        from pdf2image import convert_from_path

        convert_kwargs = {
            "first_page": page.page_number,
            "last_page": page.page_number,
            "dpi": dpi,
        }
        if settings.poppler_path:
            pp = Path(settings.poppler_path)
            if pp.exists():
                convert_kwargs["poppler_path"] = str(pp)
        images = convert_from_path(str(fp), **convert_kwargs)
        if not images:
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="PDF konnte nicht zu Bild konvertiert werden",
            )
        return images[0]
    return Image.open(fp).convert("RGB")


@router.get("/{page_id}/skew")
def get_page_skew(
    page_id: int,
    db: Session = Depends(get_db),
    _user=Depends(require_page_view),
):
    """
    Misst den Schrägwinkel (Skew) einer Seite per Hough-Transformation.

    Drehpunkt bei Koordinatentransformation: obere linke Ecke (0,0).
    Response: angle / angle_deg in Grad.
    """
    page = db.query(DocumentPage).filter(DocumentPage.id == page_id).first()
    if not page:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Seite nicht gefunden"
        )
    img = _load_page_as_pil(page, db, dpi=200)
    angle = detect_skew_angle(img)
    return {"angle": angle, "angle_deg": angle}


@router.get("/{page_id}/skew/debug")
def get_page_skew_debug(
    page_id: int,
    db: Session = Depends(get_db),
    _user=Depends(require_page_view),
):
    """
    Misst den Schrägwinkel (Skew) mit detaillierten Debug-Informationen.

    Gibt zurück:
    - angle: Erkannte Winkel in Grad
    - total_lines: Anzahl aller erkannten Linien
    - valid_angles: Liste aller gültigen Winkel
    - angle_stats: Statistiken (min, max, median, mean, std, count)
    - lines_info: Details zu jeder erkannten Linie
    - canny_params: Parameter für Canny-Edge-Detection
    - hough_params: Parameter für Hough-Transformation
    """
    from src.rotary_archiv.utils.image_utils import detect_skew_angle_debug

    page = db.query(DocumentPage).filter(DocumentPage.id == page_id).first()
    if not page:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Seite nicht gefunden"
        )
    img = _load_page_as_pil(page, db, dpi=200)
    debug_info = detect_skew_angle_debug(img)
    return debug_info


class SetDeskewAngleRequest(BaseModel):
    angle: float | None = None


@router.patch("/{page_id}/deskew-angle")
def set_deskew_angle(
    page_id: int,
    request: SetDeskewAngleRequest,
    db: Session = Depends(get_db),
    _user=Depends(require_permission(Permissions.PAGE_EXPORT)),
):
    """Setzt oder entfernt den Deskew-Winkel einer Seite manuell."""
    page = db.query(DocumentPage).filter(DocumentPage.id == page_id).first()
    if not page:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Seite nicht gefunden"
        )
    page.deskew_angle = round(request.angle, 4) if request.angle is not None else None
    db.commit()
    return {
        "success": True,
        "page_id": page_id,
        "deskew_angle": page.deskew_angle,
    }


@router.get("/{page_id}/deskewed-image")
def get_deskewed_page_image(
    page_id: int,
    db: Session = Depends(get_db),
    _user=Depends(require_page_view),
):
    """
    Gibt das begradigte (deskewed) Bild einer Seite zurück.

    Falls deskew_angle in der DocumentPage gesetzt ist, wird dieser verwendet.
    Andernfalls wird der Winkel automatisch erkannt.
    """
    page = db.query(DocumentPage).filter(DocumentPage.id == page_id).first()
    if not page:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Seite nicht gefunden"
        )

    img = _load_page_as_pil(page, db, dpi=200)

    # Verwende gespeicherten Winkel oder erkenne automatisch
    if page.deskew_angle is not None:
        angle = page.deskew_angle
    else:
        angle = detect_skew_angle(img)
        if abs(angle) < 0.1:
            # Keine nennenswerte Schräge, gebe Original zurück
            angle = 0.0

    if abs(angle) > 0.1:
        img = deskew_image(img, angle)

    # Speichere als temporäre Datei und gebe zurück
    with tempfile.NamedTemporaryFile(delete=False, suffix=".png") as tmp_file:
        img.save(tmp_file.name, "PNG")
        return FileResponse(
            tmp_file.name,
            media_type="image/png",
            filename=f"page_{page_id}_deskewed.png",
        )


@router.get("/{page_id}/skew/lines")
def get_page_skew_lines(
    page_id: int,
    db: Session = Depends(get_db),
    _user=Depends(require_page_view),
):
    """
    Gibt die erkannten Linien für die Schräglagen-Erkennung zurück.

    Returns:
        Dictionary mit:
        - lines: Liste der Linien mit Koordinaten (im Bild-Koordinatensystem)
        - image_width: Breite des Bildes
        - image_height: Höhe des Bildes
        - angle: Erkannte Winkel
    """
    from src.rotary_archiv.utils.image_utils import detect_skew_angle_debug

    page = db.query(DocumentPage).filter(DocumentPage.id == page_id).first()
    if not page:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Seite nicht gefunden"
        )
    img = _load_page_as_pil(page, db, dpi=200)
    debug_info = detect_skew_angle_debug(img)

    # Konvertiere Linien-Info in einfaches Format für Frontend
    lines = []
    if debug_info.get("lines_info"):
        for line_info in debug_info["lines_info"]:
            # Nur gültige Linien zurückgeben (oder alle, je nach Präferenz)
            if line_info.get("is_valid", False):
                lines.append(
                    {
                        "x1": line_info["x1"],
                        "y1": line_info["y1"],
                        "x2": line_info["x2"],
                        "y2": line_info["y2"],
                        "angle": line_info["normalized_angle"],
                        "length": line_info["length"],
                    }
                )

    return {
        "lines": lines,
        "image_width": img.width,
        "image_height": img.height,
        "angle": debug_info["angle"],
        "total_lines": debug_info["total_lines"],
        "valid_lines": len(lines),
    }


@router.post("/merge")
def merge_pages(
    request: MergePagesRequest,
    db: Session = Depends(get_db),
    _user=Depends(require_permission(Permissions.PAGE_EXTRACT)),
):
    """
    Füge mehrere Seiten zu einem Dokument zusammen

    Args:
        page_ids: Liste von Seiten-IDs die zusammengefügt werden sollen
        title: Optional: Titel für das zusammengesetzte Dokument
    """
    if not request.page_ids:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Mindestens eine Seite muss angegeben werden",
        )

    # Hole Seiten
    pages = (
        db.query(DocumentPage)
        .filter(DocumentPage.id.in_(request.page_ids))
        .order_by(DocumentPage.page_number)
        .all()
    )

    if len(pages) != len(request.page_ids):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Nicht alle Seiten gefunden"
        )

    # Erstelle zusammengesetztes Dokument
    # Für jetzt: Wir verknüpfen die Seiten nur, später können wir ein neues PDF erstellen
    import uuid

    # Erstelle neues Dokument (Platzhalter)
    composite_doc = Document(
        filename=f"Zusammengefügtes_Dokument_{datetime.now().strftime('%Y%m%d_%H%M%S')}.pdf",
        file_path=f"composite/{uuid.uuid4()}.pdf",  # Platzhalter
        file_type="application/pdf",
        is_composite=1,
        title=request.title,  # Kann None sein
        status=DocumentStatus.UPLOADED,  # Setze Status explizit
    )

    db.add(composite_doc)
    db.commit()
    db.refresh(composite_doc)

    # Verknüpfe Seiten mit zusammengesetztem Dokument
    for idx, page in enumerate(pages, start=1):
        # Erstelle Referenz-Dokument für jede Seite
        page_doc = Document(
            filename=f"{composite_doc.filename}_Seite_{idx}",
            file_path=page.file_path,
            file_type=page.file_type,
            parent_document_id=composite_doc.id,
            is_composite=0,
            page_number=idx,
        )
        db.add(page_doc)

    db.commit()

    return {
        "composite_document_id": composite_doc.id,
        "title": composite_doc.title or composite_doc.filename,
        "pages_count": len(pages),
        "page_ids": request.page_ids,
    }


@router.get("/{page_id}/inspect", response_model=PageInspectResponse)
def get_page_inspect(
    page_id: int,
    db: Session = Depends(get_db),
    sort: str | None = Query(
        None,
        description="Optional: 'reading_order' = BBoxen in Lesereihenfolge (oben→unten, links→rechts)",
    ),
    _user=Depends(require_page_view),
):
    """
    Hole Page Inspect Daten mit Bounding Boxes für Leaflet-View

    Returns:
        PageInspectResponse mit Bild-URL, Dimensionen und OCR-Ergebnissen mit BBoxes
    """
    page = db.query(DocumentPage).filter(DocumentPage.id == page_id).first()
    if not page:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Seite nicht gefunden"
        )

    # Lade Dokument für PDF-Pfad falls nötig
    document = db.query(Document).filter(Document.id == page.document_id).first()
    if not document:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Dokument nicht gefunden"
        )

    # Ermittle Bild-Dimensionen
    image_width = 0
    image_height = 0

    try:
        # Wenn Seite bereits ein Bild ist
        if page.file_path and page.file_type in ["png", "jpg", "jpeg"]:
            file_path = get_file_path(page.file_path)
            if file_path.exists() and PIL_AVAILABLE:
                img = Image.open(file_path)
                image_width, image_height = img.size
        else:
            # Extrahiere Seite aus PDF als Bild
            # Verwende die gleichen Dimensionen wie beim OCR (falls verfügbar)
            pdf_path = get_file_path(document.file_path)
            if pdf_path.exists():
                # Prüfe ob OCR-Ergebnisse vorhanden sind und verwende deren Dimensionen
                ocr_result = get_best_ocr_result_with_bbox_for_page(db, page_id)

                if ocr_result and ocr_result.image_width and ocr_result.image_height:
                    # Verwende OCR-Bild-Dimensionen (wichtig für korrekte BBox-Positionierung)
                    image_width = ocr_result.image_width
                    image_height = ocr_result.image_height
                    logging.info(
                        f"Verwende OCR-Bild-Dimensionen für Preview: {image_width}x{image_height}"
                    )
                else:
                    # Fallback: Extrahiere Seite und ermittle Dimensionen
                    img = extract_page_as_image(str(pdf_path), page.page_number)
                    image_width, image_height = img.size
    except Exception as e:
        logging.warning(f"Konnte Bild-Dimensionen nicht ermitteln: {e}")

    # Lade bestes OCR-Ergebnis mit BBox-Daten (OLLAMA_VISION oder PDF_NATIVE)
    ocr_result = get_best_ocr_result_with_bbox_for_page(db, page_id)
    ocr_results = [ocr_result] if ocr_result else []

    # Konvertiere zu Response-Schemas
    from src.rotary_archiv.api.schemas import BBoxItem

    ocr_result_responses = []
    use_reading_order = sort == "reading_order"
    for ocr_result in ocr_results:
        # Konvertiere bbox_data JSON zu BBoxItem-Liste (optional in Lesereihenfolge)
        bbox_items = None
        # Direkt aus bbox_data lesen (bereits geladen)
        if ocr_result.bbox_data:
            try:
                data_list = (
                    json.loads(ocr_result.bbox_data)
                    if isinstance(ocr_result.bbox_data, str)
                    else list(ocr_result.bbox_data)
                )
                if use_reading_order and data_list:
                    data_list = sort_bboxes_reading_order(data_list)
                bbox_items = [
                    BBoxItem(
                        text=item.get("text", ""),
                        bbox=item.get("bbox", []),
                        bbox_pixel=item.get("bbox_pixel", []),
                        review_status=item.get("review_status", "pending"),
                        reviewed_at=item.get("reviewed_at"),
                        reviewed_by=item.get("reviewed_by"),
                        ocr_results=item.get("ocr_results"),
                        llm_sight_reviews=item.get("llm_sight_reviews"),
                        differences=item.get("differences", []),
                        box_type=item.get("box_type"),
                        note_author=item.get("note_author"),
                        note_text=item.get("note_text"),
                        note_created_at=item.get("note_created_at"),
                        persistent_multibox_region=item.get(
                            "persistent_multibox_region"
                        ),
                    )
                    for item in data_list
                ]
            except Exception as e:
                logging.warning(f"Fehler beim Konvertieren von bbox_data: {e}")

        # Erstelle Response mit konvertierten BBox-Daten
        ocr_dict = {
            "id": ocr_result.id,
            "document_id": ocr_result.document_id,
            "document_page_id": ocr_result.document_page_id,
            "source": ocr_result.source,
            "engine_version": ocr_result.engine_version,
            "text": ocr_result.text,
            "confidence": ocr_result.confidence,
            "confidence_details": ocr_result.confidence_details,
            "processing_time_ms": ocr_result.processing_time_ms,
            "language": ocr_result.language,
            "error_message": ocr_result.error_message,
            "created_at": ocr_result.created_at,
            "bbox_data": bbox_items,
            "image_width": ocr_result.image_width,
            "image_height": ocr_result.image_height,
        }
        ocr_result_responses.append(OCRResultResponse(**ocr_dict))

    # Bild-URL (verwende preview endpoint)
    image_url = f"/api/pages/{page_id}/preview"

    # Verwende OCR-Bild-Dimensionen falls verfügbar (genauer für BBox-Koordinaten)
    # Falls keine OCR-Ergebnisse vorhanden, verwende die ermittelten Dimensionen
    if ocr_result_responses:
        # Verwende Dimensionen aus dem ersten OCR-Result (sollten alle gleich sein)
        ocr_result = ocr_result_responses[0]
        if ocr_result.image_width and ocr_result.image_height:
            image_width = ocr_result.image_width
            image_height = ocr_result.image_height
            logging.info(
                f"Verwende OCR-Bild-Dimensionen: {image_width}x{image_height} für Seite {page_id}"
            )

    return PageInspectResponse(
        page_id=page.id,
        document_id=page.document_id,
        page_number=page.page_number,
        image_url=image_url,
        image_width=image_width,
        image_height=image_height,
        deskew_angle=page.deskew_angle,
        ocr_results=ocr_result_responses,
    )


@router.get("/{page_id}/export-pdf")
def export_page_pdf(
    page_id: int,
    db: Session = Depends(get_db),
    _user=Depends(require_permission(Permissions.PAGE_EXPORT)),
):
    """
    Exportiert eine Seite als PDF: Original-Hintergrund plus durchsuchbarer,
    transparenter Text aus den OCR-Textboxen (50 % Deckkraft).
    """
    if not REPORTLAB_AVAILABLE:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="ReportLab ist für PDF-Export nicht verfügbar",
        )
    page = db.query(DocumentPage).filter(DocumentPage.id == page_id).first()
    if not page:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Seite nicht gefunden"
        )
    try:
        img = _load_page_as_pil(page, db, dpi=EXPORT_DPI)
    except HTTPException:
        raise
    except Exception as e:
        logging.warning(f"Seitenbild für Export nicht geladen: {e}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Seitenbild konnte nicht geladen werden",
        ) from e
    export_w, export_h = img.size
    ocr_width, ocr_height = export_w, export_h
    bbox_items: list[dict] = []
    ocr_result = get_best_ocr_result_with_bbox_for_page(db, page_id)
    if ocr_result and ocr_result.bbox_data:
        ocr_width = ocr_result.image_width or export_w
        ocr_height = ocr_result.image_height or export_h
        raw = ocr_result.bbox_data
        if isinstance(raw, str):
            raw = json.loads(raw)
        if isinstance(raw, list):
            bbox_items = raw
    try:
        pdf_buffer = build_page_pdf(
            img,
            bbox_items,
            ocr_width,
            ocr_height,
            dpi=EXPORT_DPI,
            text_opacity=DEFAULT_TEXT_OPACITY,
        )
    except Exception as e:
        logging.exception("PDF-Export fehlgeschlagen")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"PDF konnte nicht erstellt werden: {e}",
        ) from e
    filename = f"page_{page.page_number}.pdf"
    return StreamingResponse(
        pdf_buffer,
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
