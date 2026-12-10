"""
API für übergreifende Erschließungs-Übersicht (Listen ohne page_id).
Endpoints: entities (Personen), pages (Seiten mit Boxen), boxes (alle Boxen).
"""

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field
from sqlalchemy import func
from sqlalchemy.orm import Session

from src.rotary_archiv.api.auth import require_permission
from src.rotary_archiv.core.database import get_db
from src.rotary_archiv.core.models import (
    Document,
    DocumentPage,
    ErschliessungsBox,
)
from src.rotary_archiv.core.permissions import Permissions
from src.rotary_archiv.core.triplestore import ROTARY, get_triplestore
from src.rotary_archiv.wikidata.matcher import WikidataMatcher

router = APIRouter(
    prefix="/api/erschliessung-overview", tags=["erschliessung-overview"]
)

RELATION_BY_PROPERTY = {
    "P551": "residence",
    "P937": "work",
    "P276": "event",
}


class PlaceCoordinatesBody(BaseModel):
    """Body für Koordinaten-Update eines Orts."""

    lat: float = Field(..., ge=-90, le=90)
    lon: float = Field(..., ge=-180, le=180)


class EntityUpdateBody(BaseModel):
    """Body für Update einer Person/Place im Triplestore (globales Editieren)."""

    name: str | None = None
    main_image_url: str | None = None
    wikidata_id: str | None = None
    claim_values: dict | None = None
    claim_value_labels: dict | None = None
    historical_address: str | None = None
    adressbuch_url: str | None = None
    adressbuch_page: str | None = None


def _person_uri_from_id(entity_id: str) -> str:
    """Aus lokalem Teil (z. B. Person_abc) die volle Person-URI bauen."""
    if not entity_id or not entity_id.strip():
        raise ValueError("entity_id leer")
    local = entity_id.strip()
    if local.startswith("http://") or local.startswith("https://"):
        return local
    return str(ROTARY[local])


@router.get("/entities")
def list_entities(
    document_id: int | None = Query(
        None, description="Nur Entities aus diesem Dokument"
    ),
    page_id: int | None = Query(None, description="Nur Entities auf dieser Seite"),
    db: Session = Depends(get_db),
):
    """
    Alle verknüpften Personen (distinct entity_uri) aus Erschließungs-Boxen.
    Optional gefiltert nach document_id und/oder page_id.
    """
    q = (
        db.query(
            ErschliessungsBox.entity_uri,
            ErschliessungsBox.document_page_id,
            ErschliessungsBox.name,
        )
        .filter(
            ErschliessungsBox.box_type == "entity",
            ErschliessungsBox.entity_uri.isnot(None),
        )
        .filter(ErschliessungsBox.entity_uri != "")
    )
    if page_id is not None:
        q = q.filter(ErschliessungsBox.document_page_id == page_id)
    elif document_id is not None:
        q = q.join(DocumentPage).filter(DocumentPage.document_id == document_id)
    rows = q.all()

    # Nur Person-URIs (Orte haben Place_ im URI und werden in /places gelistet)
    by_uri: dict[str, dict] = {}
    for entity_uri, doc_page_id, name in rows:
        if not entity_uri or "Person_" not in entity_uri:
            continue
        if entity_uri not in by_uri:
            by_uri[entity_uri] = {
                "entity_uri": entity_uri,
                "name": name,
                "page_ids": [],
            }
        by_uri[entity_uri]["page_ids"].append(doc_page_id)

    # Distinct page_ids
    for ent in by_uri.values():
        ent["page_ids"] = list(dict.fromkeys(ent["page_ids"]))

    ts = get_triplestore()
    result = []
    for uri, data in by_uri.items():
        details = ts.get_person_details(uri)
        if details:
            data["name"] = details.get("name") or data["name"]
            data["main_image_url"] = details.get("main_image_url")
        else:
            data["main_image_url"] = None
        # Lokaler Teil der URI für Detail-Link (z. B. Person_abc)
        data["entity_id"] = uri.split("/")[-1].split("#")[0] if uri else ""
        result.append(data)

    return {"entities": result}


