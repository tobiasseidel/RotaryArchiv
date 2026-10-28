"""Tests für word_search - Volltextsuche über die Worttabelle.

Zwei Dinge werden hier abgesichert:

* der Suchschluessel muss dem der Tabelle entsprechen, sonst findet die
  Suche nichts, obwohl der Text da ist;
* die Rückfallebene, weil auf einer Instanz ohne Backfill `words` leer ist
  und eine Suche dann trefferlos wäre, obwohl OCR-Text existiert.

Die Hilffunktion legt Wort-Zeilen immer für **dieselbe** Seite an, deren
Text sie entnommen sind -- genau so, wie es der Backfill tut. Ein Word-Zeile
auf einer anderen Seite wäre eine Fixture, die nichts über den Code aussagt.
"""

from sqlalchemy import event

from src.rotary_archiv.core.models import (
    BBox,
    Document,
    DocumentPage,
    DocumentStatus,
    OCRResult,
    OCRSource,
    Word,
)
from src.rotary_archiv.services import word_search
from src.rotary_archiv.utils.textnorm import normalize_word

# Seite, deren Text NICHT in die Worttabelle wandert -- Grundlage für die
# Rückfallebene. Ihr Text ist absichtlich ein Teilstring-Trap: „Kleemann"
# enthält „klee", ist aber nicht „klee".
OHNE_INDEX = "Kleemann war anwesend"


# ─── Helfer ─────────────────────────────────────────────────────────────────


def _dokument(db):
    doc = Document(
        filename="protokoll.pdf",
        file_path="/data/protokoll.pdf",
        file_type="application/pdf",
        status=DocumentStatus.UPLOADED,
        is_composite=0,
    )
    db.add(doc)
    db.commit()
    db.refresh(doc)
    return doc


