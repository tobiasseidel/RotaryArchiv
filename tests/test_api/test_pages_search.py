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

from src.rotary_archiv.api.auth import get_current_user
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
from src.rotary_archiv.utils.textnorm import normalize_word, split_tokens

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
    # Zusätzlich zum Seiten-Check überschreibt main.py jetzt die Router
    # mit Depends(get_current_user) -- ohne diesen Override kommt jeder
    # Aufruf als 401 zurück, bevor require_page_view überhaupt greift.
    app.dependency_overrides[get_current_user] = lambda: None
    app.dependency_overrides[require_page_view] = lambda: None
    try:
        yield session
    finally:
        app.dependency_overrides.pop(get_db, None)
        app.dependency_overrides.pop(get_current_user, None)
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
        # Dieselbe Zerlegung wie der Backfill: `split_tokens` (Google-Regel),
        # nicht `split_words`. Sonst prüft der Test eine Worttabelle, die es
        # in der Produktiv-Instanz so nicht gibt.
        for ordnung, token in enumerate(split_tokens(ocr_text)):
            schluessel = normalize_word(token)
            if not schluessel:
                continue
            db.add(
                Word(
                    bbox_id=bbox.id,
                    page_id=seite.id,
                    ord=ordnung,
                    text=token,
                    normalized=schluessel,
                )
            )
    db.commit()
    return seite


def _suche(q, limit=500):
    return client.get("/api/pages/search", params={"q": q, "limit": limit})


# ─── Tests ──────────────────────────────────────────────────────────────────


class TestAntwortfelder:
    def test_die_felder_des_frontends_sind_dabei(self, _db):
        """`quelle`, `schluessel` und `modus` sind der Grund für den Endpoint-Zweig."""
        _seite_anlegen(_db, "ROTARY CLUB DRESDEN", 1)

        antwort = _suche("club dresden")

        assert antwort.status_code == 200
        daten = antwort.json()
        for feld in (
            "quelle",
            "schluessel",
            "modus",
            "total_pages",
            "total_hits",
            "pages",
            "hits",
        ):
            assert feld in daten, f"Feld {feld} fehlt -- das Frontend zeigt es an"
        assert daten["quelle"] == "index"
        assert daten["schluessel"] == ["club", "dresden"]
        assert daten["modus"] == "und"

    def test_modus_beschreibt_die_zerlegung(self, _db):
        """Derselbe Bestand, drei Eingaben, drei Modi -- und jede eigene Menge."""
        _seite_anlegen(_db, "ROTARY CLUB·DRESDEN", 1)
        _seite_anlegen(_db, "Der Club traf sich in Dresden", 2)

        assert _suche("club dresden").json()["modus"] == "und"
        assert _suche('"club dresden"').json()["modus"] == "gruppe"
        assert _suche("club ODER dresden").json()["modus"] == "oder"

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

    def test_mitteldot_form_wird_mitgefunden(self, _db):
        """`CLUB·DRESDEN` zerlegt die Zerlegung in zwei Wörter -- wie Google.

        Die frühere Sonderregel `verbundener_schluessel` gibt es nicht mehr:
        die UND-Suche findet die Überschrift von selbst, weil `·` eine
        Wortgrenze ist.
        """
        _seite_anlegen(_db, "ROTARY CLUB·DRESDEN", 1)
        _seite_anlegen(_db, "Der Club traf sich in Dresden", 2)

        daten = _suche("Club Dresden").json()

        assert daten["total_pages"] == 2

    def test_verklebte_form_bleibt_eigenes_wort(self, _db):
        """`CLUBDRESDEN` ohne Trennzeichen ist ein Wort -- und bleibt es.

        Wie bei Google: `club dresden` findet den Klebstoff nicht, wer ihn
        sucht, muss ihn so tippen, wie er dasteht.
        """
        _seite_anlegen(_db, "ROTARY CLUBDRESDEN", 1)

        assert _suche("Club Dresden").json()["total_pages"] == 0
        assert _suche("clubdresden").json()["total_pages"] == 1

    def test_mehrwort_abfrage_ist_und_seitenweit(self, _db):
        _seite_anlegen(_db, "Klee und Krause", 1)
        _seite_anlegen(_db, "nur Klee", 2)

        assert _suche("klee krause").json()["total_pages"] == 1