@router.get("/entities/{entity_id}")
def get_entity_details(
    entity_id: str,
    db: Session = Depends(get_db),
):
    """
    Details einer Person oder eines Orts (für Aufklappen / Zur Karte).
    entity_id: lokaler Teil der URI (z. B. Person_abc oder Place_abc).
    Bei Person: claim_values, claim_value_labels, property_labels.
    Bei Place: lat, lon, main_image_url.
    """
    try:
        entity_uri = _person_uri_from_id(entity_id)
    except ValueError as e:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=str(e)
        ) from e

    ts = get_triplestore()
    if "Place_" in entity_uri:
        details = ts.get_place_details(entity_uri)
        if not details:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="Ort nicht gefunden"
            )
        return {
            "entity_uri": entity_uri,
            "entity_type": "place",
            "name": details.get("name"),
            "wikidata_id": details.get("wikidata_id"),
            "main_image_url": details.get("main_image_url"),
            "lat": details.get("lat"),
            "lon": details.get("lon"),
            "historical_address": details.get("historical_address"),
            "adressbuch_url": details.get("adressbuch_url"),
            "adressbuch_page": details.get("adressbuch_page"),
        }
    details = ts.get_person_details(entity_uri)
    if not details:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Person nicht gefunden"
        )

    claim_values = details.get("claim_values") or {}
    claim_value_labels = details.get("claim_value_labels") or {}
    prop_ids = list(claim_values.keys())
    property_labels: dict[str, str] = {}
    if prop_ids:
        matcher = WikidataMatcher()
        property_labels = matcher.client.get_labels(prop_ids, language="de")

    return {
        "entity_uri": entity_uri,
        "entity_type": "person",
        "name": details.get("name"),
        "wikidata_id": details.get("wikidata_id"),
        "claim_values": claim_values,
        "claim_value_labels": claim_value_labels,
        "property_labels": property_labels,
        "main_image_url": details.get("main_image_url"),
    }


@router.patch("/entities/{entity_id}")
def update_entity(
    entity_id: str,
    body: EntityUpdateBody,
    _user=Depends(require_permission(Permissions.ERSCHLIESSUNG_EDIT)),
):
    """
    Person oder Place direkt im Triplestore aktualisieren (globales Editieren ohne Box).
    entity_id: lokaler Teil der URI (z. B. Person_abc oder Place_abc).
    """
    try:
        entity_uri = _person_uri_from_id(entity_id)
    except ValueError as e:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=str(e)
        ) from e

    if (
        body.name is None
        and body.wikidata_id is None
        and body.claim_values is None
        and body.claim_value_labels is None
        and body.main_image_url is None
    ):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Keine Felder zum Aktualisieren angegeben",
        )

    ts = get_triplestore()

    if "Place_" in entity_uri:
        details = ts.get_place_details(entity_uri)
        if not details:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="Ort nicht gefunden"
            )
        current_name = details.get("name") or ""
        new_name = body.name if body.name is not None else current_name
        current_lat = details.get("lat")
        current_lon = details.get("lon")
        current_hist_addr = details.get("historical_address")
        current_ab_url = details.get("adressbuch_url")
        current_ab_page = details.get("adressbuch_page")
        ts.update_place(
            entity_uri,
            new_name,
            lat=current_lat,
            lon=current_lon,
            historical_address=body.historical_address
            if body.historical_address is not None
            else current_hist_addr,
            adressbuch_url=body.adressbuch_url
            if body.adressbuch_url is not None
            else current_ab_url,
            adressbuch_page=body.adressbuch_page
            if body.adressbuch_page is not None
            else current_ab_page,
        )
        return {"entity_uri": entity_uri, "success": True}

    details = ts.get_person_details(entity_uri)
    if not details:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Person nicht gefunden"
        )

    name = body.name if body.name is not None else details.get("name") or ""
    ts.update_person(
        entity_uri,
        name,
        wikidata_id=body.wikidata_id,
        claim_values=body.claim_values,
        claim_value_labels=body.claim_value_labels,
        main_image_url=body.main_image_url,
        update_main_image=body.main_image_url is not None,
    )
    return {"entity_uri": entity_uri, "success": True}


