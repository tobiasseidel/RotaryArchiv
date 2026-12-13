"""Härtung der Anmeldung fuer den Internet-Betrieb.

Vor der Exponierung waren vier Luecken offen, die diese Tests festnageln:

* ``AUTH_SECRET_KEY``: der Standardwert liegt im Git -- mit ihm koennte
  sich jeder selbst ein Admin-Token signieren. Im Produktivbetrieb
  (DEBUG=False) wird die Anmeldung jetzt mit 503 abgelehnt, solange kein
  eigener Schluessel gesetzt ist.
* Token-Ablauf: der Zeitstempel wurde signiert, aber nie ausgewertet --
  ein kopierter Token war ewig gueltig. Jetzt: max. SESSION_EXPIRE_HOURS,
  plus serverseitiger Widerruf beim Logout.
* Rate-Limit: ``/auth/login`` hatte keinen Schutz vor Passwort-Raten.
  Jetzt LOGIN_MAX_ATTEMPTS Fehlversuche pro Benutzer UND pro IP, dann 429
  mit Retry-After.
* ``secure``-Cookie und HTTPS-Erzwingung hinter dem Reverse Proxy
  (HTTPS_ONLY): ohne TLS-Header wird auf https weitergeleitet, /health
  bleibt fuer den Container-Healthcheck erreichbar.
"""

import base64
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import os

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from src.rotary_archiv.api import auth as auth_api
from src.rotary_archiv.config import settings
from src.rotary_archiv.core.database import get_db
from src.rotary_archiv.core.models import Base, UserRole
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

    def _override_db():
        yield session

    app.dependency_overrides[get_db] = _override_db
    try:
        yield session
    finally:
        app.dependency_overrides.pop(get_db, None)
        client.cookies.clear()


@pytest.fixture(autouse=True)
def aufgeraeumt():
    """Zustand der Modul-Liste zwischen den Tests zuruecksetzen.

    Rate-Limit und Widerrufsliste sind prozessweit -- ein Test darf die
    Anmeldung des naechsten nicht noch gesperrt finden.
    """
    yield
    auth_api._login_failures.clear()
    auth_api._revoked_tokens.clear()
    client.cookies.clear()


def _anmelden(username: str = "admin1", passwort: str = PASSWORT):
    return client.post("/auth/login", json={"username": username, "password": passwort})


def _token_mit_alter(alter: timedelta) -> str:
    """Token wie erzeugt, aber mit beliebigem Ausstellungszeitpunkt."""
    payload = f"1:{(datetime.now(timezone.utc) - alter).isoformat()}"
    secret = os.environ["AUTH_SECRET_KEY"]
    signature = hmac.new(secret.encode(), payload.encode(), hashlib.sha256).hexdigest()
    return base64.urlsafe_b64encode(f"{payload}:{signature}".encode()).decode()


# ─── Secret-Pflicht ──────────────────────────────────────────────────────────


def test_login_503_ohne_gueltigen_schluessel(db, monkeypatch):
    """Produktivbetrieb ohne eigenen AUTH_SECRET_KEY: keine Anmeldung.

    Der Standardwert waere ein Offenlegungsrisko: mit ihm koennte sich
    jeder ein Token fuer user_id=1 (Admin) signieren.
    """
    monkeypatch.delenv("AUTH_SECRET_KEY", raising=False)
    monkeypatch.setattr(settings, "debug", False)

    res = _anmelden()

    assert res.status_code == 503
    assert "AUTH_SECRET_KEY" in res.json()["detail"]
    # Und es wird kein Cookie gesetzt.
    assert "rotary_session" not in res.headers.get("set-cookie", "")


def test_login_funktioniert_mit_schluessel_auch_bei_debug_aus(db, monkeypatch):
    """Mit gesetztem Schluessel laeuft die Anmeldung trotz DEBUG=False."""
    monkeypatch.setattr(settings, "debug", False)

    res = _anmelden()

    assert res.status_code == 200
    assert client.get("/auth/me").status_code == 200


# ─── Token-Ablauf und Widerruf ──────────────────────────────────────────────


