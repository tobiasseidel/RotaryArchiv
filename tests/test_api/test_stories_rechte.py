"""Rechte bei Stories: Veroeffentlichen/Featuren ist Admin-Sache.

Vorher pruefte PATCH /api/stories/{id} nur STORY_UPDATE (Admin/Editor) und
uebernahm is_published/is_featured ungeprueft; auch created_by kam aus dem
Request-Body. Diese Tests nageln fest:

* Editor darf Entwuerfe anlegen und eigene Texte bearbeiten,
* Editor darf weder beim Anlegen noch beim Aendern veroeffentlichen/featuren,
* created_by stammt aus der Session,
* Admin darf alles, Editor darf nicht loeschen.
"""

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from src.rotary_archiv.core.database import get_db
from src.rotary_archiv.core.models import Base, UserRole
from src.rotary_archiv.main import app
from src.rotary_archiv.services.auth_service import create_user

client = TestClient(app)

PASSWORT = "sicheres-passwort-1"


@pytest.fixture()
def db():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine)()

    create_user(session, "admin1", "Admin", PASSWORT, role=UserRole.ADMIN)
    create_user(session, "editor1", "Editor", PASSWORT, role=UserRole.EDITOR)
    create_user(session, "viewer1", "Viewer", PASSWORT, role=UserRole.VIEWER)

    def _override_db():
        yield session

    app.dependency_overrides[get_db] = _override_db
    try:
        yield session
    finally:
        app.dependency_overrides.pop(get_db, None)
        client.cookies.clear()


def anmelden(username: str):
    client.cookies.clear()
    res = client.post("/auth/login", json={"username": username, "password": PASSWORT})
    assert res.status_code == 200, res.text


def story_anlegen(slug: str, **extra):
    payload = {"slug": slug, "title": f"Titel {slug}", "body": "Text"}
    payload.update(extra)
    return client.post("/api/stories", json=payload)


def test_editor_legt_entwurf_an_created_by_aus_session(db):
    anmelden("editor1")
    res = story_anlegen("entwurf-1", created_by="admin1")
    assert res.status_code == 201, res.text
    daten = res.json()
    assert daten["created_by"] == "editor1"
    assert daten["is_published"] is False
    assert daten["is_featured"] is False


def test_editor_darf_nicht_veroeffentlichen_oder_featuren_beim_anlegen(db):
    anmelden("editor1")
    assert story_anlegen("pub-1", is_published=True).status_code == 403
    assert story_anlegen("feat-1", is_featured=True).status_code == 403
    # Nichts angelegt.
    assert client.get("/api/stories").json() == []


def test_admin_darf_veroeffentlichen_und_featuren(db):
    anmelden("admin1")
    res = story_anlegen("admin-pub", is_published=True, is_featured=True)
    assert res.status_code == 201, res.text
    assert res.json()["is_published"] is True
    assert res.json()["is_featured"] is True


def test_editor_darf_publish_und_featured_nicht_aendern(db):
    anmelden("admin1")
    story_id = story_anlegen("admin-story").json()["id"]

    anmelden("editor1")
    assert (
        client.patch(
            f"/api/stories/{story_id}", json={"is_published": True}
        ).status_code
        == 403
    )
    assert (
        client.patch(f"/api/stories/{story_id}", json={"is_featured": True}).status_code
        == 403
    )
    assert (
        client.patch(f"/api/stories/{story_id}", json={"title": "Neu"}).status_code
        == 200
    )


def test_editor_darf_veroeffentlichte_story_entwurf_nicht_zurueckziehen(db):
    anmelden("admin1")
    story_id = story_anlegen("live-story", is_published=True).json()["id"]

    anmelden("editor1")
    # Unveraenderter Wert (vollstaendiges Formular) ist erlaubt ...
    res = client.patch(
        f"/api/stories/{story_id}",
        json={"title": "Neuer Titel", "is_published": True},
    )
    assert res.status_code == 200
    assert res.json()["title"] == "Neuer Titel"
    # ... eine echte Aenderung nicht.
    assert (
        client.patch(
            f"/api/stories/{story_id}", json={"is_published": False}
        ).status_code
        == 403
    )


def test_editor_darf_story_nicht_loeschen(db):
    anmelden("admin1")
    story_id = story_anlegen("del-story").json()["id"]

    anmelden("editor1")
    assert client.delete(f"/api/stories/{story_id}").status_code == 403

    anmelden("admin1")
    assert client.delete(f"/api/stories/{story_id}").status_code == 204
