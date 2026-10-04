"""Unit-Tests fuer align -- laufen ohne DB und ohne Tesseract."""

from scripts.poc_textverify.align import (
    EXTRA,
    MATCH,
    MISMATCH,
    MISSING,
    align,
    align_tokens,
    tokenize,
)


class TestTokenize:
    def test_leer(self):
        assert tokenize("") == []
        assert tokenize(None) == []

    def test_markdown_praefixe_weg(self):
        assert tokenize("# Einleitung") == ["einleitung"]
        assert tokenize("## Der Weltkrieg") == ["der", "weltkrieg"]

    def test_gross_klein_wird_gleich(self):
        assert tokenize("Friedrich Salzburg") == tokenize("FRIEDRICH SALZBURG")

    def test_randsatzzeichen_weg(self):
        assert tokenize("(Nr. 4)") == ["nr", "4"]
        assert tokenize("Bericht.") == tokenize("Bericht")

    def test_satzzeichen_ist_woertrenner(self):
        """Wortgrenzen sind nicht nur Leerraum.

        Das LLM schreibt eine Ueberschrift als ``SEKRETARIAT:WAISENHAUSSTR.20``,
        Tesseract als ``SEKRETARIAT: WAISENHAUSSTR. 20``. Nur am Leerraum
        getrennt entsteht ein Einzel-Token gegen vier, und das Alignment
        meldet dann drei Zusatzfehler, obwohl beide Lesarten identisch sind.
        """
        ein_token = ["sekretariat", "waisenhausstr", "20"]
        assert tokenize("SEKRETARIAT:WAISENHAUSSTR.20") == ein_token
        assert tokenize("SEKRETARIAT: WAISENHAUSSTR. 20") == ein_token

    def test_bindestrich_trennt_wie_leerraum(self):
        """``Wochen-Bericht`` und ``Wochen- Bericht`` muessen dieselben
        Tokens ergeben -- auf der einen Seite steht der Bindestrich im Wort,
        auf der anderen hat ``join_words()`` den Zeilenumbruch durch
        Leerraum ersetzt."""
        assert tokenize("Wochen-Bericht.") == ["wochen", "bericht"]
        assert tokenize("Wochen-Bericht.") == tokenize("Wochen- Bericht.")

    def test_tesseract_zeilenenden_bindestrich_wiederhergestellt(self):
        """``join_words()`` hat den Zeilenumbruch verworfen: aus
        ``Golfspielan-\\nlage`` wurde ``Golfspielan- lage``. Nur die
        Tesseract-Seite wird wiederhergestellt, weil auf dem LLM-Text ein
        Bindestrich vor Kleinbuchstaben ein echtes Trennzeichen ist."""
        assert tokenize("Golfspielan- lage", restore_hyphens=True) == [
            "golfspielanlage"
        ]
        assert tokenize("Golfspielan- lage") == ["golfspielan", "lage"]
        assert tokenize("Golfspielanlage", restore_hyphens=True) == ["golfspielanlage"]

    def test_zeilenenden_bindestrich_wird_aufgeloest(self):
        assert tokenize("Salz-\nburg") == ["salzburg"]

    def test_typografie_vereinheitlicht(self):
        # U+2013 EN DASH, damit der Linter die Zeichenform nicht beanstandet
        assert tokenize("1874 \u2013 1914") == tokenize("1874 - 1914")

    def test_sperrung_wird_zusammengefuehrt(self):
        """Gesperrte Ueberschrift als Einzelbuchstaben und als ein Wort
        muessen dieselben Tokens ergeben -- sonst meldet das Alignment fuer
        jede gesperrte Zeile einen Wanderteff von 20 Tokens als Fehler."""
        assert tokenize("R O T A R Y") == ["rotary"]
        assert tokenize("ROTARY") == ["rotary"]
        assert tokenize("S a l z b u r g") == tokenize("Salzburg")

    def test_kurze_laufweite_bleibt_getrennt(self):
        """Zwei Einzelzeichen sind keine Sperrung -- sonst waeren Abkuerzungen
        wie "z B" oder "Nr" zwei Tokens auf der einen und eins auf der anderen
        Seite."""
        assert tokenize("z B") == ["z", "b"]

    def test_fortlaufender_schleife(self):
        """Regression: ein mehrzeichen-Token musste die Schleife vorantreiben."""
        assert tokenize("Hallo Welt") == ["hallo", "welt"]
        assert tokenize("a b c d") == ["abcd"]