def _seite_mit(db, ocr_text, seitenzahl, *, mit_index=True):
    """Seite mit OCR-Text anlegen; Wort-Zeilen nur, wenn `mit_index`.

    `mit_index=False` bildet eine Instanz nach, deren Backfill noch nicht
    gelaufen ist: der Text existiert, `words` ist leer.
    """
    doc = db.query(Document).first()
    seite = DocumentPage(
        document_id=doc.id,
        page_number=seitenzahl,
        file_path=f"scans/{doc.id}/{seitenzahl}.png",
        file_type="png",
        is_extracted=True,
        ocr_text=ocr_text,
    )
    db.add(seite)
    db.commit()
    db.refresh(seite)
    db.add(
        OCRResult(
            document_id=doc.id,
            document_page_id=seite.id,
            source=OCRSource.OLLAMA_VISION,
            text=ocr_text,
        )
    )
    if mit_index:
        bbox = BBox(
            ocr_result_id=None,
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


# ─── Tests ──────────────────────────────────────────────────────────────────


class TestSchluessel:
    def test_einwort(self):
        assert word_search.schluessel_aus("Klee") == ["klee"]

    def test_zwei_woerter(self):
        assert word_search.schluessel_aus("Club Dresden") == ["club", "dresden"]

    def test_gross_und_klein_unterschiedslos(self):
        assert word_search.schluessel_aus("CLUB DRESDEN") == ["club", "dresden"]

    def test_satzzeichen_faellt_raus(self):
        assert word_search.schluessel_aus("Club Dresden:") == ["club", "dresden"]

    def test_nur_satzzeichen_ergibt_nichts(self):
        assert word_search.schluessel_aus("...") == []
        assert word_search.schluessel_aus("  ") == []

    def test_verbindet_zwei_schluessel(self):
        assert word_search.verbundener_schluessel(["club", "dresden"]) == [
            "clubdresden"
        ]

    def test_ein_schluessel_hat_nichts_zu_verbinden(self):
        assert word_search.verbundener_schluessel(["klee"]) == []

    def test_schluessel_stimmt_mit_der_tabelle_ueberein(self):
        """Der Kernsatz: Suchschluessel == Backfill-Schluessel.

        `CLUB·DRESDEN` ist im LLM-Text ein Token. Tippt der Benutzer
        „Club Dresden", muss genau derselbe Schlüssel herauskommen, den der
        Backfill gespeichert hat -- sonst sucht die DB nach etwas, das es so
        nicht gibt.
        """
        assert normalize_word("CLUB·DRESDEN") == "clubdresden"
        assert word_search.verbundener_schluessel(
            word_search.schluessel_aus("Club Dresden")
        ) == [normalize_word("CLUB·DRESDEN")]


class TestSucheMitIndex:
    def test_ein_ganzes_wort(self, db_session):
        _dokument(db_session)
        _seite_mit(db_session, "Hier steht der Klee im Beet", 1)

        treffer = word_search.suche(db_session, "klee")

        assert treffer.quelle == word_search.QUELLE_INDEX
        assert len(treffer.page_ids) == 1

    def test_teilstring_wird_nicht_gefunden(self, db_session):
        """Ganze Wörter statt Teilstrings -- anders als das alte ilike."""
        _dokument(db_session)
        _seite_mit(db_session, "Kleemann war anwesend", 1)

        assert word_search.suche(db_session, "klee").page_ids == []
        assert len(word_search.suche(db_session, "kleemann").page_ids) == 1

    def test_zwei_woerter_als_und(self, db_session):
        _dokument(db_session)
        _seite_mit(db_session, "Klee und Krause", 1)
        _seite_mit(db_session, "nur Klee", 2)

        treffer = word_search.suche(db_session, "klee krause")

        assert len(treffer.page_ids) == 1  # nur Seite 1 hat beide

    def test_verbundene_form_wird_mitgefunden(self, db_session):
        """`CLUB·DRESDEN` steht als ein Token -- die UND-Suche fand sie nicht."""
        _dokument(db_session)
        _seite_mit(db_session, "ROTARY CLUB·DRESDEN", 1)
        _seite_mit(db_session, "Der Club traf sich in Dresden", 2)

        treffer = word_search.suche(db_session, "club dresden")

        # Seite 2 über getrennte Wörter, Seite 1 ausschließlich über die
        # Verbundform -- ohne `verbundener_schluessel` wäre sie weg.
        assert len(treffer.page_ids) == 2

    def test_unbekanntes_wort_ist_leer(self, db_session):
        _dokument(db_session)
        _seite_mit(db_session, "Klee Krause", 1)

        assert word_search.suche(db_session, "xyzq").page_ids == []

    def test_unbenutzbarer_begriff_wirft_keine_ausnahme(self, db_session):
        _dokument(db_session)
        _seite_mit(db_session, "Klee Krause", 1)

        treffer = word_search.suche(db_session, "?!*")

        assert treffer.quelle == word_search.QUELLE_LEER
        assert treffer.page_ids == []

    def test_trefferseite_traegt_den_gesuchten_text(self, db_session):
        """Nicht nur Zahl, sondern die richtige Seite."""
        _dokument(db_session)
        _seite_mit(db_session, "Klee Krause", 1)
        ziel = _seite_mit(db_session, "Landschaftsschutz", 2)

        treffer = word_search.suche(db_session, "landschaftsschutz")

        assert treffer.page_ids == [ziel.id]


class TestRueckfallebene:
    def test_leere_worttabelle_faellt_auf_ilike_zurueck(self, db_session):
        """Ohne Backfill: nicht trefferlos sein, sondern wie bisher suchen."""
        _dokument(db_session)
        _seite_mit(db_session, OHNE_INDEX, 1, mit_index=False)

        treffer = word_search.suche(db_session, "klee")

        assert treffer.quelle == word_search.QUELLE_ILIKE
        assert len(treffer.page_ids) == 1  # Teilstring -- das alte Verhalten

    def test_gemischter_bestand_bleibt_beim_index(self, db_session):
        """Auch wenn nur EINE Seite indiziert ist, zählt die Tabelle als vorhanden.

        Ein Zurückfallen würde Seiten verlieren, die vor Kurzem erst eingestellt
        und noch nicht im Index sind -- und dabei stillschweigend die Quelle
        wechseln, ohne dass jemand davon wüsste.
        """
        _dokument(db_session)
        _seite_mit(db_session, "Klee Krause", 1)  # indiziert
        _seite_mit(db_session, OHNE_INDEX, 2, mit_index=False)  # nicht

        treffer = word_search.suche(db_session, "kleemann")

        assert treffer.quelle == word_search.QUELLE_INDEX
        assert treffer.page_ids == []

    def test_probe_ist_eine_abfrage(self, db_session):
        """`hat_worttabelle` ist eine Zeilenprobe, kein count(*)."""
        _dokument(db_session)

        bind = db_session.get_bind()
        zaehler = {"n": 0}

        def _mitzaehlen(*_a, **_k):
            zaehler["n"] += 1

        event.listen(bind, "before_cursor_execute", _mitzaehlen)
        try:
            word_search.hat_worttabelle(db_session)
        finally:
            event.remove(bind, "before_cursor_execute", _mitzaehlen)

        assert zaehler["n"] == 1

    def test_worttabelle_mit_einigen_zeilen_gilt_als_vorhanden(self, db_session):
        _dokument(db_session)
        _seite_mit(db_session, "Klee Krause", 1)

        assert word_search.hat_worttabelle(db_session) is True

    def test_ohne_wortzeilen_ist_sie_abwesend(self, db_session):
        _dokument(db_session)
        _seite_mit(db_session, OHNE_INDEX, 1, mit_index=False)

        assert word_search.hat_worttabelle(db_session) is False