@router.get("/pages")
def list_pages_with_boxes(
    document_id: int | None = Query(None, description="Nur Seiten dieses Dokuments"),
    db: Session = Depends(get_db),
):
    """Alle Seiten, die mindestens eine Erschließungs-Box haben. Optional Filter nach document_id."""
    q = (
        db.query(
            DocumentPage.id.label("page_id"),
            DocumentPage.document_id,
            DocumentPage.page_number,
            Document.title.label("document_title"),
            func.count(ErschliessungsBox.id).label("box_count"),
        )
        .join(ErschliessungsBox, ErschliessungsBox.document_page_id == DocumentPage.id)
        .join(Document, Document.id == DocumentPage.document_id)
        .group_by(
            DocumentPage.id,
            DocumentPage.document_id,
            DocumentPage.page_number,
            Document.title,
        )
    )
    if document_id is not None:
        q = q.filter(DocumentPage.document_id == document_id)
    rows = q.all()

    return {
        "pages": [
            {
                "page_id": r.page_id,
                "document_id": r.document_id,
                "page_number": r.page_number,
                "document_title": r.document_title or "",
                "box_count": r.box_count,
            }
            for r in rows
        ]
    }


@router.get("/boxes")
def list_boxes(
    document_id: int | None = Query(None, description="Nur Boxen aus diesem Dokument"),
    page_id: int | None = Query(None, description="Nur Boxen auf dieser Seite"),
    db: Session = Depends(get_db),
):
    """Alle Erschließungs-Boxen, optional gefiltert nach document_id und/oder page_id."""
    q = (
        db.query(
            ErschliessungsBox,
            DocumentPage.document_id,
            Document.title.label("document_title"),
        )
        .join(DocumentPage, DocumentPage.id == ErschliessungsBox.document_page_id)
        .join(Document, Document.id == DocumentPage.document_id)
    )
    if page_id is not None:
        q = q.filter(ErschliessungsBox.document_page_id == page_id)
    if document_id is not None:
        q = q.filter(DocumentPage.document_id == document_id)
    rows = q.all()

    ts = get_triplestore()
    result = []
    for box, doc_id, doc_title in rows:
        main_image_url = None
        if box.entity_uri:
            if "Place_" in box.entity_uri:
                details = ts.get_place_details(box.entity_uri)
            else:
                details = ts.get_person_details(box.entity_uri)
            if details:
                main_image_url = details.get("main_image_url")
        result.append(
            {
                "id": box.id,
                "page_id": box.document_page_id,
                "document_id": doc_id,
                "document_title": doc_title or "",
                "bbox": box.bbox,
                "box_type": box.box_type,
                "entity_uri": box.entity_uri,
                "name": box.name,
                "main_image_url": main_image_url,
            }
        )

    return {"boxes": result}


