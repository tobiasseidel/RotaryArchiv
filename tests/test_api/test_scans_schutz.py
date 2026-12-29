"""Scan-Bilder (``/scans``) brauchen eine Anmeldung.

Frueher ein einfacher ``StaticFiles``-Mount: die Seiten-PNGs lagen ohne
jede Session im Netz, und die Adressen sind sequenziell
(``/scans/3/1.png``) -- der gesamte Bildbestand war damit ohne Login
abrufbar (live geprueft unter rotarydresdenarchiv.seidel.click, solange
eine Datei vorlag). ``AnmeldungStaticFiles`` in ``main.py`` prueft jetzt
dasselbe Session-Cookie wie die API, und ``nginx-frontend.conf`` reicht
``/scans/`` an dieselbe Stelle weiter, statt die Dateien selbst aus dem
Volume auszuliefern.

Diese Tests laufen ueber die echte HTTP-Kette (Session-Cookie wie in
``test_auth_endpunkte.py``), weil genau diese Kette bisher niemand
geprueft hat.
"""

from pathlib import Path

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from src.rotary_archiv.config import Settings
from src.rotary_archiv.core.database import get_db
from src.rotary_archiv.core.models import Base, UserRole
from src.rotary_archiv.main import app
from src.rotary_archiv.services.auth_service import create_user

client = TestClient(app)

PASSWORT = "sicheres-passwort-1"
# Gleiche Struktur wie im Betrieb: Dokument 3, Seite 1.
SEITE = "3/1.png"
PFAD = f"/scans/{SEITE}"


@pytest.fixture()
def db():
    """In-Memory-Datenbank mit einem Admin fuer jede Testfunktion."""
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine)()

    create_user(session, "admin1", "Admin", PASSWORT, role=UserRole.ADMIN)

    def _override_db():
        yield session

    app.dependency_overrides[get_db] = _override_db
    try:
        yield session
    finally:
        app.dependency_overrides.pop(get_db, None)
        client.cookies.clear()


@pytest.fixture()
def seite():
    """Eine existierende Seite im Scan-Verzeichnis (Temp-Ordner aus conftest)."""
    ziel = Path(Settings().scans_path) / SEITE
    ziel.parent.mkdir(parents=True, exist_ok=True)
    ziel.write_bytes(b"\x89PNG\r\n\x1a\nrotary-test-seite")
    return PFAD


def _anmelden():
    return client.post("/auth/login", json={"username": "admin1", "password": PASSWORT})


def test_scans_mount_ist_vorhanden():
    """Ohne existierendes Verzeichnis gibt es keinen Mount -- dann waeren
    die Schutz-Tests hier wertlos (404 statt 401)."""
    pfade = [getattr(route, "path", None) for route in app.routes]
    assert "/scans" in pfade, (
        "Kein /scans-Mount: SCANS_PATH zeigt nicht auf ein existierendes "
        "Verzeichnis (siehe tests/conftest.py) -- ohne Mount waeren die "
        "folgenden Tests nur eine404-Bestaetigung."
    )


@pytest.mark.api
@pytest.mark.unit
def test_ohne_anmeldung_gibt_es_401(db, seite):
    """Das Loch, das live offen war: ohne Cookie kommt kein Bild."""
    antwort = client.get(seite)
    assert antwort.status_code == 401
    # Auch HEAD: sonst liesse sich per HEAD nur pruefen, ob eine Seite
    # existiert -- das wuerde schon die Dateiliste preisgeben.
    assert client.head(seite).status_code == 401


@pytest.mark.api
@pytest.mark.unit
def test_mit_anmeldung_liefert_das_bild(db, seite):
    assert _anmelden().status_code == 200

    antwort = client.get(seite)

    assert antwort.status_code == 200
    assert antwort.headers["content-type"].startswith("image/png")


@pytest.mark.api
@pytest.mark.unit
def test_widerrufene_session_sieht_kein_bild(db, seite):
    """Ein danach abgemeldetes Token oeffnet keine Bilder.

    Dasselbe Widerrufsrecht wie fuer die API: wer ausloggt, verliert
    auch den Zugriff auf die Scan-Bilder.
    """
    res = _anmelden()
    assert res.status_code == 200
    token = res.json()["access_token"]

    client.post("/auth/logout")
    client.cookies.clear()

    antwort = client.get(PFAD, headers={"Cookie": f"rotary_session={token}"})
    assert antwort.status_code == 401
