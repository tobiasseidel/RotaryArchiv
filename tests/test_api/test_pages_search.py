"""Tests für GET /api/pages/search über die HTTP-Kette.

Warum das eigener Test ist und nicht zum Dienst dazugehört: der Dienst
`word_search.suche()` war von Anfang an korrekt. Der Fehler saß im Endpunkt,
der `QUELLE_LEER` nicht behandelt hat und den unbenutzbaren Begriff in den
`ilike`-Zweig laufen ließ -- "..." fand dann 185 Seiten. Wer nur den Dienst
testet, sieht das nie. Deshalb wird hier die HTTP-Antwort geprüft, inklusive
der Felder, die das Frontend anzeigt.
"""

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from src.rotary_archiv.api.pages import require_page_view
from src.rotary_archiv.core.database import get_db
from src.rotary_archiv.core.models import (
    Base,
    BBox,
    Document,
    DocumentPage,
    DocumentStatus,
    OCRResult,
    OCRSource,
    Word,
)
from src.rotary_archiv.main import app
from src.rotary_archiv.utils.textnorm import normalize_word

client = TestClient(app)


@pytest.fixture(autouse=True)
def _db():
    """In-Memory-Datenbank + Auth-Override für die Dauer eines Tests."""
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine)()

    def _override_db():
        yield session

    app.dependency_overrides[get_db] = _override_db
    app.dependency_overrides[require_page_view] = lambda: None
    try:
        yield session
    finally:
        app.dependency_overrides.pop(get_db, None)
        app.dependency_overrides.pop(require_page_view, None)
        session.close()
        engine.dispose()


def _seite_anlegen(db, ocr_text, seitenzahl, *, mit_index=True):
    """Seite mit OCR-Text; Wort-Zeilen nur, wenn `mit_index`.

    Wort-Zeilen entstehen aus **demselben** Text wie die Box, genau wie der
    Backfill es tut. Sonst prüft der Test eine Fixture, die es in der
    Produktiv-Instanz so nicht gibt.
    """
    doc = db.query(Document).first()
    if doc is None:
        doc = Document(
            filename="protokoll.pdf",
            file_path="uploads/protokoll.pdf",
            file_type="application/pdf",
            status=DocumentStatus.UPLOADED,
        )
        db.add(doc)
        db.commit()
        db.refresh(doc)

    seite = DocumentPage(
        document_id=doc.id,
        page_number=seitenzahl,
        file_path=f"pages/{doc.id}/{seitenzahl}.png",
        file_type="png",
        is_extracted=True,
        ocr_text=ocr_text,
    )
    db.add(seite)
    db.commit()
    db.refresh(seite)

    ocr = OCRResult(
        document_id=doc.id,
        document_page_id=seite.id,
        source=OCRSource.OLLAMA_VISION,
        text=ocr_text,
        bbox_data=[{"text": ocr_text, "bbox": [0.1, 0.1, 0.9, 0.2], "box_type": "ocr"}],
    )
    db.add(ocr)
    db.flush()

    if mit_index:
        bbox = BBox(
            ocr_result_id=ocr.id,
            page_id=seite.id,
            box_type="ocr",
            text=ocr_text,
        )
        db.add(bbox)
        db.flush()
        for ordnung, wort in enumerate(ocr_text.split()):
            schluessel = normalize_word(wort)
            if not schluessel:
                continue
            db.add(
                Word(
                    bbox_id=bbox.id,
                    page_id=seite.id,
                    ord=ordnung,
                    text=wort,
                    normalized=schluessel,
                )
            )
    db.commit()
    return seite


def _suche(q, limit=500):
    return client.get("/api/pages/search", params={"q": q, "limit": limit})


# ─── Tests ──────────────────────────────────────────────────────────────────


class TestAntwortfelder:
    def test_die_drei_felder_des_frontends_sind_dabei(self, _db):
        """`quelle` und `schluessel` sind der Grund für den ganzen Endpoint-Zweig."""
        _seite_anlegen(_db, "ROTARY CLUB DRESDEN", 1)

        antwort = _suche("club dresden")

        assert antwort.status_code == 200
        daten = antwort.json()
        for feld in (
            "quelle",
            "schluessel",
            "total_pages",
            "total_hits",
            "pages",
            "hits",
        ):
            assert feld in daten, f"Feld {feld} fehlt -- das Frontend zeigt es an"
        assert daten["quelle"] == "index"
        assert daten["schluessel"] == ["club", "dresden"]

    def test_trefferliste_und_seitenliste_passen_zusammen(self, _db):
        _seite_anlegen(_db, "Klee im Beet", 1)
        _seite_anlegen(_db, "Klee und Krause", 2)

        daten = _suche("klee").json()

        assert daten["total_pages"] == 2
        assert daten["total_hits"] >= 1
        assert len(daten["pages"]) == 2
        # Treffer tragen `page_id`, Seiten tragen `id` -- dieselbe Zahl,
        # anderer Feldname. Ein Treffer darf nie auf eine Seite zeigen,
        # die nicht geliefert wurde, sonst zoomt der Viewer ins Leere.
        assert {h["page_id"] for h in daten["hits"]} <= {
            p["id"] for p in daten["pages"]
        }


