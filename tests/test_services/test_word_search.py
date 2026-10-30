"""Tests für word_search - Volltextsuche über die Worttabelle.

Vier Dinge werden hier abgesichert:

* der Suchschluessel muss dem der Tabelle entsprechen, sonst findet die
  Suche nichts, obwohl der Text da ist;
* die Anfragezerlegung (Google-Syntax): ``club dresden`` ist UND,
  ``"club dresden"`` eine Wortgruppe, ``club ODER dresden`` eine Alternative;
* die Trefferfindung folgt derselben Regel wie die Seitenauswahl -- sonst
  steht eine Seite in der Liste, ohne dass eine Box markiert werden kann;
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
from src.rotary_archiv.utils.textnorm import normalize_word, split_tokens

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


def _woerter_eintrag(db, bbox, seite, text):
    """Wort-Zeilen einer Box -- dieselbe Zerlegung wie der Backfill."""
    for ordnung, token in enumerate(split_tokens(text)):
        schluessel = normalize_word(token)
        if not schluessel:
            continue  # bei split_tokens strukturell ausgeschlossen
        db.add(
            Word(
                bbox_id=bbox.id,
                page_id=seite.id,
                ord=ordnung,
                text=token,
                normalized=schluessel,
            )
        )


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
        _woerter_eintrag(db, bbox, seite, ocr_text)
    db.commit()
    return seite


def _seite_mit_boxen(db, box_texte, seitenzahl):
    """Seite mit MEHREREN Boxen -- die Voraussetzung für „Wortgruppe vs. UND".

    Die Wörter stehen auf derselben Seite, aber in verschiedenen Boxen: die
    Lage, die im Bestand 383-mal vorkommt und bei der UND und Wortgruppe
    auseinanderfallen.
    """
    doc = db.query(Document).first()
    seite = DocumentPage(
        document_id=doc.id,
        page_number=seitenzahl,
        file_path=f"scans/{doc.id}/{seitenzahl}.png",
        file_type="png",
        is_extracted=True,
        ocr_text=" ".join(box_texte),
    )
    db.add(seite)
    db.commit()
    db.refresh(seite)
    for text in box_texte:
        bbox = BBox(
            ocr_result_id=None,
            page_id=seite.id,
            box_type="ocr",
            text=text,
        )
        db.add(bbox)
        db.flush()
        _woerter_eintrag(db, bbox, seite, text)
    db.commit()
    return seite


def _klausel(woerter, gruppe=False):
    return word_search.Klausel(tuple(woerter), gruppe)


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

    def test_mitteldot_ist_wortgrenze(self):
        """Google zerlegt an jedem Nicht-Buchstaben -- auch am Mittelpunkt."""
        assert word_search.schluessel_aus("CLUB·DRESDEN") == ["club", "dresden"]

    def test_schluessel_stimmt_mit_der_tabelle_ueberein(self):
        """Der Kernsatz: Suchschluessel == Backfill-Schluessel.

        `CLUB·DRESDEN` zerlegt der Backfill (``split_tokens``) in ``club``
        und ``dresden``. Tippt der Benutzer „Club Dresden", muss genau
        dieselbe Zerlegung herauskommen -- sonst sucht die DB nach etwas,
        das es so nicht gibt.
        """
        assert split_tokens("CLUB·DRESDEN") == ["CLUB", "DRESDEN"]
        assert word_search.schluessel_aus("Club Dresden") == [
            normalize_word(t) for t in split_tokens("CLUB·DRESDEN")
        ]


class TestAnfrage:
    """Die Zerlegung bestimmt die Seitenmenge -- deshalb ist sie Testgegenstand."""

    def test_ein_wort(self):
        anfrage = word_search.anfrage_aus("klee")
        assert anfrage.modus == word_search.MODUS_WORT
        assert anfrage.schluessel == ["klee"]

    def test_zwei_woerter_sind_und(self):
        anfrage = word_search.anfrage_aus("club dresden")
        assert anfrage.modus == word_search.MODUS_UND
        assert anfrage.schluessel == ["club", "dresden"]
        assert len(anfrage.alternativen) == 1
        assert len(anfrage.alternativen[0]) == 2  # zwei UND-Klauseln

    def test_anfuehrungszeichen_sind_gruppe(self):
        anfrage = word_search.anfrage_aus('"club dresden"')
        assert anfrage.modus == word_search.MODUS_GRUPPE
        gruppe = anfrage.alternativen[0][0]
        assert gruppe.gruppe is True
        assert gruppe.woerter == ("club", "dresden")

    def test_oder_gross(self):
        anfrage = word_search.anfrage_aus("club ODER dresden")
        assert anfrage.modus == word_search.MODUS_ODER
        assert len(anfrage.alternativen) == 2
        assert anfrage.alternativen[0][0].woerter == ("club",)
        assert anfrage.alternativen[1][0].woerter == ("dresden",)

    def test_oder_als_pipe(self):
        anfrage = word_search.anfrage_aus("club | dresden")
        assert anfrage.modus == word_search.MODUS_ODER
        assert len(anfrage.alternativen) == 2

    def test_oder_klein_gilt_als_wort(self):
        """Wie bei Google: nur ``OR``/``ODER`` gross ist ein Operator."""
        anfrage = word_search.anfrage_aus("club oder dresden")
        assert anfrage.modus == word_search.MODUS_UND
        assert anfrage.schluessel == ["club", "oder", "dresden"]

    def test_oder_innerhalb_einer_gruppe_zaehlt_nicht(self):
        """Die Gruppe gewinnt: „club ODER dresden" in Anfuehrungszeichen
        ist eine Gruppe aus drei Woertern, keine Alternative."""
        anfrage = word_search.anfrage_aus('"club ODER dresden"')
        assert anfrage.modus == word_search.MODUS_GRUPPE
        assert anfrage.alternativen[0][0].woerter == ("club", "oder", "dresden")

    def test_leere_alternative_wird_verworfen(self):
        """„club ODER" -- die leere Seite macht die Verknuepfung bedeutungslos."""
        anfrage = word_search.anfrage_aus("club ODER")
        assert anfrage.modus == word_search.MODUS_WORT
        assert anfrage.schluessel == ["club"]

    def test_nur_satzzeichen_gibt_none(self):
        assert word_search.anfrage_aus("...") is None
        assert word_search.anfrage_aus("  ") is None
        assert word_search.anfrage_aus("") is None