class TestAlign:
    def test_beide_leer_hat_keine_aussage(self):
        al = align("", "")
        assert al.similarity is None
        assert al.n_units == 0
        assert al.error_rate is None

    def test_identisch(self):
        al = align("Rotary Club Dresden", "Rotary Club Dresden")
        assert al.similarity == 1.0
        assert al.counts == {MATCH: 3, MISMATCH: 0, MISSING: 0, EXTRA: 0}
        assert al.n_errors == 0
        assert al.error_rate == 0.0

    def test_fehlendes_wort_zaehlt_als_missing(self):
        """Der Fall, den textalign.agreement() uebersieht: der LLm-Text ist
        ein Teilstring der Referenz, die "enthalten in"-Messung liefert 1,0."""
        al = align("Rotary Dresden", "Rotary Club Dresden")
        assert al.counts[MISSING] == 1
        assert al.counts[MATCH] == 2
        assert al.similarity is not None and al.similarity < 1.0

    def test_zusaetzliches_wort_zaehlt_als_extra(self):
        al = align("Rotary Club extra Dresden", "Rotary Club Dresden")
        assert al.counts[EXTRA] == 1
        assert al.counts[MATCH] == 3

    def test_tippfehler_ist_mismatch_mit_teilähnlichkeit(self):
        al = align("Rotaty Club", "Rotary Club")
        assert al.counts[MISMATCH] == 1
        assert al.counts[MISSING] == 0 and al.counts[EXTRA] == 0
        mismatch = next(t for t in al.tokens if t.status == MISMATCH)
        assert mismatch.tess == "rotary"
        assert mismatch.llm == "rotaty"
        assert 0.0 < mismatch.sim < 1.0

    def test_ausschnitt_auf_leerer_gegenseite(self):
        """Kein einziges Tesseract-Wort: alles ist vom LLM zugegeben."""
        al = align("Rotary Club", "")
        assert al.counts[EXTRA] == 2
        assert al.similarity == 0.0

    def test_referenz_ohne_llm_text(self):
        al = align("", "Rotary Club")
        assert al.counts[MISSING] == 2
        assert al.similarity == 0.0

    def test_gleiche_lesart_trotz_sperrung(self):
        """Tesseract als Einzelbuchstaben, LLM als ein Wort."""
        al = align("ROTARY", "R O T A R Y")
        assert al.counts == {MATCH: 1, MISMATCH: 0, MISSING: 0, EXTRA: 0}
        assert al.similarity == 1.0

    def test_error_rate_spiegelt_schwelle(self):
        al = align("drei woerter hier", "drei hier")
        assert al.error_rate is not None
        assert 0.0 < al.error_rate < 1.0

    def test_fehlerfelder_ausgabe(self):
        al = align("Rotaty", "Rotary")
        errors = al.errors()
        assert len(errors) == 1
        assert errors[0]["status"] == MISMATCH
        assert {"status", "tess", "llm", "sim"} <= set(errors[0])

    def test_zeilenenden_bindestrich_erzeugt_keinen_fehler(self):
        """Die Tesseract-Lesung hat den Zeilenumbruch verloren; inhaltlich
        identische Lesarten duerfen deshalb nicht als Abweichung zaehlen."""
        al = align("Revelation-Golfspielanlage", "Revelation-Golfspielan- lage")
        assert al.counts == {MATCH: 2, MISMATCH: 0, MISSING: 0, EXTRA: 0}
        assert al.similarity == 1.0

    def test_align_setzt_hyphen_wiederherstellung(self):
        """Dasselbe Paar ohne die Wiederherstellung ist eine Abweichung --
        der Test deckt ab, dass ``align()`` das Flag wirklich setzt."""
        al = align_tokens(
            a=tokenize("Golfspielan- lage"), b=tokenize("Golfspielanlage")
        )
        assert al.n_errors > 0