def test_altes_token_wird_abgelehnt():
    """Ein kopiertes Token laeuft nach SESSION_EXPIRE_HOURS ab."""
    frisch = _token_mit_alter(timedelta(minutes=1))
    abgelaufen = _token_mit_alter(timedelta(hours=auth_api.SESSION_EXPIRE_HOURS + 1))
    aus_zukunft = _token_mit_alter(timedelta(minutes=-10))

    assert auth_api._verify_session_token(frisch) == 1
    assert auth_api._verify_session_token(abgelaufen) is None
    assert auth_api._verify_session_token(aus_zukunft) is None


def test_logout_widerruft_token_serverseitig(db):
    """Nach dem Abmelden ist auch ein kopiertes Token ungueltig."""
    res = _anmelden()
    assert res.status_code == 200
    token = res.json()["access_token"]
    assert client.get("/auth/me").status_code == 200

    client.post("/auth/logout")
    client.cookies.clear()

    # Token von Hand als Cookie anhaengen -- so sieht ein Dieb aus.
    res2 = client.get("/auth/me", headers={"Cookie": f"rotary_session={token}"})
    assert res2.status_code == 401


# ─── Rate-Limit ─────────────────────────────────────────────────────────────


def test_login_sperrt_nach_fuenf_fehlversuchen(db):
    """Fuenf falsche Versuche, dann 429 -- auch fuer das richtige Passwort."""
    for _ in range(auth_api.LOGIN_MAX_ATTEMPTS):
        res = _anmelden(passwort="falsch")
        assert res.status_code == 401

    res = _anmelden()  # jetzt korrekt -- bleibt gesperrt

    assert res.status_code == 429
    assert "Retry-After" in res.headers
    assert "erneut versuchen" in res.json()["detail"].lower()


def test_rate_limit_laeuft_nach_fenster_ab(db, monkeypatch):
    """Ist das Zeitfenster abgelaufen, ist die Anmeldung wieder frei."""
    for _ in range(auth_api.LOGIN_MAX_ATTEMPTS):
        assert _anmelden(passwort="falsch").status_code == 401
    assert _anmelden().status_code == 429

    # Fenster kuenstlich ablaufen lassen.
    monkeypatch.setattr(auth_api, "LOGIN_WINDOW_SECONDS", 0)

    assert _anmelden().status_code == 200


def test_erfolgreiche_anmeldung_raeumt_fehlversuche_ab(db):
    """Ein Fehlversuch sperert nicht dauerhaft, wenn danach richtig angemeldet wird."""
    assert _anmelden(passwort="falsch").status_code == 401
    assert _anmelden().status_code == 200
    # Zweite Runde Fehlversuche zaehlt wieder ab null.
    assert _anmelden(passwort="falsch").status_code == 401
    assert _anmelden(passwort="falsch").status_code == 401


# ─── HTTPS / secure-Cookie ──────────────────────────────────────────────────


def test_cookie_ist_secure_mit_https_only(db, monkeypatch):
    res = _anmelden()
    assert "secure" not in res.headers.get("set-cookie", "").lower()

    monkeypatch.setattr(settings, "https_only", True)
    res = _anmelden()
    assert "secure" in res.headers.get("set-cookie", "").lower()


def test_https_only_leitet_klartext_weiter(monkeypatch):
    """Ohne TLS-Header gibt es nur die Weiterleitung auf https."""
    monkeypatch.setattr(settings, "https_only", True)

    res = client.get("/", follow_redirects=False)
    assert res.status_code == 308
    assert res.headers["location"].startswith("https://")

    # Query-String bleibt erhalten.
    res = client.get("/suche?q=test", follow_redirects=False)
    assert res.status_code == 308
    assert "q=test" in res.headers["location"]

    # Der Proxy meldet TLS -- dann wird durchgereicht.
    res = client.get(
        "/", headers={"X-Forwarded-Proto": "https"}, follow_redirects=False
    )
    assert res.status_code == 200


def test_health_bleibt_ohne_tls_erreichbar(monkeypatch):
    """Der Container-Healthcheck laeuft per HTTP auf localhost."""
    monkeypatch.setattr(settings, "https_only", True)

    assert client.get("/health").status_code == 200
