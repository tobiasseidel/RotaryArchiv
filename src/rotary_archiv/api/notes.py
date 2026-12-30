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
from src.rotary_archiv.core.models import BBox, DocumentPage, User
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
    page_id: int | None = None
    # Übernahme der Autorenschaft (nur Admin oder herrenlose Notiz)
    note_author: str | None = None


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
    mine: bool
    assignable: bool


# ─── Helpers ────────────────────────────────────────────────────────────────


def _is_orphan_note(bbox: BBox, db: Session) -> bool:
    """Notiz ist herrenlos: kein Autor (Migration) oder ein Anzeigename
    bzw. ein Username, zu dem kein User-Konto mehr existiert."""
    if not bbox.note_author:
        return True
    return db.query(User.id).filter(User.username == bbox.note_author).first() is None


def _note_to_response(bbox: BBox, user: User, db: Session) -> NoteResponse:
    """BBox (note) → NoteResponse mit Document-Info

    `mine`/`assignable` brauchen den angemeldeten Nutzer: jede Notiz ist
    sichtbar, aber nur eigene dürfen geändert und herrenlose übernommen werden.
    """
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
        mine=bbox.note_author == user.username,
        assignable=user.role == "admin" or _is_orphan_note(bbox, db),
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
    return _note_to_response(bbox, user, db)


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
    return [
        _note_to_response(b, user, db) for b in q.order_by(BBox.created_at.desc()).all()
    ]


@router.get("/shared", response_model=list[NoteResponse])
def list_shared_notes(
    db: Session = Depends(get_db),
    user: User = Depends(require_permission(Permissions.NOTE_VIEW_SHARED)),
):
    """Alle geteilten Notizen (Admin/Editor laut Rechte-Matrix)."""
    notes = (
        db.query(BBox)
        .filter(
            BBox.box_type == "note",
            BBox.shared.is_(True),
        )
        .order_by(BBox.created_at.desc())
        .all()
    )
    return [_note_to_response(b, user, db) for b in notes]


@router.get("/all", response_model=list[NoteResponse])
def list_all_notes(
    db: Session = Depends(get_db),
    user: User = Depends(require_permission(Permissions.NOTE_VIEW_ALL)),
):
    """ALLE Notizen - ohne shared-/Autor-Filter (nur Admin).

    Steht vor `GET /{note_id}`, sonst würde die int-Route `/all` abfangen.
    """
    notes = (
        db.query(BBox)
        .filter(BBox.box_type == "note")
        .order_by(BBox.created_at.desc())
        .all()
    )
    return [_note_to_response(b, user, db) for b in notes]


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
    return _note_to_response(bbox, user, db)


@router.patch("/{note_id}", response_model=NoteResponse)
def update_note(
    note_id: int,
    body: NoteUpdate,
    db: Session = Depends(get_db),
    user: User = Depends(require_permission(Permissions.NOTE_UPDATE_OWN)),
):
    """Notiz bearbeiten, auf andere Seite verknüpfen oder herrenlose Notiz übernehmen."""
    bbox = _get_note_or_404(note_id, db)
    is_admin = user.role == "admin"

    # Übernahme der Autorenschaft: Admin darf immer, jede:r darf herrenlose
    # Notizen (NULL-Autor oder Username ohne User-Konto) übernehmen.
    if body.note_author is not None:
        if not is_admin and not _is_orphan_note(bbox, db):
            raise HTTPException(
                status_code=403, detail="Nur der Eigentümer darf bearbeiten"
            )
        bbox.note_author = body.note_author

    # Alles andere bleibt beim Eigentümer (wie bisher - auch für Admins)
    if (
        body.text is not None or body.shared is not None or body.page_id is not None
    ) and bbox.note_author != user.username:
        raise HTTPException(
            status_code=403, detail="Nur der Eigentümer darf bearbeiten"
        )

    if body.page_id is not None:
        page = db.query(DocumentPage).filter(DocumentPage.id == body.page_id).first()
        if not page:
            raise HTTPException(status_code=404, detail="Seite nicht gefunden")
        bbox.page_id = body.page_id
    if body.text is not None:
        bbox.note_text = body.text
    if body.shared is not None:
        bbox.shared = body.shared
    db.commit()
    db.refresh(bbox)
    return _note_to_response(bbox, user, db)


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
    return _note_to_response(bbox, user, db)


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
    return _note_to_response(bbox, user, db)
