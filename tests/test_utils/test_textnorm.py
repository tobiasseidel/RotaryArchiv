"""Tests für textnorm - Wortzerlegung und Vergleichsschluessel.

Zwei Zerlegungen mit verschiedenen Aufgaben liegen hier nebeneinander, und
genau das ist der Punkt, den diese Tests festhalten:

* ``split_words`` zerlegt nur an Leerzeichen. ``CLUB·DRESDEN`` bleibt **ein**
  Token. Das braucht ausschliesslich das PoC-Alignment mit den Tesseract-
  Wortboxen, weil Tesseract daraus eine Box macht -- wer es dort in zwei
  Schluessel zerlegt, steht mit zwei Werten gegen eine Box und erhaelt
  statt ``equal`` ein ``replace``.
* ``split_tokens`` zerlegt an allem ausser Buchstaben und Ziffern, so wie
  Google. ``CLUB·DRESDEN`` wird daraus ``club`` und ``dresden``. Das braucht
  die Suche und der Backfill, und die Nachbarschaft der so entstandenen
  ``ord``-Werte trägt die Wortgruppe.

Beide muessen ``normalize_word`` als kleinsten gemeinsamen Nenner teilen --
sonst ist ein Suchtreffer nicht deckungsgleich mit dem, was der Prueflauf
als „gleich" bewertet.
"""

import pytest

from src.rotary_archiv.utils.textnorm import (
    normalize_word,
    split_tokens,
    split_tokens_mit_pos,
    split_words,
)

pytestmark = pytest.mark.unit


class TestNormalizeWord:
    def test_gross_und_klein_sind_dasselbe(self):
        assert normalize_word("CLUB") == normalize_word("club")

    def test_satzzeichen_faellt_weg(self):
        assert normalize_word("CLUB-DRESD") == "clubdresd"

    def test_ziffern_bleiben(self):
        assert normalize_word("28.9.28.") == "28928"

    def test_trennzeichen_und_leerzeichen_ergeben_dasselbe(self):
        """Der Satz, auf dem die Suche aufbaut."""
        assert normalize_word("Club·Dresden") == normalize_word("club dresden")

    def test_leerer_input(self):
        assert normalize_word(None) == ""
        assert normalize_word("") == ""


class TestSplitWords:
    """Nur fuer das PoC-Alignment -- Leerzeichen sind Wortgrenzen."""

    def test_leerzeichen_und_zeilenumbrueche_trennen(self):
        assert split_words("  ROTARY   CLUB \n DRESDEN ") == [
            "ROTARY",
            "CLUB",
            "DRESDEN",
        ]

    def test_mitteldot_bleibt_im_token(self):
        """Genau das ist der Unterschied zu ``split_tokens``."""
        assert split_words("ROTARY CLUB·DRESDEN") == ["ROTARY", "CLUB·DRESDEN"]

    def test_leerer_input(self):
        assert split_words("") == []
        assert split_words(None) == []

    def test_fuehrende_rahmen_werden_gezogen(self):
        """Die stehen im Scan nirgends und wuerden eine Box wegfangen."""
        assert split_words("# Titel") == ["Titel"]
        assert split_words("# ROTARY CLUB") == ["ROTARY", "CLUB"]


class TestSplitTokens:
    """Google-Regel: alles ausser Buchstaben und Ziffern ist Wortgrenze."""

    def test_mitteldot_ist_wortgrenze(self):
        assert split_tokens("ROTARY CLUB·DRESDEN") == ["ROTARY", "CLUB", "DRESDEN"]

    def test_bindestrich_ist_wortgrenze(self):
        """Der Fund aus dem Bestand: ``Rotary-Club Dresden`` war frueher ein
        Token ``rotaryclub`` und mit ``club dresden`` unsuchbar."""
        assert split_tokens("Rotary-Club Dresden") == ["Rotary", "Club", "Dresden"]

    def test_satzzeichen_und_leerzeichen_trennen(self):
        assert split_tokens("CLUB, DRESDEN; e.V.") == ["CLUB", "DRESDEN", "e", "V"]

    def test_schweine_und_sonstige_zeichen_trennen(self):
        assert split_tokens("ROTARY-CLUB_DRESDEN") == ["ROTARY", "CLUB", "DRESDEN"]

    def test_leerer_input(self):
        assert split_tokens("") == []
        assert split_tokens(None) == []

    def test_nur_satzzeichen_ergibt_keine_tokens(self):
        """Daraus folgt: es gibt strukturell nichts mehr zu verwerfen."""
        assert split_tokens("...") == []
        assert split_tokens("---,;") == []

    def test_reihenfolge_bleibt_erhalten(self):
        """Sie ist die ``ord``-Spalte der Wort-Tabelle."""
        assert split_tokens("eins zwei, drei") == ["eins", "zwei", "drei"]


class TestSplitTokensMitPos:
    """Die Position im Rohtext -- der Ausschnitt muss an die Fundstelle."""

    def test_positionen_zeigen_auf_die_tokens(self):
        ergebnis = split_tokens_mit_pos("ROTARY CLUB·DRESDEN")
        assert ergebnis == [
            (0, "ROTARY"),
            (7, "CLUB"),
            (12, "DRESDEN"),
        ]

    def test_deckt_sich_mit_split_tokens(self):
        """Dieselbe Zerlegung, nur mit Position -- sonst waehlt die Suche eine
        Seite aus, deren Box die Trefferfindung dann nicht findet."""
        text = "Vorbemerkung: ROTARY CLUB·DRESDEN, Sekretariat"
        assert [t for _, t in split_tokens_mit_pos(text)] == split_tokens(text)

    def test_leerer_input(self):
        assert split_tokens_mit_pos("") == []
        assert split_tokens_mit_pos(None) == []

    def test_position_ist_der_anfang_des_tokens(self):
        """Die Tupel sind ``(position, token)`` -- die Position zuerst, weil
        sie die Spalte ist, nach der sortiert und gesucht wird."""
        text = "hier steht klee"
        positionen = {token: pos for pos, token in split_tokens_mit_pos(text)}
        assert positionen["klee"] == 11
        assert text[positionen["klee"] : positionen["klee"] + 4] == "klee"


class TestZerlegungStimmtUeberein:
    """Der Kernsatz: Suche und PoC muessen bei ``normalize_word`` landen."""

    def test_beide_zerlegungen_ergeben_gleiche_schluessel(self):
        text = "ROTARY CLUB·DRESDEN"
        aus_tokens = [normalize_word(t) for t in split_tokens(text)]
        aus_words = [normalize_word(t) for t in split_words(text)]
        assert aus_tokens == ["rotary", "club", "dresden"]
        assert aus_words == ["rotary", "clubdresden"]

    def test_unterschied_ist_bewusst_und_dokumentiert(self):
        """``split_words`` darf ``CLUB·DRESDEN`` NICHT teilen -- sonst bricht
        das PoC-Alignment, das eine Box gegen einen Schluessel prueft."""
        assert split_words("CLUB·DRESDEN") == ["CLUB·DRESDEN"]
        assert split_tokens("CLUB·DRESDEN") == ["CLUB", "DRESDEN"]
