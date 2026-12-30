"""
FastAPI Hauptanwendung
"""

import logging
from pathlib import Path
import time

from fastapi import Depends, FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, RedirectResponse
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
from src.rotary_archiv.core.database import get_db

logger = logging.getLogger(__name__)

logging.getLogger("sqlalchemy.engine").setLevel(logging.WARNING)
logging.getLogger("sqlalchemy.pool").setLevel(logging.WARNING)
logging.getLogger("sqlalchemy.dialects").setLevel(logging.WARNING)

# API-Dokumentation: in der Entwicklung an, im Produktivbetrieb aus
# (DEBUG=False), solange nicht API_DOCS explizit gesetzt ist. /docs legt
# die komplette Endpunkt-Liste offen -- fuer eine oeffentliche Instanz
# nicht gewuenscht.
_docs_on = settings.api_docs if settings.api_docs is not None else settings.debug

app = FastAPI(
    title="RotaryArchiv API",
    description="Digitales Archiv-System für Rotary Club Dokumente",
    version="0.1.0",
    docs_url="/docs" if _docs_on else None,
    redoc_url="/redoc" if _docs_on else None,
    openapi_url="/openapi.json" if _docs_on else None,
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
async def haertungs_check():
    """Start-Checks fuer den oeffentlichen Betrieb -- sichtbar im Log.

    Die Instanz hat keine Konsole: was beim Exponieren Pflicht ist, muss
    beim Start laut melden, ob es erfuellt ist.
    """
    from src.rotary_archiv.api.auth import _secret_is_strong

    if not _secret_is_strong():
        logger.error(
            "AUTH_SECRET_KEY fehlt, ist zu kurz oder ist der Standardwert! "
            "Der Betrieb wird abgebrochen: ohne eigenen Schluessel (mind. 16 "
            "Zeichen, z. B. 'openssl rand -hex 32') koennte sich jeder selbst "
            "ein Admin-Token signieren. Der Debug-Modus ist dafuer KEINE "
            "Ausnahme mehr."
        )
        raise RuntimeError(
            "AUTH_SECRET_KEY fehlt oder ist schwach (mind. 16 Zeichen, nicht "
            "der Standardwert). Bitte in der Umgebung setzen und neu starten."
        )
    if settings.https_only:
        logger.info(
            "HTTPS_ONLY aktiv: Session-Cookie mit 'secure', Klartext-Anfragen "
            "werden auf https weitergeleitet (der Proxy muss "
            "X-Forwarded-Proto: https setzen)."
        )
    if settings.debug:
        logger.warning(
            "DEBUG=True: ausfuehrliche Logs und /docs sind aktiv. Fuer den "
            "oeffentlichen Betrieb DEBUG=False setzen."
        )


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
def _cors_origins() -> list[str]:
    """Whitelist: Entwicklungs-Origins nur bei DEBUG, sonst PUBLIC_ORIGIN.

    Produktiv laeuft das Frontend same-origin ueber den nginx-Proxy --
    dort braucht es CORS ueberhaupt nicht. Die lokalen Entwicklungs-
    Origins flogen vorher auch in Produktion mit ``credentials`` mit;
    ein fremdes Browser-Skript auf dem Rechner eines angemeldeten
    Nutzers haette die API damit mit dessen Cookie ansprechen koennen.
    """
    origins: list[str] = []
    if settings.debug:
        origins.extend(
            [
                "http://localhost:5173",
                "http://127.0.0.1:5173",
                "http://localhost:8080",
                "http://localhost:8085",
            ]
        )
    if settings.public_origin:
        origins.append(settings.public_origin.rstrip("/"))
    return origins


app.add_middleware(
    CORSMiddleware,
    allow_origins=_cors_origins(),
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


# HTTPS erzwingen (HTTPS_ONLY): hinter einem Reverse Proxy mit TLS laeuft
# die Verbindung zum Container weiterhin im Klartext -- ohne diesen Check
# wuerden Login und Session-Cookie auch unter https im Klartext mitlaufen.
class HttpsEnforcementMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        if not settings.https_only:
            return await call_next(request)
        if request.url.path == "/health":
            # Der Container-Healthcheck laeuft per HTTP auf localhost --
            # ihn zu blockieren wuerde die Instanz als "down" melden.
            return await call_next(request)
        forwarded_proto = ""
        if auth._is_trusted_proxy(request.client.host if request.client else ""):
            forwarded_proto = (
                request.headers.get("x-forwarded-proto", "")
                .split(",")[0]
                .strip()
                .lower()
            )
        if request.url.scheme == "https" or forwarded_proto == "https":
            return await call_next(request)
        # Redirect nur auf die konfigurierte oeffentliche Basis, sonst kann
        # ein manipulierter Host-Header das Ziel bestimmen.
        if settings.public_origin:
            target = f"{settings.public_origin.rstrip('/')}{request.url.path}"
        else:
            host = request.headers.get("host") or request.url.netloc
            target = f"https://{host}{request.url.path}"
        if request.url.query:
            target += f"?{request.url.query}"
        return RedirectResponse(target, status_code=308)


app.add_middleware(HttpsEnforcementMiddleware)

# Static Files fuer das Frontend
static_dir = Path(__file__).parent.parent.parent / "static"
if static_dir.exists():
    app.mount("/static", StaticFiles(directory=str(static_dir)), name="static")


class AnmeldungStaticFiles(StaticFiles):
    """Static-Files-Mount, der ohne gueltiges Session-Cookie 401 liefert.

    Fuer ``/scans``: die Seiten-PNGs sind Archivinhalt, ihre Adressen
    sind aufgebaut wie ``/scans/3/1.png`` -- also sequenziell und ohne
    Anmeldung ratbar. Ohne diese Pruefung lag der komplette Bildbestand
    offen im Netz (live geprueft unter rotarydresdenarchiv.seidel.click).
    Die Pruefung steckt hier im Backend, damit sie auch fuer den
    LAN-Zugriff auf Port 8085 gilt; ``nginx-frontend.conf`` reicht
    ``/scans/`` an dieselbe Stelle weiter.
    """

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and not _session_gueltig(Request(scope)):
            await JSONResponse(
                {"detail": "Nicht angemeldet"},
                status_code=401,
            )(scope, receive, send)
            return
        await super().__call__(scope, receive, send)


def _session_gueltig(request: Request) -> bool:
    """Session-Check fuer die statischen Mounts.

    Laeuft ueber dieselbe ``get_db``-Dependency wie die Routen, damit
    Test-Overrides (In-Memory-Datenbank) auch hier greifen.
    """
    db_factory = app.dependency_overrides.get(get_db, get_db)
    db_generator = db_factory()
    db = next(db_generator)
    try:
        return auth.session_ist_gueltig(request, db)
    finally:
        db_generator.close()


# Scan-Bilder (extrahierte Seiten-PNGs) -- nur mit Anmeldung, siehe
# AnmeldungStaticFiles oben.
scans_dir = Path(Settings().scans_path)
if scans_dir.exists():
    app.mount("/scans", AnmeldungStaticFiles(directory=str(scans_dir)), name="scans")


# Routen
#
# Schutzmodell (Multi-User):
# * ``/auth/*`` braucht keinen Router-Schutz: /login muss offen sein, die
#   uebrigen Endpunkte tragen ihre eigene Dependency (require_admin usw.).
# * ``/api/v1/*`` verlangt seit dem Live-Check eine Anmeldung wie alle
#   anderen Daten-Router auch: die Besucher-Seite (Home, Person,
#   Dokument, Geschichte, Suche) ist abgeschaltet, und ohne Schutz
#   lieferte die API Dokumenttitel und -texte ohne Login (live
#   geprueft). Kommt die Besucher-Seite zurueck, braucht dieser Router
#   eine eigene, bewusst oeffentliche Fassung -- nicht den Wegfall der
#   Anmeldung fuer alle.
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

# Public API v1: seit der Abschaltung der Besucher-Seite nur noch mit
# Anmeldung -- ohne Schutz gaebe sie Dokumenttitel und -texte ohne Login
# preis (live geprueft: /api/v1/search lieferte echte Archivinhalte).
app.include_router(v1.router, tags=["public-api"], dependencies=[_anmeldung])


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
