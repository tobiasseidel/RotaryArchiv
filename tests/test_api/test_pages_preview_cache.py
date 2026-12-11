"""Vorschau-Bilder werden gecacht statt bei jedem Aufruf neu gerendert.

`GET /api/pages/{id}/preview` legte frueher jedes Mal eine neue
``NamedTemporaryFile(delete=False)`` an (Temp-Datei-Leak) und hatte keine
Cache-Header. Jetzt gibt es eine deterministische Cache-Datei unter
``data/preview_cache/`` mit dem Render-Parameter im Namen, ausgeliefert mit
``Cache-Control: private, max-age=86400``.
"""

from pathlib import Path

from fastapi.testclient import TestClient
from PIL import Image
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from src.rotary_archiv.api.auth import get_current_user
from src.rotary_archiv.api.pages import require_page_view
from src.rotary_archiv.config import settings
from src.rotary_archiv.core.database import get_db
from src.rotary_archiv.core.models import (
    Base,
    Document,
    DocumentPage,
    DocumentStatus,
)
from src.rotary_archiv.main import app

client = TestClient(app)


def _cache_dir() -> Path:
    """Derselbe Ordner wie in ``pages._preview_cache_dir()``."""
    return Path(settings.image_cache_path).resolve().parent / "preview_cache"


@pytest.fixture()
def db(tmp_path):
    """In-Memory-Datenbank mit einer echten PNG-Seite."""
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine)()

    bild_pfad = tmp_path / "seite.png"
    Image.new("RGB", (50, 70), color=(255, 0, 0)).save(bild_pfad, "PNG")

    dokument = Document(
        filename="seite.png",
        file_path=str(bild_pfad),
        file_type="png",
        status=DocumentStatus.UPLOADED,
    )
    session.add(dokument)
    session.commit()
    seite = DocumentPage(
        document_id=dokument.id,
        page_number=1,
        file_path=str(bild_pfad),
        file_type="png",
        is_extracted=True,
    )
    session.add(seite)
    session.commit()

    def _override_db():
        yield session

    app.dependency_overrides[get_db] = _override_db
    # main.py haengt die Router an die Auth ab; hier ist kein Login noetig.
    app.dependency_overrides[get_current_user] = lambda: None
    app.dependency_overrides[require_page_view] = lambda: None
    try:
        yield session, seite.id, bild_pfad
    finally:
        app.dependency_overrides.pop(get_db, None)
        app.dependency_overrides.pop(get_current_user, None)
        app.dependency_overrides.pop(require_page_view, None)
        # Cache-Dateien dieses Tests wieder entfernen.
        for alt in _cache_dir().glob(f"preview_{seite.id}_*"):
            alt.unlink(missing_ok=True)
        session.close()
        engine.dispose()


# ─── Cache-Header ──────────────────────────────────────────────────────────


@pytest.mark.api
@pytest.mark.unit
def test_preview_liefert_bild_mit_cache_header(db):
    _, page_id, _ = db

    antwort = client.get(f"/api/pages/{page_id}/preview")
    assert antwort.status_code == 200
    assert antwort.headers["content-type"] == "image/png"
    assert antwort.headers["cache-control"] == "private, max-age=86400"


@pytest.mark.api
@pytest.mark.unit
def test_preview_thumbnail_liefert_auch_cache_header(db):
    _, page_id, _ = db

    antwort = client.get(f"/api/pages/{page_id}/preview", params={"thumbnail": True})
    assert antwort.status_code == 200
    assert antwort.headers["cache-control"] == "private, max-age=86400"


# ─── Cache-Datei ───────────────────────────────────────────────────────────


@pytest.mark.api
@pytest.mark.unit
def test_thumbnail_wird_in_cache_datei_geschrieben(db):
    """Gerenderte Vorschauen landen in einer benannten Cache-Datei."""
    _, page_id, _ = db

    assert (
        client.get(
            f"/api/pages/{page_id}/preview", params={"thumbnail": True}
        ).status_code
        == 200
    )

    cache_datei = _cache_dir() / f"preview_{page_id}_0_thumb.png"
    assert cache_datei.exists()
    # Kein Temp-Datei-Muell im Cache-Ordner.
    assert not list(_cache_dir().glob(f"preview_{page_id}_*.tmp"))


@pytest.mark.api
@pytest.mark.unit
def test_cache_treffer_liefert_ohne_quelldatei(db):
    """Ist die Cache-Datei da, braucht die Quelldatei nicht mehr zu existieren."""
    _, page_id, bild_pfad = db
    assert (
        client.get(
            f"/api/pages/{page_id}/preview", params={"thumbnail": True}
        ).status_code
        == 200
    )

    bild_pfad.unlink()
    antwort = client.get(f"/api/pages/{page_id}/preview", params={"thumbnail": True})
    assert antwort.status_code == 200
    assert antwort.headers["content-type"] == "image/png"


@pytest.mark.api
@pytest.mark.unit
def test_deskew_aenderung_invalidiert_cache_datei(db):
    """Der Deskew-Winkel steckt im Dateinamen -> neue Datei, kein Alt-Bild."""
    session, page_id, _ = db
    assert (
        client.get(
            f"/api/pages/{page_id}/preview", params={"thumbnail": True}
        ).status_code
        == 200
    )

    seite = session.query(DocumentPage).filter(DocumentPage.id == page_id).first()
    seite.deskew_angle = 2.5
    session.commit()

    antwort = client.get(f"/api/pages/{page_id}/preview")
    assert antwort.status_code == 200

    assert (_cache_dir() / f"preview_{page_id}_250.png").exists()
    assert (_cache_dir() / f"preview_{page_id}_0_thumb.png").exists()