class TestWortgruppe:
    """`"..."` verlangt Nachbarschaft -- UND verlangt sie nicht."""

    def test_gruppe_findet_nur_benachbarte_woerter(self, _db):
        _seite_anlegen(_db, "ROTARY CLUB·DRESDEN", 1)
        _seite_anlegen(_db, "Der Club traf sich in Dresden", 2)

        gruppe = _suche('"club dresden"').json()
        und = _suche("club dresden").json()

        assert und["total_pages"] == 2  # seitenweit, Abstand egal
        assert gruppe["total_pages"] == 1  # nur die benachbarte Überschrift

    def test_gruppe_zaehlt_auch_verchiedene_trennzeichen(self, _db):
        """Ob Leerzeichen, Mittelpunkt oder Bindestrich -- Nachbarschaft ist gleich."""
        _seite_anlegen(_db, "CLUB·DRESDEN", 1)
        _seite_anlegen(_db, "CLUB-DRESDEN", 2)
        _seite_anlegen(_db, "CLUB DRESDEN", 3)

        assert _suche('"club dresden"').json()["total_pages"] == 3


class TestOder:
    def test_oder_ist_eine_verknuepfung(self, _db):
        _seite_anlegen(_db, "nur der Club", 1)
        _seite_anlegen(_db, "nur Dresden", 2)
        _seite_anlegen(_db, "weder noch", 3)

        daten = _suche("club ODER dresden").json()

        assert daten["total_pages"] == 2
        assert daten["modus"] == "oder"

    def test_pipe_ergibt_dasselbe(self, _db):
        _seite_anlegen(_db, "nur der Club", 1)
        _seite_anlegen(_db, "nur Dresden", 2)

        assert _suche("club | dresden").json()["total_pages"] == 2

    def test_kleines_oder_ist_kein_operator(self, _db):
        """Wie bei Google: nur ``ODER`` gross wird als Operator erkannt."""
        _seite_anlegen(_db, "nur der Club", 1)
        _seite_anlegen(_db, "nur Dresden", 2)

        # Jetzt UND aus drei Wörtern -- und keiner der beiden Seiten fehlt
        # „oder" als Wort, deshalb trifft keine Alternative.
        daten = _suche("club oder dresden").json()

        assert daten["modus"] == "und"
        assert daten["total_pages"] == 0


