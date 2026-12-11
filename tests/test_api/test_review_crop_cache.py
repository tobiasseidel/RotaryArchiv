"""Crop-Preview der BBox wird gecacht statt jedes Mal neu gerendert.

`GET /api/review/pages/{page_id}/bboxes/{index}/crop-preview` legte frueher
eine neue ``NamedTemporaryFile(delete=False)`` an (Temp-Datei-Leak). Jetzt
gibt es eine deterministische Cache-Datei unter ``data/preview_cache/`` mit
allen Bild-Parametern im Namen, ausgeliefert mit
``Cache-Control: private, max-age=86400``.
"""

from fastapi.testclient import TestClient
from PIL import Image
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from src.rotary_archiv.api.auth import get_current_user
from src.rotary_archiv.core.database import get_db
from src.rotary_archiv.core.models import (
    Base,
    Document,
    DocumentPage,
    DocumentStatus,
    OCRResult,
    OCRSource,
)
from src.rotary_archiv.main import app

client = TestClient(app)

BBOX_DATEN = [
    {"text": "Zeile", "bbox_pixel": [100, 100, 400, 160]},
    {"text": "naechste", "bbox_pixel": [100, 200, 400, 260]},
]


@pytest.fixture()
def db(tmp_path, monkeypatch):
    """In-Memory-Datenbank mit einer Seite + OCRResult, dessen BBoxen."""
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine)()

    pdf_pfad = tmp_path / "dokument.pdf"
    pdf_pfad.write_bytes(b"%PDF-1.4 (Platzhalter)")

    dokument = Document(
        filename="dokument.pdf",
        file_path=str(pdf_pfad),
        file_type="pdf",
        status=DocumentStatus.UPLOADED,
    )
    session.add(dokument)
    session.commit()
    seite = DocumentPage(document_id=dokument.id, page_number=1, file_type="pdf")
    session.add(seite)
    session.commit()
    session.add(
        OCRResult(
            document_id=dokument.id,
            document_page_id=seite.id,
            source=OCRSource.PDF_NATIVE,
            text="Text",
            bbox_data=BBOX_DATEN,
            image_width=1000,
            image_height=1414,
        )
    )
    session.commit()

    # Seiten-Extraktion mocken: kein Poppler/PDF noetig, aber echte PIL-Bilder.
    monkeypatch.setattr(
        "src.rotary_archiv.utils.pdf_utils.extract_page_as_image",
        lambda *args, **kwargs: Image.new("RGB", (1000, 1414), "white"),
    )
    # Cache-Ordner nach tmp_path legen, damit der Repo-Ordner sauber bleibt.
    cache_dir = tmp_path / "preview_cache"
    cache_dir.mkdir()
    monkeypatch.setattr(
        "src.rotary_archiv.api.review._crop_cache_dir", lambda: cache_dir
    )

    def _override_db():
        yield session

    app.dependency_overrides[get_db] = _override_db
    app.dependency_overrides[get_current_user] = lambda: None
    try:
        yield session, seite.id, cache_dir
    finally:
        app.dependency_overrides.pop(get_db, None)
        app.dependency_overrides.pop(get_current_user, None)
        session.close()
        engine.dispose()


def _crop_url(page_id: int, index: int = 0, **params) -> str:
    url = f"/api/review/pages/{page_id}/bboxes/{index}/crop-preview"
    if params:
        url += "?" + "&".join(f"{k}={v}" for k, v in params.items())
    return url


# ─── Rendering + Cache-Header ──────────────────────────────────────────────


@pytest.mark.api
@pytest.mark.unit
def test_crop_preview_rendert_und_liefert_cache_header(db):
    _, page_id, cache_dir = db

    antwort = client.get(_crop_url(page_id))
    assert antwort.status_code == 200
    assert antwort.headers["content-type"] == "image/png"
    assert antwort.headers["cache-control"] == "private, max-age=86400"

    dateien = list(cache_dir.glob(f"crop_{page_id}_0_*.png"))
    assert len(dateien) == 1
    # Kein Temp-Datei-Muell.
    assert not list(cache_dir.glob("*.tmp"))


@pytest.mark.api
@pytest.mark.unit
def test_crop_preview_cache_treffer_ohne_rendering(db, monkeypatch):
    """Ist die Cache-Datei da, wird nicht mehr gerendert."""
    _, page_id, cache_dir = db
    assert client.get(_crop_url(page_id)).status_code == 200

    # Rendering danach komplett unmoeglich machen.
    def _kaputt(*args, **kwargs):
        raise AssertionError("darf nicht gerendert werden")

    monkeypatch.setattr(
        "src.rotary_archiv.utils.pdf_utils.extract_page_as_image", _kaputt
    )

    antwort = client.get(_crop_url(page_id))
    assert antwort.status_code == 200
    assert len(list(cache_dir.glob(f"crop_{page_id}_0_*.png"))) == 1


# ─── Cache-Invalidierung ueber Parameter ───────────────────────────────────


@pytest.mark.api
@pytest.mark.unit
def test_padding_und_border_erzeugen_eigene_cache_dateien(db):
    _, page_id, cache_dir = db
    assert client.get(_crop_url(page_id, padding=20, border=3)).status_code == 200
    assert client.get(_crop_url(page_id, padding=50, border=3)).status_code == 200
    assert client.get(_crop_url(page_id, padding=20, border=1)).status_code == 200

    assert len(list(cache_dir.glob(f"crop_{page_id}_0_*.png"))) == 3


@pytest.mark.api
@pytest.mark.unit
def test_bbox_index_erzeugt_eigene_cache_datei(db):
    _, page_id, cache_dir = db
    assert client.get(_crop_url(page_id, index=0)).status_code == 200
    assert client.get(_crop_url(page_id, index=1)).status_code == 200

    assert len(list(cache_dir.glob(f"crop_{page_id}_*.png"))) == 2


@pytest.mark.api
@pytest.mark.unit
def test_bbox_daten_aenderung_invalidiert_cache(db, monkeypatch):
    """Geaenderte BBox-Daten -> anderer Hash -> neue Cache-Datei."""
    _, page_id, cache_dir = db
    assert client.get(_crop_url(page_id)).status_code == 200
    alt = list(cache_dir.glob(f"crop_{page_id}_0_*.png"))
    assert len(alt) == 1

    session = db[0]
    ocr = session.query(OCRResult).first()
    ocr.bbox_data = [
        {"text": "verschoben", "bbox_pixel": [150, 120, 450, 180]},
        BBOX_DATEN[1],
    ]
    session.commit()

    antwort = client.get(_crop_url(page_id))
    assert antwort.status_code == 200
    neu = [p for p in cache_dir.glob(f"crop_{page_id}_0_*.png") if p != alt[0]]
    assert len(neu) == 1


# ─── Fehlerfaelle ──────────────────────────────────────────────────────────


@pytest.mark.api
@pytest.mark.unit
def test_crop_preview_unbekannte_seite_ist_404(db):
    assert client.get(_crop_url(999999)).status_code == 404


@pytest.mark.api
@pytest.mark.unit
def test_crop_preview_bbox_index_ausserhalb_ist_404(db):
    _, page_id, _ = db
    assert client.get(_crop_url(page_id, index=17)).status_code == 404