@router.get("/places")
def list_places(
    document_id: int | None = Query(None, description="Nur Orten aus diesem Dokument"),
    page_id: int | None = Query(None, description="Nur Orten auf dieser Seite"),
    db: Session = Depends(get_db),
):
    """
    Alle erschlossenen Orten mit Koordinaten (für Erschließungskarte).
    Nur Orten, die mindestens lat/lon im Triplestore haben.
    """
    q = (
        db.query(
            ErschliessungsBox.entity_uri,
            ErschliessungsBox.document_page_id,
            ErschliessungsBox.name,
        )
        .filter(ErschliessungsBox.box_type == "entity")
        .filter(ErschliessungsBox.entity_type == "place")
        .filter(ErschliessungsBox.entity_uri.isnot(None))
        .filter(ErschliessungsBox.entity_uri != "")
    )
    if page_id is not None:
        q = q.filter(ErschliessungsBox.document_page_id == page_id)
    elif document_id is not None:
        q = q.join(DocumentPage).filter(DocumentPage.document_id == document_id)
    rows = q.all()

    by_uri: dict[str, list[int]] = {}
    for entity_uri, doc_page_id, _name in rows:
        if "Place_" not in entity_uri:
            continue
        if entity_uri not in by_uri:
            by_uri[entity_uri] = []
        by_uri[entity_uri].append(doc_page_id)

    ts = get_triplestore()
    result = []
    for uri, page_ids in by_uri.items():
        details = ts.get_place_details(uri)
        if not details or details.get("lat") is None or details.get("lon") is None:
            continue
        stmt_rows = ts.list_statements_for_object(uri)
        relation_types: set[str] = set()
        linked_persons_by_uri: dict[str, dict] = {}
        for row in stmt_rows:
            subject_uri = row.get("subject") or ""
            predicate_uri = row.get("predicate") or ""
            prop_id = (
                predicate_uri.split("/prop/direct/")[-1]
                if "/prop/direct/" in predicate_uri
                else None
            )
            relation_type = RELATION_BY_PROPERTY.get(prop_id or "")
            if relation_type:
                relation_types.add(relation_type)
            if relation_type in {"residence", "work"} and "Person_" in subject_uri:
                p = linked_persons_by_uri.get(subject_uri)
                if not p:
                    person_details = ts.get_person_details(subject_uri) or {}
                    p = {
                        "entity_uri": subject_uri,
                        "name": person_details.get("name")
                        or subject_uri.split("/")[-1],
                        "main_image_url": person_details.get("main_image_url"),
                        "relation_types": [],
                    }
                    linked_persons_by_uri[subject_uri] = p
                if relation_type not in p["relation_types"]:
                    p["relation_types"].append(relation_type)
        place_id = uri.split("/")[-1].split("#")[0] if uri else ""
        result.append(
            {
                "place_uri": uri,
                "place_id": place_id,
                "name": details.get("name") or "",
                "lat": details["lat"],
                "lon": details["lon"],
                "main_image_url": details.get("main_image_url"),
                "historical_address": details.get("historical_address"),
                "adressbuch_url": details.get("adressbuch_url"),
                "adressbuch_page": details.get("adressbuch_page"),
                "page_ids": list(dict.fromkeys(page_ids)),
                "relation_types": sorted(relation_types),
                "linked_persons": list(linked_persons_by_uri.values()),
            }
        )
    return {"places": result}


@router.patch("/places/{place_id}")
def update_place_coordinates(
    place_id: str,
    body: PlaceCoordinatesBody,
    _user=Depends(require_permission(Permissions.ERSCHLIESSUNG_EDIT)),
):
    """
    Koordinaten eines Orts setzen (z. B. aus Erschließungskarte oder „Zur Karte“).
    place_id: lokaler Teil der URI (z. B. Place_abc).
    """
    try:
        place_uri = _person_uri_from_id(place_id)
    except ValueError as e:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=str(e)
        ) from e
    if "Place_" not in place_uri:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="Keine Place-URI"
        )
    ts = get_triplestore()
    details = ts.get_place_details(place_uri)
    if not details:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Ort nicht gefunden"
        )
    ts.update_place(
        place_uri,
        details["name"] or "",
        lat=body.lat,
        lon=body.lon,
    )
    return {"place_uri": place_uri, "lat": body.lat, "lon": body.lon}


@router.get("/notes")
def list_notes(
    search: str | None = Query(None, description="Volltextsuche in Notizen"),
    document_id: int | None = Query(
        None, description="Nur Notizen aus diesem Dokument"
    ),
    unassigned: bool | None = Query(
        None, description="True = nur Notizen ohne Story, False = nur mit Story"
    ),
    limit: int = Query(100, ge=1, le=1000, description="Maximale Anzahl Notizen"),
    db: Session = Depends(get_db),
    _user=Depends(require_permission(Permissions.NOTE_VIEW_ALL)),
):
    """
    Alle Notiz-Boxen aus neuer bboxes Tabelle abrufen.
    Nutzt Index auf box_type - SEHR SCHNELL!
    """
    from src.rotary_archiv.core.models import BBox, DocumentPage, OCRResult

    # BBox → OCRResult → DocumentPage für richtige page_id
    q = (
        db.query(
            BBox.id,
            BBox.note_text,
            BBox.note_author,
            BBox.story_id,
            OCRResult.document_page_id,
            DocumentPage.document_id,
        )
        .join(OCRResult, BBox.ocr_result_id == OCRResult.id)
        .join(DocumentPage, OCRResult.document_page_id == DocumentPage.id)
        .filter(BBox.box_type == "note")
    )

    if document_id is not None:
        q = q.filter(DocumentPage.document_id == document_id)

    if search and search.strip():
        search_term = f"%{search.strip()}%"
        q = q.filter(BBox.note_text.ilike(search_term))

    if unassigned is True:
        q = q.filter(BBox.story_id.is_(None))
    elif unassigned is False:
        q = q.filter(BBox.story_id.isnot(None))

    results = q.limit(limit).all()

    notes = []
    for bbox_id, note_text, note_author, story_id, page_id, doc_id in results:
        notes.append(
            {
                "id": bbox_id,
                "note_text": note_text,
                "note_author": note_author,
                "story_id": story_id,
                "page_id": page_id,
                "document_id": doc_id,
            }
        )

    return {"notes": notes}


