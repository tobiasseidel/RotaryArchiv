"""Notizen-API: Reiter „Meine/Geteilte/Alle" und Übernahme herrenloser Notizen.

Hintergrund: bei migrierten Alt-Notizen kann ``note_author`` NULL oder ein
Anzeigenamen (statt Username) sein - diese Notizen waren vorher „herrenlos"
und in keiner Liste sichtbar. Künftig gilt: alle Nutzer sehen alles,
schreiben nur eigene Notizen, herrenlose Notizen darf man übernehmen.

Getestet über die echte HTTP-Kette inklusive Session-Cookie (Muster
``test_auth_endpunkte.py``): In-Memory-DB per ``dependency_overrides``,
Anmeldung über ``/auth/login``.
"""

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from src.rotary_archiv.core.database import get_db
from src.rotary_archiv.core.models import (
    Base,
    BBox,
    Document,
    DocumentPage,
    UserRole,
)
from src.rotary_archiv.main import app
from src.rotary_archiv.services.auth_service import create_user

client = TestClient(app)

PASSWORT = "sicheres-passwort-1"


@pytest.fixture()
def db():
    """In-Memory-Datenbank mit Benutzern und zwei Seiten fuer jede Testfunktion."""
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine)()

    create_user(session, "admin1", "Admin", PASSWORT, role=UserRole.ADMIN)
    create_user(session, "viewer1", "Betrachter", PASSWORT, role=UserRole.VIEWER)
    # Bestehender fremder Autor - seine Notizen sind NICHT herrenlos.
    create_user(session, "fremd1", "Fremd", PASSWORT, role=UserRole.EDITOR)

    dokument = Document(filename="test.pdf", file_path="test.pdf", file_type="pdf")
    session.add(dokument)
    session.commit()
    for nummer in (1, 2):
        session.add(
            DocumentPage(document_id=dokument.id, page_number=nummer, file_type="pdf")
        )
    session.commit()

    def _override_db():
        yield session

    app.dependency_overrides[get_db] = _override_db
    try:
        yield session
    finally:
        app.dependency_overrides.pop(get_db, None)
        # Cookies aus dem Test davor entfernen, sonst wirkt ein Token des
        # vorherigen Tests in der naechsten Funktion weiter.
        client.cookies.clear()


def anmelden(username: str, password: str = PASSWORT):
    """Einloggen und das Ergebnis zurueckgeben (Cookie bleibt im Client)."""
    return client.post("/auth/login", json={"username": username, "password": password})


def notiz_anlegen(
    db,
    autor: str | None,
    text: str = "Notiz",
    shared: bool = False,
    page_id: int | None = None,
) -> int:
    """Notiz direkt in der DB anlegen (auch mit fremdem/NULL-Autor)."""
    bbox = BBox(
        box_type="note",
        note_text=text,
        note_author=autor,
        shared=shared,
        page_id=page_id,
    )
    db.add(bbox)
    db.commit()
    db.refresh(bbox)
    return bbox.id


def seiten_ids(db) -> list[int]:
    return [p.id for p in db.query(DocumentPage).order_by(DocumentPage.id).all()]


# ─── GET /api/notes/all ────────────────────────────────────────────────────


@pytest.mark.api
@pytest.mark.unit
def test_notes_all_zeigt_auch_fremde_und_herrenlose_notizen(db):
    """Admin sieht alle Notizen - fremder Autor, Anzeigename ohne Konto, NULL."""
    eigene = notiz_anlegen(db, "admin1", "meine")
    fremd = notiz_anlegen(db, "fremd1", "fremde")
    herrenlos = notiz_anlegen(db, None, "ohne autor")
    altname = notiz_anlegen(db, "Alter Anzeigename", "migriert")

    anmelden("admin1")
    antwort = client.get("/api/notes/all")
    assert antwort.status_code == 200
    ids = {n["id"] for n in antwort.json()}
    assert ids >= {eigene, fremd, herrenlos, altname}


@pytest.mark.api
@pytest.mark.unit
def test_notes_all_ist_admin_sache(db):
    """Viewer und Editor duerfen die globale Notizliste nicht lesen."""
    notiz_anlegen(db, "fremd1", "fremd")

    anmelden("viewer1")
    assert client.get("/api/notes/all").status_code == 403

    client.cookies.clear()
    anmelden("fremd1")
    assert client.get("/api/notes/all").status_code == 403


