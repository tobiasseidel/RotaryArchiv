"""
Admin CRUD API für Stories
"""
from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.orm import Session

from src.rotary_archiv.api.auth import require_permission
from src.rotary_archiv.api.schemas import (
    NoteRef,
    StoryCreate,
    StoryDetail,
    StoryResponse,
    StoryUpdate,
)
from src.rotary_archiv.core.database import get_db
from src.rotary_archiv.core.models import BBox, Story
from src.rotary_archiv.core.permissions import Permissions
from src.rotary_archiv.services.note_locations import note_orte

router = APIRouter(prefix="/api/stories", tags=["stories"])


def _ist_admin(user) -> bool:
    return str(getattr(user.role, "value", user.role)) == "admin"


def _story_to_detail(story: Story, db: Session) -> StoryDetail:
    """Hilfsfunktion: Story + Notes → StoryDetail"""
    bboxes = story.notes or []
    # Eine Abfrage fuer alle Notes, nicht zwei je Note (siehe note_locations).
    orte = note_orte(db, bboxes)
    notes: list[NoteRef] = []
    for bbox in bboxes:
        ort = orte[bbox.id]
        notes.append(
            NoteRef(
                id=bbox.id,
                note_text=bbox.note_text,
                note_author=bbox.note_author,
                page_id=ort.page_id,
                document_id=ort.document_id,
            )
        )
    return StoryDetail(
        id=story.id,
        slug=story.slug,
        title=story.title,
        teaser=story.teaser,
        body=story.body,
        epoch=story.epoch,
        image_url=story.image_url,
        is_published=story.is_published,
        is_featured=story.is_featured,
        created_by=story.created_by,
        created_at=story.created_at,
        updated_at=story.updated_at,
        notes=notes,
    )


def _update_note_assignment(
    story_id: int | None,
    note_ids: list[int],
    db: Session,
    user_role: str | None = None,
    username: str | None = None,
) -> None:
    """Setzt story_id auf die angegebenen Notes. Entfernt Zuweisung von allen nicht mehr enthaltenen.
    Nur Notizen die geteilt sind oder dem Editor gehören dürfen verknüpft werden."""
    if not note_ids:
        return

    # Erlaubte Notes: NUR geteilte (Admin darf alle)
    allowed_q = db.query(BBox.id).filter(
        BBox.id.in_(note_ids),
        BBox.box_type == "note",
    )
    if user_role != "admin":
        allowed_q = allowed_q.filter(BBox.shared.is_(True))
    allowed_ids = {row[0] for row in allowed_q.all()}

    if not allowed_ids:
        return

    # Alte Zuweisungen für diese Story lösen
    if story_id is not None:
        db.query(BBox).filter(
            BBox.story_id == story_id,
            BBox.box_type == "note",
            ~BBox.id.in_(allowed_ids),
        ).update({"story_id": None}, synchronize_session="fetch")
    # Neue Zuweisungen setzen
    db.query(BBox).filter(
        BBox.id.in_(allowed_ids),
        BBox.box_type == "note",
    ).update({"story_id": story_id}, synchronize_session="fetch")


@router.get("", response_model=list[StoryResponse])
def list_stories(
    published: bool | None = Query(None, description="Filter: nur publizierte"),
    featured: bool | None = Query(None, description="Filter: nur gefeaturete"),
    db: Session = Depends(get_db),
    _user=Depends(require_permission(Permissions.STORY_VIEW)),
):
    """Alle Stories, optional gefiltert."""
    q = db.query(Story)
    if published is not None:
        q = q.filter(Story.is_published == published)
    if featured is not None:
        q = q.filter(Story.is_featured == featured)
    return q.order_by(Story.updated_at.desc()).all()


@router.get("/{story_id}", response_model=StoryDetail)
def get_story(
    story_id: int,
    db: Session = Depends(get_db),
    _user=Depends(require_permission(Permissions.STORY_VIEW)),
):
    """Story-Detail inkl. verknüpfter Notes."""
    story = db.query(Story).filter(Story.id == story_id).first()
    if not story:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Story nicht gefunden"
        )
    return _story_to_detail(story, db)


@router.post("", response_model=StoryDetail, status_code=status.HTTP_201_CREATED)
def create_story(
    body: StoryCreate,
    db: Session = Depends(get_db),
    user=Depends(require_permission(Permissions.STORY_CREATE)),
):
    """Neue Story anlegen und optional Notes zuweisen."""
    # STORY_PUBLISH ist admin-only; ein Editor darf keine Story direkt
    # veroeffentlichen oder als Featured markieren. created_by kommt aus
    # der Session, nicht aus dem Request-Body (nicht faelschbar).
    if not _ist_admin(user) and (body.is_published or body.is_featured):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Nur Admins dürfen Stories veröffentlichen oder featuren",
        )
    existing = db.query(Story).filter(Story.slug == body.slug).first()
    if existing:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Story mit slug '{body.slug}' existiert bereits",
        )
    story = Story(
        slug=body.slug,
        title=body.title,
        teaser=body.teaser,
        body=body.body,
        epoch=body.epoch,
        image_url=body.image_url,
        is_published=body.is_published,
        is_featured=body.is_featured,
        created_by=user.username,
    )
    db.add(story)
    db.flush()  # story.id generieren
    if body.note_ids:
        _update_note_assignment(
            story.id,
            body.note_ids,
            db,
            user_role=user.role,
            username=user.username,
        )
    db.commit()
    db.refresh(story)
    return _story_to_detail(story, db)


@router.patch("/{story_id}", response_model=StoryDetail)
def update_story(
    story_id: int,
    body: StoryUpdate,
    db: Session = Depends(get_db),
    user=Depends(require_permission(Permissions.STORY_UPDATE)),
):
    """Story aktualisieren (Body, Notes, Featured, Published)."""
    story = db.query(Story).filter(Story.id == story_id).first()
    if not story:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Story nicht gefunden"
        )

    update_data = body.model_dump(exclude_unset=True, exclude={"note_ids"})
    if not _ist_admin(user):
        # Nur echte Aenderungen an Publish/Featured verbieten -- ein
        # vollstaendiges Formular, das den unveraenderten Wert mitsendet,
        # soll beim normalen Bearbeiten nicht scheitern.
        for feld in ("is_published", "is_featured"):
            if feld in update_data and update_data[feld] != getattr(story, feld):
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail=("Nur Admins dürfen Stories veröffentlichen oder featuren"),
                )
    for field, value in update_data.items():
        setattr(story, field, value)
    db.flush()
    if body.note_ids is not None:
        _update_note_assignment(
            story.id,
            body.note_ids,
            db,
            user_role=user.role,
            username=user.username,
        )
    db.commit()
    db.refresh(story)
    return _story_to_detail(story, db)


@router.delete("/{story_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_story(
    story_id: int,
    db: Session = Depends(get_db),
    _user=Depends(require_permission(Permissions.STORY_DELETE)),
):
    """Story löschen. Notes werden wieder unassigned (SET NULL durch FK)."""
    story = db.query(Story).filter(Story.id == story_id).first()
    if not story:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Story nicht gefunden"
        )
    db.delete(story)
    db.commit()