class TestTrefferPos:
    """Die Trefferfindung muss derselben Regel folgen wie die Seitenauswahl.

    Sonst steht eine Seite in der Liste, ohne dass eine Box markiert werden
    kann -- der Benutzer sieht eine Fundstelle, an der nichts hervorgehoben
    ist, und schliesst daraus, dass nur getrennt gesucht wurde. Auf der
    echten Datenkopie traf das 0 von 162 Verbundform-Seiten, gegen 100 %
    bei Einwoert-Suchen.
    """

    def _pos(self, text, woerter, gruppe=False):
        flat = " ".join(text.split())
        return word_search.treffer_pos(flat, _klausel(woerter, gruppe))

    def test_einwort_findet_sich_selbst(self):
        assert self._pos("Hier steht der Klee im Beet", ["klee"]) == 15

    def test_einwort_findet_teilstring_nicht(self):
        """„Kleemann" enthält „klee", ist aber nicht „klee"."""
        assert self._pos("Kleemann war anwesend", ["klee"]) is None

    def test_einwort_ignoriert_nachbarn(self):
        """Einzelwort-Klausel ohne Gruppenflag: Nachbarschaft egal."""
        assert self._pos("Der Club lud ein", ["club"]) == 4

    def test_gruppe_mit_leerzeichen(self):
        text = "ROTARY CLUB DRESDEN SEKRETARIAT"
        pos = self._pos(text, ["club", "dresden"], gruppe=True)
        assert pos is not None
        assert text[pos : pos + len("CLUB DRESDEN")] == "CLUB DRESDEN"

    def test_gruppe_mit_mitteldot(self):
        """Der eigentliche Fehlerfall: das LLM schreibt `CLUB·DRESDEN`.

        Die Seitenauswahl fand die Seite ueber die Zerlegung, die
        Trefferfindung verglich vorher den rohen Begriff und fand nichts.
        """
        pos = self._pos("ROTARY CLUB·DRESDEN", ["club", "dresden"], gruppe=True)
        assert pos is not None

    def test_ankor_ist_das_erste_einzelwort(self):
        """Der Ausschnitt soll bei der Fundstelle sitzen, nicht am Anfang."""
        text = "Vorbemerkung des Sekretariats: ROTARY CLUB·DRESDEN"
        pos = self._pos(text, ["club", "dresden"], gruppe=True)
        assert text[pos : pos + len("CLUB")] == "CLUB"

    def test_gruppe_mit_luecke_sind_kein_treffer(self):
        """Zwischen den Wörtern steht ein anderes Wort -- keine Nachbarschaft.

        Genau hier trennen sich UND und Wortgruppe: die Seite hat beide
        Wörter, aber die Gruppe steht nicht an einer Stelle, auf die man
        zeigen könnte.
        """
        assert (
            self._pos("Der Club traf sich in Dresden", ["club", "dresden"], gruppe=True)
            is None
        )
        assert (
            self._pos("Clubgast aus Dresden", ["club", "dresden"], gruppe=True) is None
        )

    def test_umgekehrte_reihenfolge_ist_kein_treffer(self):
        assert self._pos("Dresden CLUB", ["club", "dresden"], gruppe=True) is None


