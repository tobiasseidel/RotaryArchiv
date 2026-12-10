"""Phase 1 Multi-User: die Anmeldungskette selbst wird geprueft.

Bisher gab es ueberhaupt keine Tests fuer ``/auth/*`` -- dabei war der
Passwort-Reset defekt (Backend las ``password`` als Query-Parameter,
das Frontend schickte einen JSON-Body => jedes Mal 422) und ``is_active``
fehlte im UI, obwohl das Backend es kannte. Diese Tests laufen ueber die
echte HTTP-Kette inklusive Session-Cookie (TestClient merkt sich Cookies),
weil genau die Kette bisher ungeprueft war:

* Login setzt das Cookie, ``/auth/me`` liefert den Benutzer,
* falsches Passwort => 401, deaktivierter Benutzer => 403,
* viewer darf keine Benutzerverwaltung (403), admin darf,
* der Reset akzeptiert jetzt einen JSON-Body und das neue Passwort
  funktioniert danach beim Login,
* ``is_active=false`` sperrt den Zugang sofort (Login UND bestehende
  Session, ``get_current_user`` prueft das Feld).
"""

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from src.rotary_archiv.core.database import get_db
from src.rotary_archiv.core.models import Base, User, UserRole
from src.rotary_archiv.main import app
from src.rotary_archiv.services.auth_service import create_user

client = TestClient(app)

PASSWORT = "sicheres-passwort-1"


@pytest.fixture()
def db():
    """In-Memory-Datenbank mit Benutzern fuer jede Testfunktion."""
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine)()

    create_user(session, "admin1", "Admin", PASSWORT, role=UserRole.ADMIN)
    create_user(session, "viewer1", "Betrachter", PASSWORT, role=UserRole.VIEWER)

    def _override_db():
        yield session

    app.dependency_overrides[get_db] = _override_db
    try:
        yield session
    finally:
        app.dependency_overrides.pop(get_db, None)
        # Cookies aus dem Test davor entfernt, sonst wirkt ein Token des
        # vorherigen Tests in der naechsten Funktion weiter.
        client.cookies.clear()


def anmelden(username: str, password: str = PASSWORT):
    """Einloggen und das Ergebnis zurueckgeben (Cookie bleibt im Client)."""
    return client.post("/auth/login", json={"username": username, "password": password})


# ─── Anmeldung ─────────────────────────────────────────────────────────────


@pytest.mark.api
@pytest.mark.unit
def test_login_setzt_cookie_und_me_liefert_benutzer(db):
    antwort = anmelden("admin1")
    assert antwort.status_code == 200
    daten = antwort.json()
    assert daten["user"]["username"] == "admin1"
    assert daten["user"]["role"] == "admin"
    assert "rotary_session" in client.cookies

    me = client.get("/auth/me")
    assert me.status_code == 200
    assert me.json()["username"] == "admin1"


@pytest.mark.api
@pytest.mark.unit
def test_falsches_passwort_ist_401(db):
    assert anmelden("admin1", "falsch").status_code == 401
    # Kein Cookie gesetzt => auch /auth/me bleibt geschlossen.
    assert client.get("/auth/me").status_code == 401


@pytest.mark.api
@pytest.mark.unit
def test_unbekannter_benutzer_ist_401(db):
    assert anmelden("gibt-es-nicht").status_code == 401


@pytest.mark.api
@pytest.mark.unit
def test_deaktivierter_benutzer_kann_nicht_anmelden(db):
    user = db.query(User).filter(User.username == "viewer1").first()
    user.is_active = False
    db.commit()

    assert anmelden("viewer1").status_code == 403


@pytest.mark.api
@pytest.mark.unit
def test_deaktivierung_sperrt_auch_bestehende_session(db):
    """Ein laufender Login muss beim Deaktivieren sofort unwirksam werden.

    Sonst haette ein entfernter Mitarbeiter bis zum Ablauf der Session
    (7 Tage) vollen Zugriff -- genau das, wofuer ``is_active`` da ist.
    """
    assert anmelden("viewer1").status_code == 200
    assert client.get("/auth/me").status_code == 200

    user = db.query(User).filter(User.username == "viewer1").first()
    user.is_active = False
    db.commit()

    assert client.get("/auth/me").status_code == 401


# ─── Rollen ────────────────────────────────────────────────────────────────


@pytest.mark.api
@pytest.mark.unit
def test_viewer_darf_benutzerliste_nicht_lesen(db):
    anmelden("viewer1")
    assert client.get("/auth/users").status_code == 403


@pytest.mark.api
@pytest.mark.unit
def test_viewer_darf_keinen_benutzer_anlegen(db):
    anmelden("viewer1")
    antwort = client.post(
        "/auth/users",
        json={
            "username": "neu1",
            "display_name": "Neu",
            "password": PASSWORT,
            "role": "viewer",
        },
    )
    assert antwort.status_code == 403


@pytest.mark.api
@pytest.mark.unit
def test_anonymous_erhaelt_401_nicht_500(db):
    """Ohne Cookie muss die Antwort 401 sein (nicht ein Absturz)."""
    assert client.get("/auth/users").status_code == 401
    assert client.get("/auth/me").status_code == 401


@pytest.mark.api
@pytest.mark.unit
def test_admin_kann_benutzer_lesen_und_anlegen(db):
    anmelden("admin1")
    liste = client.get("/auth/users")
    assert liste.status_code == 200
    assert {u["username"] for u in liste.json()} >= {"admin1", "viewer1"}

    antwort = client.post(
        "/auth/users",
        json={
            "username": "neu1",
            "display_name": "Neu",
            "password": PASSWORT,
            "role": "editor",
        },
    )
    assert antwort.status_code == 201
    assert antwort.json()["role"] == "editor"


# ─── Passwort-Reset (Regression: Query statt Body) ─────────────────────────


@pytest.mark.api
@pytest.mark.unit
def test_passwort_reset_nimmt_json_body(db):
    """Der Endpunkt verlangte ``password`` als Query-Parameter (FastAPI
    liest unannotierte Parameter als Query), das Frontend schickte einen
    JSON-Body => 422. Jetzt Body-Schema; hier der Beweis ueber die
    komplette Kette: Reset, dann mit dem neuen Passwort einloggen."""
    anmelden("admin1")
    viewer_id = next(
        u["id"] for u in client.get("/auth/users").json() if u["username"] == "viewer1"
    )

    antwort = client.post(
        f"/auth/users/{viewer_id}/reset-password",
        json={"password": "neues-passwort-9"},
    )
    assert antwort.status_code == 200

    client.cookies.clear()
    assert anmelden("viewer1", "neues-passwort-9").status_code == 200
    # Das alte Passwort ist dann selbstverstaendlich tot.
    client.cookies.clear()
    assert anmelden("viewer1", PASSWORT).status_code == 401


@pytest.mark.api
@pytest.mark.unit
def test_passwort_reset_prueft_mindestlaenge(db):
    anmelden("admin1")
    viewer_id = next(
        u["id"] for u in client.get("/auth/users").json() if u["username"] == "viewer1"
    )
    antwort = client.post(
        f"/auth/users/{viewer_id}/reset-password", json={"password": "kurz"}
    )
    assert antwort.status_code == 422


@pytest.mark.api
@pytest.mark.unit
def test_passwort_reset_ist_admin_sache(db):
    anmelden("viewer1")
    antwort = client.post(
        "/auth/users/1/reset-password", json={"password": "neues-passwort-9"}
    )
    assert antwort.status_code == 403
