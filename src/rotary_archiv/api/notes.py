"""
Persönliche Notizen-API
Jeder Auth-Nutzer kann Notizen erstellen, teilen und verwalten.
Notizen sind BBox-Einträge mit box_type=note.
"""
from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel
from sqlalchemy.orm import Session

from src.rotary_archiv.api.auth import require_permission
from src.rotary_archiv.core.database import get_db
from src.rotary_archiv.core.models import BBox, User
from src.rotary_archiv.core.permissions import Permissions

router = APIRouter(prefix="/api/notes", tags=["notes"])


# ─── Schemas ────────────────────────────────────────────────────────────────


class NoteCreate(BaseModel):
    text: str
    page_id: int | None = None
    ocr_result_id: int | None = None


class NoteUpdate(BaseModel):
    text: str | None = None
    shared: bool | None = None


class NoteResponse(BaseModel):
    id: int
    text: str | None
    shared: bool
    page_id: int | None
    ocr_result_id: int | None
    note_author: str | None
    created_at: str | None
    document_id: int | None = None
    page_number: int | None = None
    filename: str | None = None


# ─── Helpers ────────────────────────────────────────────────────────────────


def _note_to_response(bbox: BBox) -> NoteResponse:
    """BBox (note) → NoteResponse mit Document-Info"""
    document_id = None
    page_number = None
    filename = None
    if bbox.page:
        document_id = bbox.page.document_id
        page_number = bbox.page.page_number
        if bbox.page.document:
            filename = bbox.page.document.filename
    elif bbox.ocr_result and bbox.ocr_result.document_page:
        dp = bbox.ocr_result.document_page
        document_id = dp.document_id
        page_number = dp.page_number
        if dp.document:
            filename = dp.document.filename
    return NoteResponse(
        id=bbox.id,
        text=bbox.note_text,
        shared=bbox.shared,
        page_id=bbox.page_id,
        ocr_result_id=bbox.ocr_result_id,
        note_author=bbox.note_author,
        created_at=str(bbox.created_at) if bbox.created_at else None,
        document_id=document_id,
        page_number=page_number,
        filename=filename,
    )


def _get_note_or_404(note_id: int, db: Session) -> BBox:
    bbox = db.query(BBox).filter(BBox.id == note_id, BBox.box_type == "note").first()
    if not bbox:
        raise HTTPException(status_code=404, detail="Notiz nicht gefunden")
    return bbox


# ─── Endpoints ──────────────────────────────────────────────────────────────


@router.post("", response_model=NoteResponse, status_code=status.HTTP_201_CREATED)
def create_note(
    body: NoteCreate,
    db: Session = Depends(get_db),
    user: User = Depends(require_permission(Permissions.NOTE_CREATE)),
):
    """Neue persönliche Notiz erstellen."""
    if not body.page_id and not body.ocr_result_id:
        raise HTTPException(
            status_code=400,
            detail="Entweder page_id oder ocr_result_id muss angegeben werden",
        )
    bbox = BBox(
        box_type="note",
        note_text=body.text,
        note_author=user.username,
        page_id=body.page_id,
        ocr_result_id=body.ocr_result_id,
        shared=False,
    )
    db.add(bbox)
    db.commit()
    db.refresh(bbox)
    return _note_to_response(bbox)


@router.get("/me", response_model=list[NoteResponse])
def list_my_notes(
    shared_only: bool = Query(False, description="Nur geteilte Notizen"),
    db: Session = Depends(get_db),
    user: User = Depends(require_permission(Permissions.NOTE_VIEW_OWN)),
):
    """Meine eigenen Notizen auflisten."""
    q = db.query(BBox).filter(
        BBox.box_type == "note",
        BBox.note_author == user.username,
    )
    if shared_only:
        q = q.filter(BBox.shared.is_(True))
    return [_note_to_response(b) for b in q.order_by(BBox.created_at.desc()).all()]


@router.get("/shared", response_model=list[NoteResponse])
def list_shared_notes(
    db: Session = Depends(get_db),
    _user: User = Depends(require_permission(Permissions.NOTE_VIEW_SHARED)),
):
    """Alle geteilten Notizen (Editor/Admin)."""
    notes = (
        db.query(BBox)
        .filter(
            BBox.box_type == "note",
            BBox.shared.is_(True),
        )
        .order_by(BBox.created_at.desc())
        .all()
    )
    return [_note_to_response(b) for b in notes]


@router.get("/{note_id}", response_model=NoteResponse)
def get_note(
    note_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(require_permission(Permissions.NOTE_VIEW_OWN)),
):
    """Einzelne Notiz lesen (Eigentümer oder Admin)."""
    bbox = _get_note_or_404(note_id, db)
    if bbox.note_author != user.username and user.role != "admin":
        raise HTTPException(status_code=403, detail="Kein Zugriff auf diese Notiz")
    return _note_to_response(bbox)


@router.patch("/{note_id}", response_model=NoteResponse)
def update_note(
    note_id: int,
    body: NoteUpdate,
    db: Session = Depends(get_db),
    user: User = Depends(require_permission(Permissions.NOTE_UPDATE_OWN)),
):
    """Notiz bearbeiten oder teilen/un-teilen."""
    bbox = _get_note_or_404(note_id, db)
    if bbox.note_author != user.username:
        raise HTTPException(
            status_code=403, detail="Nur der Eigentümer darf bearbeiten"
        )
    if body.text is not None:
        bbox.note_text = body.text
    if body.shared is not None:
        bbox.shared = body.shared
    db.commit()
    db.refresh(bbox)
    return _note_to_response(bbox)


@router.delete("/{note_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_note(
    note_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(require_permission(Permissions.NOTE_DELETE_OWN)),
):
    """Notiz löschen (Eigentümer oder Admin)."""
    bbox = _get_note_or_404(note_id, db)
    if bbox.note_author != user.username and user.role != "admin":
        raise HTTPException(status_code=403, detail="Kein Zugriff auf diese Notiz")
    db.delete(bbox)
    db.commit()


@router.post("/{note_id}/share", response_model=NoteResponse)
def share_note(
    note_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(require_permission(Permissions.NOTE_SHARE_OWN)),
):
    """Notiz teilen (macht sie für Editors sichtbar)."""
    bbox = _get_note_or_404(note_id, db)
    if bbox.note_author != user.username:
        raise HTTPException(status_code=403, detail="Nur der Eigentümer darf teilen")
    bbox.shared = True
    db.commit()
    db.refresh(bbox)
    return _note_to_response(bbox)


@router.post("/{note_id}/unshare", response_model=NoteResponse)
def unshare_note(
    note_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(require_permission(Permissions.NOTE_SHARE_OWN)),
):
    """Notiz-Zugang wieder entziehen."""
    bbox = _get_note_or_404(note_id, db)
    if bbox.note_author != user.username:
        raise HTTPException(
            status_code=403, detail="Nur der Eigentúmer darf Zugang entziehen"
        )
    bbox.shared = False
    db.commit()
    db.refresh(bbox)
    return _note_to_response(bbox)