class TestUnbenutzbarerBegriff:
    def test_drei_punkte_finden_nichts(self, _db):
        """Der Fehler, den nur die HTTP-Kette zeigte.

        Der Dienst liefert `quelle='leer'` und nichts. Der Endpunkt behandelte
        `leer` nicht und suchte stattdessen ilike nach "%...%" -- das gab 185
        Seiten in der Live-Kopie.
        """
        _seite_anlegen(_db, "Klee im Beet und sonst etwas ...", 1)

        daten = _suche("...").json()

        assert daten["quelle"] == "leer"
        assert daten["total_pages"] == 0, "aus 'leer' darf keine Trefferliste werden"
        assert daten["pages"] == []
        assert daten["hits"] == []

    def test_nur_satzzeichen_und_leerraum_finden_nichts(self, _db):
        _seite_anlegen(_db, "Klee im Beet", 1)

        for begriff in ("...", "?!*", "   "):
            antwort = _suche(begriff)
            if antwort.status_code != 200:
                # Validierung darf ablehnen, aber nie 500 liefern.
                assert antwort.status_code in (400, 422)
                continue
            daten = antwort.json()
            assert daten["total_pages"] == 0, f"{begriff!r} darf nichts finden"
            assert daten["quelle"] == "leer"

    def test_auch_ohne_worttabelle_findet_ein_leerer_begriff_nichts(self, _db):
        """`leer` darf nie in den ilike-Zweig fallen -- auch dort nicht."""
        _seite_anlegen(_db, "Klee im Beet ...", 1, mit_index=False)

        daten = _suche("...").json()

        assert daten["total_pages"] == 0
        assert daten["quelle"] == "leer"


class TestRueckfallebene:
    def test_ohne_worttabelle_wird_ilike_genutzt(self, _db):
        """Auf einer Instanz ohne Backfill: nicht trefferlos sein."""
        _seite_anlegen(_db, "Kleemann war anwesend", 1, mit_index=False)

        daten = _suche("klee").json()

        assert daten["quelle"] == "ilike"
        assert daten["total_pages"] == 1  # Teilstring -- das alte Verhalten

    def test_mit_worttabelle_wird_nicht_zurueckgefallen(self, _db):
        _seite_anlegen(_db, "Kleemann war anwesend", 1)  # indiziert
        _seite_anlegen(_db, "Klee Krause", 2)

        daten = _suche("klee").json()

        assert daten["quelle"] == "index"
        assert daten["total_pages"] == 1  # ganze Woerter: nur Seite 2


class TestGanzeWoerter:
    def test_teilstring_wird_nicht_gefunden(self, _db):
        _seite_anlegen(_db, "Kleemann war anwesend", 1)

        assert _suche("klee").json()["total_pages"] == 0
        assert _suche("kleemann").json()["total_pages"] == 1

    def test_verbundene_form_wird_mitgefunden(self, _db):
        """`CLUB·DRESDEN` ist ein Token -- die reine UND-Suche verfehlt es."""
        _seite_anlegen(_db, "ROTARY CLUB·DRESDEN", 1)
        _seite_anlegen(_db, "Der Club traf sich in Dresden", 2)

        daten = _suche("Club Dresden").json()

        assert daten["total_pages"] == 2

    def test_mehrwort_abfrage_ist_und(self, _db):
        _seite_anlegen(_db, "Klee und Krause", 1)
        _seite_anlegen(_db, "nur Klee", 2)

        assert _suche("klee krause").json()["total_pages"] == 1


class TestValidierung:
    def test_zu_langer_begriff_gibt_422_und_keinen_500er(self, _db):
        antwort = _suche("a" * 300)

        assert antwort.status_code == 422

    def test_zu_kurzer_begriff_gibt_422(self, _db):
        antwort = _suche("k")

        assert antwort.status_code == 422

    def test_unbekanntes_wort_gibt_leere_liste_ohne_fehler(self, _db):
        _seite_anlegen(_db, "Klee im Beet", 1)

        antwort = _suche("xyzqxyzq")

        assert antwort.status_code == 200
        assert antwort.json()["total_pages"] == 0