EVENT_TYPE_RANK = {
    "president": 1,
    "board": 2,
    "membership": 3,
    "vortrag": 4,
    "diskussion": 5,
    "gast": 6,
}

RANGE_TYPES = {"president", "board", "membership"}
POINT_TYPES = {"vortrag", "diskussion", "gast"}


@router.get("/events")
def list_events(
    from_year: int | None = Query(None, description="Start-Jahr für Filter"),
    to_year: int | None = Query(None, description="End-Jahr für Filter"),
    event_types: str | None = Query(None, description="Kommagetrennte Event-Typen"),
    db: Session = Depends(get_db),
):
    """
    Alle Events (Mitgliedschaften, Vorträge, etc.) als Timeline-Daten.
    Optional gefiltert nach Jahr und/oder Event-Typen.
    """
    allowed_types = None
    if event_types:
        allowed_types = [t.strip() for t in event_types.split(",") if t.strip()]

    q = db.query(ErschliessungsBox).filter(ErschliessungsBox.event_type.isnot(None))
    rows = q.all()

    if from_year is not None or to_year is not None:
        filtered_rows = []
        for row in rows:
            if row.start_date:
                if from_year is not None and row.start_date.year < from_year:
                    continue
                if to_year is not None and row.start_date.year > to_year:
                    continue
            if row.end_date:
                if from_year is not None and row.end_date.year < from_year:
                    continue
                if to_year is not None and row.end_date.year > to_year:
                    continue
            if (
                not row.start_date
                and not row.end_date
                and (from_year is not None or to_year is not None)
            ):
                continue
            filtered_rows.append(row)
        rows = filtered_rows

    if allowed_types:
        rows = [r for r in rows if r.event_type in allowed_types]

    by_person: dict[str, dict] = {}
    for row in rows:
        if not row.entity_uri or "Person_" not in row.entity_uri:
            continue

        if row.entity_uri not in by_person:
            by_person[row.entity_uri] = {
                "entity_uri": row.entity_uri,
                "person_name": row.name or "",
                "ranges": [],
                "points": [],
            }

        event_data = {
            "type": row.event_type,
            "page_id": row.document_page_id,
        }
        if row.start_date:
            event_data["start"] = row.start_date.isoformat()
        if row.end_date:
            event_data["end"] = row.end_date.isoformat()
        elif row.start_date and row.event_type in RANGE_TYPES:
            event_data["end"] = row.start_date.isoformat()

        if row.event_type in RANGE_TYPES:
            by_person[row.entity_uri]["ranges"].append(event_data)
        else:
            by_person[row.entity_uri]["points"].append(event_data)

    ts = get_triplestore()
    result = []
    for uri, data in by_person.items():
        details = ts.get_person_details(uri)
        if details:
            data["person_name"] = details.get("name") or data["person_name"]
            data["main_image_url"] = details.get("main_image_url")

        data["entity_id"] = uri.split("/")[-1].split("#")[0] if uri else ""

        highest_rank = 999
        for r in data["ranges"]:
            rank = EVENT_TYPE_RANK.get(r["type"], 999)
            if rank < highest_rank:
                highest_rank = rank
        for p in data["points"]:
            rank = EVENT_TYPE_RANK.get(p["type"], 999)
            if rank < highest_rank:
                highest_rank = rank
        data["sort_rank"] = highest_rank

        result.append(data)

    result.sort(key=lambda x: (x["sort_rank"], x["person_name"] or ""))

    return {"events": result}