class TestBoxmarkierung:
    """Die Trefferfindung muss derselben Regel folgen wie die Seitenauswahl.

    Sonst steht eine Seite in der Liste, ohne dass eine Box markiert werden
    kann -- der Benutzer sieht eine Fundstelle, an der nichts hervorgehoben
    ist. Auf der echten Datenkopie traf das 0 der 162 Verbundform-Seiten,
    waehrend Einwoert-Suchen 100 % markierten. Deshalb wird hier die
    `region_id` geprueft und nicht nur `total_pages`.
    """

    def test_mitteldot_form_bekommt_eine_region_id(self, _db):
        """`CLUB·DRESDEN` im Boxtext -- der rohe Begriff verfehlt es."""
        _seite_anlegen(_db, "ROTARY CLUB·DRESDEN", 1)

        daten = _suche("Club Dresden").json()

        assert daten["total_pages"] == 1
        assert len(daten["hits"]) == 1
        assert daten["hits"][0]["region_id"] is not None

    def test_sitzt_an_der_fundstelle_und_nicht_am_textanfang(self, _db):
        """Der Vorspann ist länger als das Ausschnittfenster (70 Zeichen).

        Kurzer Text hätte den Test nicht aussagefähig gemacht: dann reicht das
        Fenster bis zum Anfang und zeigt ohnehin alles, ganz ohne Anker. Deshalb
        genügend Vorspann, damit sichtbar wird, **wo** der Ausschnitt endet.
        """
        vorspann = "Der vorliegende Protokollband enthaelt die Niederschriften der "
        vorspann += "Sitzungen des laufenden Verwaltungsjahres. "
        assert len(vorspann) > 70
        _seite_anlegen(_db, vorspann + "ROTARY CLUB·DRESDEN", 1)

        snip = _suche("Club Dresden").json()["hits"][0]["snippet"]

        assert snip.endswith("ROTARY CLUB·DRESDEN")
        assert snip.startswith("…")  # Vorspann abgeschnitten -- Fundstelle am Ende

    def test_einzelwort_markiert_nur_die_ganze_wortbox(self, _db):
        """`klee` darf `Kleemann` nicht markieren -- die Worttabelle tut es auch nicht."""
        _seite_anlegen(_db, "Kleemann war anwesend", 1)

        assert _suche("klee").json()["hits"] == []

    def test_und_markiert_auch_woerter_mit_luecke(self, _db):
        """UND: beide Wörter in derselben Box, aber nicht nebeneinander.

        Die Box trägt beide Klauseln, deshalb ist sie markierbar. „Dresdner"
        wäre kein Treffer -- die Worttabelle speichert es als eigenes Wort.
        """
        _seite_anlegen(_db, "Der Club lud die Delegation aus Dresden ein", 1)

        daten = _suche("Club Dresden").json()

        assert daten["total_pages"] == 1
        assert daten["hits"] != []

    def test_gruppe_markiert_woerter_mit_luecke_nicht(self, _db):
        """Wortgruppe mit Lücke: die Box trägt die Gruppe nicht -- keine Markierung.

        Die Seite steht auch nicht in der Liste, weil `seiten_mit_gruppe`
        dieselbe Nachbarschaft verlangt. Das ist beabsichtigt: „hier" gibt
        es an dieser Stelle nicht, nur „woanders auf der Seite".
        """
        _seite_anlegen(_db, "Der Club lud die Delegation aus Dresden ein", 1)

        daten = _suche('"Club Dresden"').json()

        assert daten["total_pages"] == 0
        assert daten["hits"] == []

    def test_und_ohne_gemeinsame_box_liefert_seite_ohne_region(self, _db):
        """Zwei Boxen, je ein Wort: UND trifft, aber keine Box trägt beide.

        Die Seite erscheint mit `region_id=None` -- der Viewer zeigt den
        Volltextausschnitt statt eines Boxfokus, und das ist ehrlicher als
        eine Markierung an einer Stelle, wo die Gruppe nicht steht.
        """
        seite = _seite_anlegen(_db, "Klee im Beet", 1)  # legt das Dokument an
        seite = DocumentPage(
            document_id=seite.document_id,
            page_number=2,
            file_path=f"pages/{seite.document_id}/2.png",
            file_type="png",
            is_extracted=True,
            ocr_text="Der Club lud ein nach Dresden",
        )
        _db.add(seite)
        _db.commit()
        _db.refresh(seite)
        for text in ("Der Club lud ein", "nach Dresden"):
            bbox = BBox(ocr_result_id=None, page_id=seite.id, box_type="ocr", text=text)
            _db.add(bbox)
            _db.flush()
            for ordnung, token in enumerate(split_tokens(text)):
                _db.add(
                    Word(
                        bbox_id=bbox.id,
                        page_id=seite.id,
                        ord=ordnung,
                        text=token,
                        normalized=normalize_word(token),
                    )
                )
        _db.commit()

        daten = _suche("Club Dresden").json()

        assert daten["total_pages"] == 1
        assert daten["hits"] != []
        assert daten["hits"][0]["region_id"] is None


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