@pytest.mark.api
@pytest.mark.unit
def test_notes_all_ohne_anmeldung_ist_401(db):
    """Ohne Cookie bleibt die Liste geschlossen."""
    notiz_anlegen(db, "viewer1", "meine")
    assert client.get("/api/notes/all").status_code == 401


@pytest.mark.api
@pytest.mark.unit
def test_notes_all_ignoriert_box_typ_note(db):
    """Nur box_type=note landet in der Liste (kein OCR-BBox-Muell)."""
    note = notiz_anlegen(db, "viewer1", "notiz")
    db.add(
        BBox(
            box_type="ocr",
            note_text="keine notiz",
            note_author="viewer1",
            bbox=[0, 0, 1, 1],
        )
    )
    db.commit()

    anmelden("admin1")
    ids = {n["id"] for n in client.get("/api/notes/all").json()}
    assert note in ids
    assert len(ids) == 1


# ─── GET /api/notes/shared ─────────────────────────────────────────────────


@pytest.mark.api
@pytest.mark.unit
def test_notes_shared_fuer_viewer_gesperrt_editor_erlaubt(db):
    """Rechte-Matrix: /shared nur Admin/Editor, Viewer nicht."""
    geteilt = notiz_anlegen(db, "fremd1", "geteilt", shared=True)
    privat = notiz_anlegen(db, "fremd1", "privat", shared=False)

    anmelden("viewer1")
    assert client.get("/api/notes/shared").status_code == 403

    client.cookies.clear()
    anmelden("fremd1")  # Editor
    antwort = client.get("/api/notes/shared")
    assert antwort.status_code == 200
    ids = {n["id"] for n in antwort.json()}
    assert geteilt in ids
    assert privat not in ids


@pytest.mark.api
@pytest.mark.unit
def test_notes_shared_ohne_anmeldung_ist_401(db):
    assert client.get("/api/notes/shared").status_code == 401


# ─── PATCH page_id ─────────────────────────────────────────────────────────


@pytest.mark.api
@pytest.mark.unit
def test_patch_page_id_setzt_gueltige_seite(db):
    seiten = seiten_ids(db)
    anmelden("viewer1")
    created = client.post(
        "/api/notes", json={"text": "an Seite 1", "page_id": seiten[0]}
    )
    assert created.status_code == 201
    note_id = created.json()["id"]

    antwort = client.patch(f"/api/notes/{note_id}", json={"page_id": seiten[1]})
    assert antwort.status_code == 200
    assert antwort.json()["page_id"] == seiten[1]


@pytest.mark.api
@pytest.mark.unit
def test_patch_page_id_unbekannte_seite_ist_fehler(db):
    seiten = seiten_ids(db)
    anmelden("viewer1")
    created = client.post(
        "/api/notes", json={"text": "an Seite 1", "page_id": seiten[0]}
    )
    note_id = created.json()["id"]

    antwort = client.patch(f"/api/notes/{note_id}", json={"page_id": 999999})
    assert antwort.status_code == 404
    # Die Notiz bleibt unangetastet.
    assert client.get(f"/api/notes/{note_id}").json()["page_id"] == seiten[0]


@pytest.mark.api
@pytest.mark.unit
def test_patch_page_id_fremde_notiz_ist_403(db):
    """Seiten-Wechsel gehoert wie text/shared zum Owner-Check."""
    seiten = seiten_ids(db)
    note_id = notiz_anlegen(db, "fremd1", "fremd", page_id=seiten[0])

    anmelden("viewer1")
    antwort = client.patch(f"/api/notes/{note_id}", json={"page_id": seiten[1]})
    assert antwort.status_code == 403


# ─── PATCH note_author (Uebernahme) ────────────────────────────────────────


@pytest.mark.api
@pytest.mark.unit
def test_admin_darf_herrenlose_fremde_notiz_uebernehmen(db):
    note_id = notiz_anlegen(db, None, "herrenlos")

    anmelden("admin1")
    antwort = client.patch(f"/api/notes/{note_id}", json={"note_author": "admin1"})
    assert antwort.status_code == 200
    assert antwort.json()["note_author"] == "admin1"


