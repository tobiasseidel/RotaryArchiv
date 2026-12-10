"""
FastAPI Hauptanwendung
"""

import logging
from pathlib import Path
import time

from fastapi import Depends, FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.base import BaseHTTPMiddleware

from src.rotary_archiv.api import (
    auth,
    documents,
    erschliessung,
    erschliessung_overview,
    notes,
    ocr,
    pages,
    quality,
    review,
    stories,
    v1,
)
from src.rotary_archiv.api import settings as settings_api
from src.rotary_archiv.config import Settings, settings

logger = logging.getLogger(__name__)

logging.getLogger("sqlalchemy.engine").setLevel(logging.WARNING)
logging.getLogger("sqlalchemy.pool").setLevel(logging.WARNING)
logging.getLogger("sqlalchemy.dialects").setLevel(logging.WARNING)

app = FastAPI(
    title="RotaryArchiv API",
    description="Digitales Archiv-System für Rotary Club Dokumente",
    version="0.1.0",
)

# Ergebnis des Migrationslaufs beim Start.
#
# Die App bleibt auch bei einem Fehlschlag bedienbar (sonst waere ein
# defekter Alembic-Lauf ein Totalausfall), deshalb steht der Zustand hier,
# statt die Anwendung abzubrechen. Er wird in /health gemeldet: so sieht
# man auf der NAS in Portainer, wenn die Kette steckt.
#
# Genau das war bisher nicht der Fall: `main.py` loggte einen
# Migrationsfehler nur als Warnung, waeshalb die Migration n0t3s00001
# monatelang auf a1b2c3d4e5f6 haengen blieb und alle spaeteren
# Migrationen wirkungslos blieben -- ohne dass jemand es gesehen haette.
MIGRATION_STATUS: dict = {
    "ok": True,
    "error": None,
    "applied": None,
    "head": None,
    "duration_s": None,
}


def _migration_versions(cfg) -> tuple[str | None, str | None]:
    """Angewandte und erwartete Revisions-ID -- reine Diagnose.

    Fängt alles ab: Der Zustand darf nie den eigentlichen Fehler einer
    fehlgeschlagenen Migration verdecken, und ``cfg`` fehlt, wenn schon der
    Aufbau der Konfiguration scheiterte.

    Der angewandte Stand wird immer gelesen, auch ohne ``cfg`` -- nur die
    erwartete Head-Revision braucht das Migrationsverzeichnis.
    """
    from sqlalchemy import create_engine, text

    head = None
    try:
        if cfg is not None:
            from alembic.script import ScriptDirectory

            head = ScriptDirectory.from_config(cfg).get_current_head()
        engine = create_engine(Settings().database_url)
        try:
            with engine.connect() as conn:
                applied = conn.execute(
                    text("SELECT version_num FROM alembic_version")
                ).scalar()
        finally:
            engine.dispose()
        return applied, head
    except Exception:
        # Tabelle oder Datenbank nicht erreichbar: dann ist "unbekannt"
        # die ehrliche Antwort, kein Grund, den Startvorgang zu verlassen.
        return None, head


@app.on_event("startup")
async def run_pending_migrations():
    """Prüft und führt ausstehende Alembic-Migrationen beim Start aus."""
    start = time.perf_counter()
    cfg = None
    try:
        from alembic.command import upgrade
        from alembic.config import Config

        project_root = Path(__file__).parent.parent.parent
        alembic_cfg = project_root / "alembic.ini"
        if alembic_cfg.exists():
            cfg = Config(str(alembic_cfg))
            cfg.set_main_option("script_location", str(project_root / "alembic"))
            upgrade(cfg, "head")
        MIGRATION_STATUS["applied"], MIGRATION_STATUS["head"] = _migration_versions(cfg)
        if cfg is None:
            logger.warning(
                "alembic.ini nicht gefunden -- Migrationen wurden nicht geprüft, "
                "Datenbankstand: %s",
                MIGRATION_STATUS["applied"],
            )
        else:
            logger.info(
                "Alembic-Migrationen erfolgreich ausgeführt (Stand %s)",
                MIGRATION_STATUS["applied"],
            )
    except Exception as e:
        MIGRATION_STATUS["ok"] = False
        MIGRATION_STATUS["error"] = f"{type(e).__name__}: {e}"
        MIGRATION_STATUS["applied"], MIGRATION_STATUS["head"] = _migration_versions(cfg)
        # absichtlich ERROR mit Traceback statt einer stillen Warnung:
        # eine nicht angewendete Migration laesst die App sonst gegen ein
        # halbes Schema weiterarbeiten, ohne dass es jemand bemerkt.
        logger.error(
            "Alembic-Migration FEHLGESCHLAGEN -- Datenbank und Code passen "
            "nicht zusammen, /health meldet 503. Details:",
            exc_info=True,
        )
    MIGRATION_STATUS["duration_s"] = round(time.perf_counter() - start, 2)

    # Admin-Benutzer erstellen falls nicht vorhanden
    try:
        from src.rotary_archiv.core.database import SessionLocal
        from src.rotary_archiv.services.auth_service import ensure_admin_exists

        db = SessionLocal()
        try:
            admin = ensure_admin_exists(db)
            logger.info(f"Admin-Benutzer bereit: {admin.username}")
        finally:
            db.close()
    except Exception as e:
        logger.warning(f"Admin-Erstellung übersprungen: {e}")


