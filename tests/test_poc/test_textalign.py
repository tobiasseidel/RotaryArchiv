"""Unit-Tests fuer textalign -- laufen ohne DB und ohne Tesseract."""

from scripts.poc_textverify.textalign import (
    agreement,
    classify,
    is_placeholder,
    normalize,
    normalize_spaced,
    similarity,
)


class TestNormalize:
    def test_leerzeichen_weg(self):
        assert normalize("Hallo  Welt\n") == "hallowelt"

    def test_zeilenenden_bindestrich(self):
        assert normalize("Salz-\nburg") == "salzburg"

    def test_bindestrich_in_woertern_bleibt(self):
        assert normalize("Wochen-Bericht") == "wochen-bericht"

    def test_markdown_heading(self):
        assert normalize("# Einleitung") == "einleitung"
        assert normalize("## Der Weltkrieg") == "derweltkrieg"

    def test_leer(self):
        assert normalize("") == ""
        assert normalize(None) == ""

    def test_gross_kleinschreibung_egal(self):
        """Versalien-Schriften liefern andere Zeichenkodierungen im
        PDF-Textlayer als die Erkennung -- kein Erkennungsfehler."""
        assert normalize("FRIEDRICH SALZBURG") == normalize("Friedrich Salzburg")
        # ß bleibt ß (lower() statt casefold()), damit STRASSE != Straße
        # weiterhin als Abweichung auffaellt
        assert normalize("Strasse") != normalize("Straße")

    def test_gedankenstrich_wird_vereinheitlicht(self):
        assert normalize("1874 – 1914") == normalize("1874 - 1914")
        assert normalize("Titel — Unterzeile") == "titel-unterzeile"

    def test_zitatzeichen_weg(self):
        assert normalize("„Mein Leben“") == normalize("Mein Leben")
        assert normalize('Er sagte: "Hallo"') == normalize("Er sagte: Hallo")

    def test_schmuckpunkt_weg(self):
        assert normalize("Friedrich Salzburg · Mein Leben") == normalize(
            "FRIEDRICH SALZBURG MEIN LEBEN"
        )

    def test_sperrung_wird_aufgeloest(self):
        assert normalize("G e b u r t s - S c h e i n") == normalize("Geburts-Schein")

    def test_zeilenenden_gedankenstrich_wird_aufgeloest(self):
        # Typografie wird VOR der Zeilenenden-Behandlung vereinheitlicht
        assert normalize("Salz–\nburg") == "salzburg"


class TestSimilarity:
    def test_exakter_treffer(self):
        assert similarity("Hallo Welt", "Jemand sagt Hallo Welt.") == 1.0

    def test_versalien_im_referenztext(self):
        """Der reale Fall aus Dokument 15, bbox 19873/19875."""
        assert (
            similarity(
                "FRIEDRICH SALZBURG MEIN LEBEN IN DRESDEN VOR UND NACH DEM 30. JANUAR 1933",
                "Friedrich Salzburg · Mein Leben in Dresden vor und nach dem 30. Januar 1933",
                spaced=True,
            )
            == 1.0
        )

    def test_gedankenstrich_im_referenztext(self):
        """Der reale Fall aus Dokument 15, bbox 19929."""
        assert similarity("1874 - 1914", "1 8 7 4 – 1 9 1 4", spaced=True) == 1.0

    def test_normalize_spaced_ist_alias(self):
        assert normalize_spaced("S a l z b u r g") == normalize("Salzburg")

    def test_fehlendes_zeichen(self):
        s = similarity("Hal Welt", "Jemand sagt Hallo Welt.")
        assert s is not None and 0.5 < s < 1.0

    def test_vollstaendig_fremd(self):
        s = similarity("vollkommen anderer Satz", "Jemand sagt Hallo Welt.")
        assert s is not None and s < 0.5

    def test_zeilenenden_bindestrich_wird_gefunden(self):
        # Referenz mit Zeilenenden-Bindestrich, Kandidat ohne
        s = similarity(
            "Die Lebenserinnerungen entstanden 1940",
            "Vorspann\nDie Lebenserinnerungen ent-\nstanden 1940 im Exil",
        )
        assert s == 1.0

    def test_sperre_wird_gefunden(self):
        s = similarity(
            "FRIEDRICH SALZBURG",
            "Titel F R I E D R I C H S A L Z B U R G am Ende",
            spaced=True,
        )
        assert s is not None and s > 0.9

    def test_leerer_text(self):
        assert similarity("", "irgendwas") is None

    def test_anker_ausserhalb_des_fensterbereichs(self):
        """Regression: lokaler Versatz laesst den Anker ausserhalb 0..room.

        Der Anker wird aus den Positionen im langen gemeinsamen Block
        gebildet, der zulaessige Bereich allein aus der Gesamtlaengen-
        Differenz. Liegt der Anker tiefer als -10, pruefte die alte
        +/-10-Jitter-Schleife kein einziges Fenster und gab 0.0 zurueck,
        obwohl fast alles uebereinstimmt. Realfall: Seite 20 des PoC-Laufs,
        offset -14 bei room 12.
        """
        body = "Ein gemeinsamer Satz der deutlich laenger ist. " * 25
        reference = body + "Nur die Referenz hat dieses Stueck am Ende. " * 4
        candidate = "Nur der Kandidat hat diesen Kopf. " * 4 + body
        assert len(candidate) <= len(reference)

        s = similarity(candidate, reference)
        assert (
            s is not None and s > 0.7
        ), f"Anker lag ausserhalb des Fensterbereichs, similarity={s}"


class TestAgreement:
    """Symmetrischer Abgleich -- beide Richtungen muessen tragfaehig sein."""

    def test_langer_text_mit_lokalversatz(self):
        """Eine Richtung scheitert an der Laengenschwelle, die andere am Anker.

        Seite 20: LLM-Text 3559, Tesseract-Text 3560 Zeichen bei rund 99 %
        Uebereinstimmung. Vor der Korrektur kam dort 0.0 heraus, weil
        ``similarity()`` in beiden Richtungen ins Leere lief.
        """
        body = "Wortgleich gesetzter gemeinsamer Inhalt. " * 30
        llm = body + "Zusaetzlich hat die Referenz diesen Schluss. " * 3
        tesseract = "Hier fehlt etwas am Kopf, sonst alles gleich. " * 2 + body
        assert len(tesseract) <= len(llm)

        a = agreement(llm, tesseract)
        assert a is not None and a > 0.85

    def test_identische_lange_texte(self):
        text = "Zeile fuer Zeile derselbe Inhalt auf einer Seite. " * 20
        assert agreement(text, text) == 1.0

    def test_vollstaendig_fremd(self):
        a = agreement("Nur Deutschlands Norden ist trocken.", "Kalenderspruch XY")
        assert a is not None and a < 0.5


class TestPlaceholder:
    def test_image(self):
        assert is_placeholder("image")
        assert is_placeholder("image_caption")

    def test_echter_text(self):
        assert not is_placeholder("Rotary Club Dresden")


class TestClassify:
    def test_kategorien(self):
        assert classify("irgendwas", None) == "no_reference"
        assert classify("image", 0.1) == "placeholder"
        assert classify("etwas", 0.98) == "ok"
        assert classify("etwas", 0.85) == "near"
        assert classify("etwas", 0.5) == "suspect"

    def test_platzhalter_auch_ohne_referenz(self):
        """Platzhalter sind kein inhaltlicher Fehler, auch wenn kein
        Textlayer darunter liegt."""
        assert classify("image", None) == "placeholder"
        assert classify("image_caption", None) == "placeholder"