@pytest.mark.api
@pytest.mark.unit
def test_nicht_admin_darf_notiz_mit_bestehendem_autor_nicht_uebernehmen(db):
    note_id = notiz_anlegen(db, "fremd1", "fremd")

    anmelden("viewer1")
    antwort = client.patch(f"/api/notes/{note_id}", json={"note_author": "viewer1"})
    assert antwort.status_code == 403
    # Unveraendert: weiterhin fremd1's Notiz (GET /{id} wuerde viewer1 403 geben).
    client.cookies.clear()
    anmelden("admin1")
    nach = {n["id"]: n for n in client.get("/api/notes/all").json()}
    assert nach[note_id]["note_author"] == "fremd1"


@pytest.mark.api
@pytest.mark.unit
def test_jeder_darf_herrenlose_notiz_uebernehmen(db):
    """Auch ein Nicht-Admin darf eine Notiz ohne (gültigen) Autor übernehmen."""
    note_id = notiz_anlegen(db, None, "herrenlos")

    anmelden("viewer1")
    antwort = client.patch(f"/api/notes/{note_id}", json={"note_author": "viewer1"})
    assert antwort.status_code == 200
    assert antwort.json()["note_author"] == "viewer1"
    assert antwort.json()["mine"] is True


@pytest.mark.api
@pytest.mark.unit
def test_herrenlos_auch_bei_unbekanntem_autor_namen(db):
    """Alt-Notiz mit Anzeigename ohne User-Konto zaehlt als herrenlos."""
    note_id = notiz_anlegen(db, "Alter Anzeigename", "migriert")

    anmelden("viewer1")
    antwort = client.patch(f"/api/notes/{note_id}", json={"note_author": "viewer1"})
    assert antwort.status_code == 200
    assert antwort.json()["note_author"] == "viewer1"


# ─── Response-Felder mine / assignable ─────────────────────────────────────


@pytest.mark.api
@pytest.mark.unit
def test_response_felder_mine_und_assignable(db):
    meine = notiz_anlegen(db, "fremd1", "meine", shared=True)
    fremde = notiz_anlegen(db, "viewer1", "fremd", shared=True)
    herrenlos = notiz_anlegen(db, None, "herrenlos", shared=True)

    anmelden("fremd1")  # Editor: sieht geteilte Notizen, nicht die globale Liste
    nach = {n["id"]: n for n in client.get("/api/notes/shared").json()}

    assert nach[meine]["mine"] is True
    # Eigenes Konto existiert → Notiz ist zugeordnet, nicht herrenlos.
    assert nach[meine]["assignable"] is False

    assert nach[fremde]["mine"] is False
    assert nach[fremde]["assignable"] is False

    assert nach[herrenlos]["mine"] is False
    assert nach[herrenlos]["assignable"] is True


@pytest.mark.api
@pytest.mark.unit
def test_response_felder_fuer_admin(db):
    fremde = notiz_anlegen(db, "fremd1", "fremd")
    eigene = notiz_anlegen(db, "admin1", "admin-notiz")

    anmelden("admin1")
    nach = {n["id"]: n for n in client.get("/api/notes/all").json()}

    # Admin sieht fremde Notizen als uebernehmbar, eigene als eigene.
    assert nach[fremde]["mine"] is False
    assert nach[fremde]["assignable"] is True
    assert nach[eigene]["mine"] is True
    assert nach[eigene]["assignable"] is True


@pytest.mark.api
@pytest.mark.unit
def test_patch_text_weiterhin_nur_durch_eigentuermer(db):
    """Owner-Check fuer text/shared bleibt wie bisher."""
    note_id = notiz_anlegen(db, "fremd1", "fremd")

    anmelden("viewer1")
    assert (
        client.patch(f"/api/notes/{note_id}", json={"text": "gehackt"}).status_code
        == 403
    )

    client.cookies.clear()
    anmelden("fremd1")
    antwort = client.patch(f"/api/notes/{note_id}", json={"text": "neuer text"})
    assert antwort.status_code == 200
    assert antwort.json()["text"] == "neuer text"
