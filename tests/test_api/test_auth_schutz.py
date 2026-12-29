"""Phase 1 Multi-User: jede Daten-Route muss eine Anmeldung verlangen.

Bisher waren ``review``, ``erschliessung``, ``ocr``, ``quality``,
``settings`` und Teile von ``pages`` ohne eine einzige Auth-Dependency --
also ohne Login les- und schreibbar; ``/api/pages/notes`` listete alle
Notizen fuer jeden. Diese beiden Tests ziehen in entgegengesetzte
Richtung:

* ``test_ohne_anmeldung_...`` geht alle Routen der App durch und meldet
  jede, die ohne Cookie erreichbar ist. So kann kein neu ergaenzter
  Endpunkt offen bleiben -- der Schutz steht in ``main.py`` als
  Router-Dependency, das Schema ist die Quelle der Wahrheit fuer den
  Test.
* ``test_oeffentliche_seite_...`` verhindert das Uebermaessige: beim
  Abschliessen duerfen Login und der Healthcheck mit erwischt werden --
  der Docker-Healthcheck fragt ``/health`` ohne Cookie ab. Frueher war
  auch ``/api/v1`` in dieser Liste; die Besucher-Seite ist abgeschaltet,
  und die API lieferte ohne Anmeldung Dokumenttitel und -texte (live
  geprueft) -- sie steht jetzt wieder auf der geschlossenen Seite.
"""

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from src.rotary_archiv.api.auth import get_current_user
from src.rotary_archiv.core.database import get_db
from src.rotary_archiv.core.models import Base
from src.rotary_archiv.main import app

client = TestClient(app)

# Bewusst oeffentlich. Exakte Pfade, weil "/" als Praefix alles mitschleppen
# wuerde.
OEFFENTLICH_EXAKT = {
    "/",
    "/health",
    "/auth/login",
    # Auch ohne gueltige Session ausloggen duerfen: sonst klebt ein Nutzer
    # mit abgelaufener Session im System. Der Endpunkt loescht nur das
    # Cookie, er schreibt nichts.
    "/auth/logout",
    "/redoc",
    "/openapi.json",
}
OEFFENTLICH_PRAEFIX = ("/static/", "/docs")

METHODEN = ("GET", "POST", "PUT", "PATCH", "DELETE")


@pytest.fixture(autouse=True)
def _db():
    """In-Memory-Datenbank, und ausdruecklich KEIN Auth-Override.

    Genau das wird geprueft: die Route muss die Anmeldung selbst
    verlangen. Ein Rest-Override aus einem vorherigen Test wuerde das
    ergebnislos machen, deshalb wird er hier bewusst entfernt.
    """
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine)()

    def _override_db():
        yield session

    app.dependency_overrides.pop(get_current_user, None)
    app.dependency_overrides[get_db] = _override_db
    try:
        yield session
    finally:
        app.dependency_overrides.pop(get_db, None)


@pytest.mark.api
@pytest.mark.unit
def test_ohne_anmeldung_ist_jede_datenroute_geschlossen():
    offen: list[str] = []

    for route in app.routes:
        pfad = getattr(route, "path", None)
        if not pfad or pfad in OEFFENTLICH_EXAKT:
            continue
        if pfad.startswith(OEFFENTLICH_PRAEFIX):
            continue
        methoden = getattr(route, "methods", None) or set()
        for methode in METHODEN:
            if methode not in methoden:
                continue
            antwort = client.request(
                methode, pfad, json={} if methode != "GET" else None
            )
            if antwort.status_code not in (401, 403):
                offen.append(f"{methode} {pfad} -> {antwort.status_code}")

    assert not offen, (
        "Ohne Anmeldung erreichbare Routen "
        "(main.py braucht die Router-Dependency):\n" + "\n".join(offen)
    )


@pytest.mark.api
@pytest.mark.unit
def test_oeffentliche_seite_bleibt_ohne_anmeldung_erreichbar():
    """Die Besucher-Seite und der Healthcheck duerfen nicht mit abgeschlossen
    werden -- sonst ist die oeffentliche Website tot bzw. der Container
    meldet sich als ungesund."""
    assert client.get("/health").status_code == 200
    assert client.get("/").status_code != 401
    # Login muss erreichbar bleiben; leerer Body wird von der Validierung
    # abgefangen (422), nicht von einer Anmeldungspflicht (401).
    assert client.post("/auth/login", json={}).status_code != 401
    # Die Public API war die Datenquelle der (abgeschalteten) Besucher-
    # Seite und lieferte ohne Anmeldung echte Archivinhalte -- jetzt
    # 401. Zugleich haelt der Test fest, dass der Endpunkt noch da ist
    # (404 waere ein anderer Fehler).
    assert client.get("/api/v1/search?q=test").status_code == 401