class TestTrefferInKasten:
    """Die ganze Anfrage -- eine Box ist nur markierbar, wenn sie sie traegt."""

    def _pos(self, text, begriff):
        anfrage = word_search.anfrage_aus(begriff)
        assert anfrage is not None
        return word_search.treffer_in_kasten(" ".join(text.split()), anfrage)

    def test_und_traegt_sich_in_einer_box(self):
        """Beide Wörter in derselben Box: markierbar, egal wie weit auseinander."""
        assert self._pos("Club und Dresden", "club dresden") is not None

    def test_gruppe_traegt_sich_nur_benachbart(self):
        assert self._pos("CLUB·DRESDEN", '"club dresden"') is not None
        assert self._pos("Club traf Dresden", '"club dresden"') is None

    def test_oder_markiert_die_zutreffende_alternative(self):
        assert self._pos("Nur Dresden", "club ODER dresden") is not None
        assert self._pos("Nur Klee", "club ODER dresden") is None


class TestSucheMitIndex:
    def test_ein_ganzes_wort(self, db_session):
        _dokument(db_session)
        _seite_mit(db_session, "Hier steht der Klee im Beet", 1)

        treffer = word_search.suche(db_session, "klee")

        assert treffer.quelle == word_search.QUELLE_INDEX
        assert treffer.modus == word_search.MODUS_WORT
        assert len(treffer.page_ids) == 1

    def test_teilstring_wird_nicht_gefunden(self, db_session):
        """Ganze Wörter statt Teilstrings -- anders als das alte ilike."""
        _dokument(db_session)
        _seite_mit(db_session, "Kleemann war anwesend", 1)

        assert word_search.suche(db_session, "klee").page_ids == []
        assert len(word_search.suche(db_session, "kleemann").page_ids) == 1

    def test_zwei_woerter_sind_und_seitenweit(self, db_session):
        _dokument(db_session)
        _seite_mit(db_session, "Klee und Krause", 1)
        _seite_mit(db_session, "nur Klee", 2)

        treffer = word_search.suche(db_session, "klee krause")

        assert treffer.modus == word_search.MODUS_UND
        assert len(treffer.page_ids) == 1  # nur Seite 1 hat beide

    def test_und_gilt_auch_ueber_boxgrenzen(self, db_session):
        """UND ist seitenweit: zwei Boxen auf derselben Seite reichen."""
        _dokument(db_session)
        _seite_mit_boxen(db_session, ["Der Club", "traf in Dresden"], 1)

        assert len(word_search.suche(db_session, "club dresden").page_ids) == 1

    def test_verklebte_form_ist_kein_treffer(self, db_session):
        """`clubdresden` ohne Trennzeichen ist EIN Wort -- wie bei Google.

        ``CLUB·DRESDEN`` dagegen zerlegt die neue Zerlegung in zwei Woerter
        und wird von der UND-Suche wie jede andere Nennung behandelt.
        """
        _dokument(db_session)
        _seite_mit(db_session, "ROTARY CLUBDRESDEN", 1)

        assert word_search.suche(db_session, "club dresden").page_ids == []
        assert len(word_search.suche(db_session, "clubdresden").page_ids) == 1

    def test_mitteldot_form_ist_keine_sonderregel_mehr(self, db_session):
        """`CLUB·DRESDEN` wird zurueckgefunden -- ohne `verbundener_schluessel`.

        Die fruehere Sonderregel existiert nicht mehr: die Zerlegung selbst
        liefert ``club`` und ``dresden``, die UND-Suche trifft.
        """
        _dokument(db_session)
        _seite_mit(db_session, "ROTARY CLUB·DRESDEN", 1)
        _seite_mit(db_session, "Der Club traf sich in Dresden", 2)

        treffer = word_search.suche(db_session, "club dresden")

        assert len(treffer.page_ids) == 2

    def test_gruppe_findet_nur_benachbarte(self, db_session):
        _dokument(db_session)
        _seite_mit(db_session, "ROTARY CLUB·DRESDEN", 1)
        _seite_mit(db_session, "Der Club traf sich in Dresden", 2)

        treffer = word_search.suche(db_session, '"club dresden"')

        assert treffer.modus == word_search.MODUS_GRUPPE
        # Seite 1 hat die Gruppe benachbart, Seite 2 nicht -- dort steht
        # „Club" und „Dresden" mit drei Woertern Abstand.
        assert len(treffer.page_ids) == 1

    def test_gruppe_zaehlt_nicht_ueber_boxgrenzen(self, db_session):
        """Zwei Boxen, je ein Wort: die Gruppe steht nirgends an einer Stelle."""
        _dokument(db_session)
        _seite_mit_boxen(db_session, ["Der Club", "in Dresden"], 1)

        assert word_search.suche(db_session, '"club dresden"').page_ids == []
        assert len(word_search.suche(db_session, "club dresden").page_ids) == 1

    def test_oder_ist_eine_verknuepfung(self, db_session):
        _dokument(db_session)
        _seite_mit(db_session, "nur der Club", 1)
        _seite_mit(db_session, "nur Dresden", 2)
        _seite_mit(db_session, "weder noch", 3)

        treffer = word_search.suche(db_session, "club ODER dresden")

        assert treffer.modus == word_search.MODUS_ODER
        assert len(treffer.page_ids) == 2

    def test_oder_als_pipe_ergibt_dasselbe(self, db_session):
        _dokument(db_session)
        _seite_mit(db_session, "nur der Club", 1)
        _seite_mit(db_session, "nur Dresden", 2)

        assert len(word_search.suche(db_session, "club | dresden").page_ids) == 2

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