@app.on_event("startup")
async def start_datenlauf():
    """Backfill und Wort-Geometrie nachziehen, wenn noch offen ist.

    Die Produktiv-Instanz wird mit Portainer aus git gezogen und hat keine
    Konsole -- dieselbe Regel wie bei den Alembic-Migrationen: beim Start
    pruefen, was offen ist, nachziehen, danach im Intervall nachlegen
    (AUTO_BACKFILL_INTERVAL_MIN). Die Laeufe laufen im Hintergrund
    hinter der API: der Geometrie-Lauf braucht auf der NAS Stunden und
    darf /health und den ersten Request nicht aufhalten.
    """
    if not settings.auto_backfill:
        logger.info("AUTO_BACKFILL=false -- Daten-Laeufe ausgeschaltet")
        return
    if not MIGRATION_STATUS["ok"]:
        # Ohne passendes Schema sind die Laeufe zum Scheitern verurteilt
        # (z.B. fehlen die Spalten, die sie schreiben wollen).
        logger.warning(
            "Daten-Laeufe uebersprungen, weil die Alembic-Migration "
            "fehlgeschlagen ist (Schema und Code passen nicht zusammen)"
        )
        return
    from src.rotary_archiv.core.datenlauf import starten

    starten()


# Request Logging Middleware
class RequestLoggingMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        logger.info(f"Request: {request.method} {request.url.path}")
        response = await call_next(request)
        logger.info(
            f"Response: {request.method} {request.url.path} -> {response.status_code}"
        )
        return response


app.add_middleware(RequestLoggingMiddleware)

# CORS Middleware
app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:5173",
        "http://localhost:8080",
        "http://localhost:8085",
        "*",
    ],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Static Files für Frontend
static_dir = Path(__file__).parent.parent.parent / "static"
if static_dir.exists():
    app.mount("/static", StaticFiles(directory=str(static_dir)), name="static")

# Scan-Bilder (extrahierte Seiten-PNGs)
scans_dir = Path(Settings().scans_path)
if scans_dir.exists():
    app.mount("/scans", StaticFiles(directory=str(scans_dir)), name="scans")


# Routen
#
# Schutzmodell (Multi-User):
# * ``/auth/*`` braucht keinen Router-Schutz: /login muss offen sein, die
#   uebrigen Endpunkte tragen ihre eigene Dependency (require_admin usw.).
# * ``/api/v1/*`` bleibt oeffentlich -- die Besucher-Seite (Home, Person,
#   Dokument, Geschichte, Suche) laeuft ohne Anmeldung darueber.
# * ALLE uebrigen Router verlangen eine Anmeldung. Das ist die
#   Auffangebene: bisher waren review, erschliessung, ocr, quality,
#   settings und Teile von pages ohne jede Auth-Dependency -- also ohne
#   Login les- und schreibbar. Die feingranularen Rollen-Regeln (wer darf
#   schreiben?) stehen weiterhin pro Endpunkt als require_permission(...)
#   und werden hier NICHT ersetzt, nur ergaenzt.
#   Der Abdeckungstest tests/test_api/test_auth_schutz.py prueft jede
#   Route ohne Session -- so kann kein neuer Endpunkt offen bleiben.
_anmeldung = Depends(auth.get_current_user)

app.include_router(auth.router, tags=["auth"])
app.include_router(documents.router, tags=["documents"], dependencies=[_anmeldung])
app.include_router(pages.router, tags=["pages"], dependencies=[_anmeldung])
app.include_router(ocr.router, tags=["ocr"], dependencies=[_anmeldung])
app.include_router(review.router, tags=["review"], dependencies=[_anmeldung])
app.include_router(quality.router, tags=["quality"], dependencies=[_anmeldung])
app.include_router(
    erschliessung.router,
    prefix="/api/pages",
    tags=["erschliessung"],
    dependencies=[_anmeldung],
)
app.include_router(
    erschliessung_overview.router,
    tags=["erschliessung-overview"],
    dependencies=[_anmeldung],
)
app.include_router(stories.router, tags=["stories"], dependencies=[_anmeldung])
app.include_router(notes.router, tags=["notes"], dependencies=[_anmeldung])
app.include_router(settings_api.router, tags=["settings"], dependencies=[_anmeldung])

# Public API v1 (unabhängig vom Admin-Backend)
app.include_router(v1.router, tags=["public-api"])


@app.get("/")
async def root():
    from fastapi.responses import FileResponse

    static_dir = Path(__file__).parent.parent.parent / "static"
    index_path = static_dir / "index.html"
    if index_path.exists():
        return FileResponse(str(index_path))
    return {"message": "RotaryArchiv API"}


@app.get("/health")
async def health():
    """Liveness/Readiness: meldet auch den Zustand des Migrationslaufs.

    ``status: degraded`` mit HTTP 503, wenn die Datenbank-Migration beim
    Start fehlgeschlagen ist -- der Container laeuft dann zwar weiter, ist
    aber als ungesund markiert und im Log steht der Traceback.
    """
    ok = MIGRATION_STATUS["ok"]
    payload = {
        "status": "ok" if ok else "degraded",
        "migrations": dict(MIGRATION_STATUS),
    }
    if ok:
        return payload
    return JSONResponse(payload, status_code=503)