class TestGruppe:
    """`seiten_mit_gruppe` directly: Nachbarschaft ueber `ord` in einer Box."""

    def test_zwei_woerter_benachbart(self, db_session):
        _dokument(db_session)
        _seite_mit(db_session, "ROTARY CLUB·DRESDEN", 1)

        assert len(word_search.seiten_mit_gruppe(db_session, ["club", "dresden"])) == 1

    def test_mit_abstand_kein_treffer(self, db_session):
        _dokument(db_session)
        _seite_mit(db_session, "Der Club traf sich in Dresden", 1)

        assert word_search.seiten_mit_gruppe(db_session, ["club", "dresden"]) == []

    def test_reihenfolge_zaehlt(self, db_session):
        _dokument(db_session)
        _seite_mit(db_session, "DRESDEN CLUB", 1)

        assert word_search.seiten_mit_gruppe(db_session, ["club", "dresden"]) == []
        assert len(word_search.seiten_mit_gruppe(db_session, ["dresden", "club"])) == 1

    def test_dreigliedrige_kette(self, db_session):
        _dokument(db_session)
        _seite_mit(db_session, "Club Gast Dresden", 1)
        _seite_mit(db_session, "Club und dann Dresden", 2)

        treffer = word_search.seiten_mit_gruppe(db_session, ["club", "gast", "dresden"])

        assert len(treffer) == 1  # nur Seite 1 hat die drei benachbart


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
