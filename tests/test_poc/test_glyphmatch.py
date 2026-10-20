"""Unit-Tests fuer glyphmatch -- ohne PDF, ohne Tesseract, ohne Daten.

Die Kernfunktionen laufen auf synthetischen Masken (Striche statt Scan).
Nur was wirklich eine Schrift braucht -- Vorlage und Wortabgleich -- ist
davon abhaengig und wird uebersprungen, wenn keine Monospace-Schrift
gefunden wird.
"""

from PIL import Image, ImageDraw
import pytest

from scripts.poc_textverify import glyphmatch as gm

HAS_FONT = gm.render_glyph("m", 24) is not None
needs_font = pytest.mark.skipif(not HAS_FONT, reason="keine Monospace-Schrift")


def block_mask(width: int, height: int, blocks) -> Image.Image:
    """Maske mit Tinte in den x-Bereichen ``[(x0, x1), ...]``."""
    img = Image.new("L", (width, height), 0)
    draw = ImageDraw.Draw(img)
    for x0, x1 in blocks:
        draw.rectangle([x0, 0, x1 - 1, height - 1], fill=255)
    return img


class FakeSource:
    """Vorlagensource ohne Schrift: jedes Zeichen dieselbe kleine Platte."""

    def get(self, ch: str):
        if not ch:
            return None
        img = Image.new("L", (4, 6), 0)
        ImageDraw.Draw(img).rectangle([0, 0, 3, 5], fill=255)
        return img


class TestCells:
    def test_spalten_aus_laeufen(self):
        runs = gm.column_runs(block_mask(30, 8, [(0, 5), (8, 13), (20, 30)]))
        assert runs == [(0, 5), (8, 13), (20, 30)]

    def test_staub_ist_keine_schrift(self):
        """Ein Lauf von zwei Pixeln liegt unter DUST_WIDTH."""
        runs = gm.column_runs(block_mask(30, 8, [(0, 5), (10, 12)]))
        assert runs == [(0, 5)]

    def test_teilt_in_n_spalten(self):
        parts = gm.cells(block_mask(30, 8, [(0, 30)]), 3)
        assert len(parts) == 3
        assert sum(p.width for p in parts) == 30

    def test_leere_maske(self):
        assert gm.cells(Image.new("L", (0, 8), 0), 3) == []


class TestGlyphCells:
    def test_eine_zelle_je_zeichen(self):
        mask = block_mask(40, 10, [(0, 7), (10, 17), (20, 27), (30, 37)])
        cells = gm.glyph_cells(mask, "CLUB")
        assert cells is not None and len(cells) == 4
        for (x0, x1), block in zip(
            cells, [(0, 7), (10, 17), (20, 27), (30, 37)], strict=True
        ):
            assert x0 <= block[0]
            assert x1 >= block[1]

    def test_wortbox_mit_nachbarn(self):
        """Fuenf Laeufe, vier Zeichen: das gleichmaessigste Fenster gewinnt."""
        mask = block_mask(50, 10, [(0, 6), (10, 16), (20, 26), (30, 36), (42, 49)])
        cells = gm.glyph_cells(mask, "CLUB")
        assert cells is not None and len(cells) == 4

    def test_tischlinie_ist_kein_wort(self):
        """Ein einziger Lauf ueber vier Zeichen ist eine Linie, kein Wort."""
        mask = block_mask(40, 10, [(0, 40)])
        assert gm.glyph_cells(mask, "CLUB") is None

    def test_haengende_buchstaben(self):
        """Weniger Laeufe als Zeichen: die Teilung folgt den Startpositionen."""
        mask = block_mask(40, 10, [(0, 14), (20, 34)])
        cells = gm.glyph_cells(mask, "CLUB")
        assert cells is not None and len(cells) == 4
        starts = [x0 for x0, _ in cells]
        assert starts == sorted(starts)
        assert cells[-1][1] <= mask.width

    def test_ueberhaupt_keine_tinte(self):
        assert gm.glyph_cells(Image.new("L", (40, 10), 0), "CLUB") is None
        assert gm.glyph_cells(block_mask(40, 10, [(0, 7)]), "") is None


class TestTextwerkzeuge:
    def test_kernbereich_verwirft_satzzeichen(self):
        assert gm.core_span("Mitgliedern,") == (0, 11)
        assert gm.core_span("28.9.28.") == (0, 7)
        assert gm.core_span("...") is None

    def test_schreibweise_des_drucks_uebernehmen(self):
        assert gm.match_case("mitgliedern", "MITGLIEDERN") == "MITGLIEDERN"
        assert gm.match_case("club", "Club") == "Club"
        # Andere Laenge: das Muster entscheidet als Ganzes.
        assert gm.match_case("club", "CLUBDRESDEN") == "CLUB"

    def test_streitstellen(self):
        assert gm.disagreement_positions("jast", "gast") == [0]
        assert gm.disagreement_positions("club", "club") == []
        # Ungleiche Laenge: an der ersten Abweichung trennen sich die Wege.
        assert gm.disagreement_positions("club", "clubdresden") == [4]

    def test_verwirr_zeichen_nur_an_den_streitstellen(self):
        variants = gm.confusion_variants("kand", [1])
        assert "kond" in variants  # a sieht aus wie o
        # Nur die Streitstelle aendert sich, der Rest bleibt stehen.
        assert all(v[0] == "k" and v[2:] == "nd" for v in variants)

    def test_laengenvariante_rn_m(self):
        variants = gm.confusion_variants("kirn", [2])
        assert "kim" in variants  # rn ist ein Schriftbild, m zwei Zellen
        assert all(v.startswith("ki") for v in variants)

    def test_verwirr_zeichen_ohne_streitstelle(self):
        assert gm.confusion_variants("club", []) == []


class TestTokenBereich:
    def test_ganzes_wort(self):
        assert gm.token_span("Prag.", "prag") == (0, 4)

    def test_token_in_der_mitte(self):
        assert gm.token_span("RC.St.Moritz,", "st") == (3, 5)

    def test_token_hinter_dem_satzzeichen(self):
        assert gm.token_span("E.JAHRGANG", "jahrgang") == (2, 10)
        assert gm.token_span("20.12.1998", "12") == (3, 5)

    def test_gross_kleinschreibung_spaltet_den_bereich_nicht(self):
        assert gm.token_span("E.JAHRGANG", "Jahrgang") == (2, 10)

    def test_fremdes_token_hat_keinen_bereich(self):
        assert gm.token_span("E.JAHRGANG", "nr26") is None
        assert gm.token_span("...", "x") is None
        assert gm.token_span("Prag", "") is None

    def test_aus_zwei_woertern_wird_keiner(self):
        """``Zusammen-`` und ``künfte`` sind getrennte Wortboxen."""
        assert gm.token_span("Zusammen-", "zusammenkünfte") is None


class TestBewertung:
    def test_ueberlappung_identisch(self):
        mask = block_mask(40, 10, [(5, 15), (20, 30)])
        assert gm.overlap_f1(mask, mask) == pytest.approx(1.0)

    def test_ueberlappung_getrennt(self):
        a = block_mask(40, 10, [(0, 10)])
        b = block_mask(40, 10, [(20, 30)])
        assert gm.overlap_f1(a, b) == 0.0

    def test_vorlage_muss_in_die_spalte_passen(self):
        cell = block_mask(8, 10, [(0, 8)])
        small = block_mask(6, 10, [(0, 6)])
        big = block_mask(14, 24, [(0, 14)])
        assert gm._fits(cell, small) is True
        assert gm._fits(cell, big) is False
        assert gm._fits(cell, Image.new("L", (0, 0), 0)) is False

    def test_zu_wenig_gleichwertige_spalten_ist_keine_aussage(self):
        values = [0.9, 0.1, 0.8]
        assert gm._comparable(values, [True, True, True]) == values
        assert gm._comparable(values, [True, False, True]) == [0.9, 0.8]
        # Eine von drei: erklaert den Ausschnitt nicht.
        assert gm._comparable(values, [True, False, False]) is None
        # Ohne Maske zaehlt jede Spalte.
        assert gm._comparable(values, None) == values

    def _vectors(self):
        return {"cab": [0.9, 0.9, 0.1], "aab": [0.2, 0.9, 0.9]}

    def test_lead_rechnet_nur_die_streitstellen(self):
        cells = [block_mask(10, 10, [(0, 10)]) for _ in range(3)]
        lead = gm._lead(
            self._vectors(),
            "cab",
            "aab",
            pattern="aab",
            source=FakeSource(),
            cells=cells,
        )
        # Nur Position 0 streitet: dort liegt cab deutlich vorne.
        assert lead == pytest.approx(0.7)

    def test_lead_ohne_vergleichbare_stelle_schweigt(self):
        """Kein Vergleich -> ``None``, nicht ``0.0``."""
        cells = [block_mask(10, 10, [(0, 10)]) for _ in range(3)]

        class NoSource:
            def get(self, ch):
                return None

        assert (
            gm._lead(
                self._vectors(),
                "cab",
                "aab",
                pattern="aab",
                source=NoSource(),
                cells=cells,
            )
            is None
        )
        assert (
            gm._lead(self._vectors(), "aab", "aab", pattern="aab", source=FakeSource())
            is None
        )

    def test_lead_bei_anderer_laenge_mittelt_uber_die_eigenen_spalten(self):
        vectors = {"clubdres": [0.9] * 8, "club": [0.2] * 4}
        fits = {"clubdres": [True] * 8, "club": [True] * 4}
        lead = gm._lead(
            vectors,
            "clubdres",
            "club",
            pattern="club",
            source=FakeSource(),
            cells=[block_mask(10, 10, [(0, 10)])] * 4,
            fits=fits,
        )
        assert lead == pytest.approx(0.7)

    def test_lead_bei_anderer_laenge_ohne_passende_vorlagen_schweigt(self):
        vectors = {"clubdres": [0.9] * 8, "club": [0.2] * 4}
        fits = {"clubdres": [True] * 8, "club": [False] * 4}
        assert (
            gm._lead(
                vectors,
                "clubdres",
                "club",
                pattern="club",
                source=FakeSource(),
                fits=fits,
            )
            is None
        )

    def test_lead_ohne_maske_gilt_altes_verhalten(self):
        """Die Maske ist optional -- ohne sie entscheidet jeder Wert."""
        vectors = {"clubdres": [0.9] * 8, "club": [0.2] * 4}
        lead = gm._lead(
            vectors, "clubdres", "club", pattern="club", source=FakeSource()
        )
        assert lead == pytest.approx(0.7)


@needs_font
class TestSchrift:
    def test_vorlage_ist_tinte_auf_schwarz(self):
        glyph = gm.render_glyph("L", 24)
        assert glyph is not None
        assert glyph.getbbox() is not None

    def test_schaetzt_schriftgrad_aus_der_strichhoehe(self):
        size = gm.estimate_size("M", 30)
        assert size is not None and 6 <= size <= 200

    @staticmethod
    def printed(text: str, *, size: int = 24) -> tuple[Image.Image, dict]:
        """Ein gedrucktes Wort (dunkle Striche auf weissem Grund) wie im Scan."""
        glyphs = [gm.render_glyph(ch, size) for ch in text]
        pitch = max(g.width for g in glyphs if g) + 2
        width, height = pitch * len(text), size * 2
        laid = gm.layout_text(
            text,
            rect=[0, 0, width, height],
            span=(0, len(text)),
            n_print=len(text),
            size=size,
        )
        image = laid.point(lambda v: 255 - v)
        return image, {"text": text, "box": [0, 0, width, height]}

    def test_richtige_lesart_wird_beibehalten(self):
        image, word = self.printed("CLUB")
        result = gm.match_word(
            image, word, candidates=["CLUB", "CLVB"], size=24, margin=0.02
        )
        assert result["decidable"] is True
        assert result["best"] == "CLUB"
        assert result["flag"] is False

    def test_falsche_lesart_wird_markiert(self):
        image, word = self.printed("CLUB")
        result = gm.match_word(
            image, word, candidates=["CLVB", "CLUB"], size=24, margin=0.02
        )
        assert result["flag"] is True
        assert result["best"] == "CLUB"
        assert result["delta"] is not None and result["delta"] > 0

    def test_andere_laenge_ohne_passende_vorlagen_bleibt_unentschieden(self):
        """Abstention: keine vergleichbare Streitstelle, kein Flag."""
        image, word = self.printed("CLUB")
        result = gm.match_word(
            image, word, candidates=["CLUB", "CLUBXYZW"], size=24, margin=0.02
        )
        assert result["delta"] is None
        assert result["flag"] is False
        assert result["reason"]

    def test_mehrfaechwort_vergleicht_nur_das_token(self):
        """``E.CLUB``: gemessen wird allein der Zeichenbereich von ``club``."""
        image, word = self.printed("E.CLUB")
        part = gm.match_word(
            image,
            word,
            token="club",
            candidates=["clvb", "club"],
            size=24,
            margin=0.02,
        )
        assert part["flag"] is True
        assert part["best"] == "club"
        # Ohne Tokenangabe wachsen die Zellen ueber das ganze Wort.
        whole = gm.match_word(
            image, word, candidates=["clvb", "club"], size=24, margin=0.02
        )
        assert whole["rect"] is not None and part["rect"] != whole["rect"]

    def test_token_den_es_nicht_gibt(self):
        image, word = self.printed("CLUB")
        result = gm.match_word(image, word, token="nr26", candidates=["CLUB"], size=24)
        assert result["reason"] == "Token nicht im Wort"
        assert result["delta"] is None

    def test_ohne_strich_ist_keine_frage(self):
        white = Image.new("L", (60, 40), 255)
        result = gm.match_word(
            white, {"text": "CLUB", "box": [0, 0, 60, 40]}, candidates=["CLUB"]
        )
        assert result["decidable"] is False
        assert result["delta"] is None

    def test_leerer_kandidat(self):
        image, word = self.printed("CLUB")
        assert gm.match_word(image, word, candidates=[])["reason"] == "leerer Kandidat"


@needs_font
class TestSeitenvorlagen:
    @staticmethod
    def words(image_width: int = 260, *, conf: float = 0.95, count: int = 3):
        """Wiederholte Woerter -- genug Belege fuer eine gemittelte Vorlage."""
        out = []
        for i in range(count):
            left = 8 + i * 84
            out.append(
                {
                    "text": "CLUB",
                    "box": [left, 8, left + 70, 44],
                    "conf": conf,
                }
            )
        return out

    @staticmethod
    def page() -> Image.Image:
        img = Image.new("L", (260, 52), 255)
        return img

    def test_stempel_aus_sicheren_woertern(self):
        img = Image.new("L", (260, 52), 255)
        draw = ImageDraw.Draw(img)
        for left in (8, 92, 176):
            for i, ch in enumerate("CLUB"):
                glyph = gm.render_glyph(ch, 24)
                draw.bitmap((left + i * 16, 12), glyph, fill=0)
        samples = gm.page_templates(img, self.words(conf=0.95))
        assert set(samples) == {"C", "L", "U", "B"}
        assert len(samples["C"]) == 3

    def test_schlechte_konfidenz_liefert_keine_vorlage(self):
        img = Image.new("L", (260, 52), 255)
        samples = gm.page_templates(img, self.words(conf=0.5))
        assert samples == {}

    def test_kontaminierte_stempel_werden_verworfen(self):
        """Tischlinie im Ausschnitt: ein Lauf ueber vier Zeichen, kein Wort."""
        img = Image.new("L", (260, 52), 255)
        draw = ImageDraw.Draw(img)
        for left in (8, 92, 176):
            for i, ch in enumerate("CLUB"):
                glyph = gm.render_glyph(ch, 24)
                draw.bitmap((left + i * 16, 12), glyph, fill=0)
            draw.line((left, 30, left + 70, 30), fill=0, width=1)
        assert gm.page_templates(img, self.words()) == {}

    def test_zu_wenige_belege_ergeben_keine_vorlage(self):
        samples = {"C": [(gm.render_glyph("C", 24), 16)]}
        assert gm.template_glyph(samples["C"], 16) is None


class FakeLeer:
    """Vorlagensource ohne Vorlagen -- jedes Zeichen fehlt."""

    @staticmethod
    def get(ch: str):
        return None


class TestVergleichsbild:
    """Das Bild der Sichtpruefung: Umgebung statt Wortinsel, heller Grund."""

    @staticmethod
    def seite() -> tuple[Image.Image, dict]:
        """Weisse Seite, Wort in der Mitte, Nachbarn links und rechts."""
        image = Image.new("L", (300, 60), 255)
        draw = ImageDraw.Draw(image)
        for x in range(10, 60):
            draw.line([(x, 20), (x, 45)], fill=0)
        for x in range(200, 260):
            draw.line([(x, 20), (x, 45)], fill=0)
        laid = gm.layout_text(
            "CLUB", rect=[0, 0, 80, 40], span=(0, 4), n_print=4, size=24
        )
        image.paste(laid.point(lambda value: 255 - value), (110, 10))
        return image, {"text": "CLUB", "box": [110, 10, 190, 50]}

    def test_panels_zeigen_die_umgebung(self):
        """Nicht nur das gemessene Wort: Nachbarn bleiben sichtbar."""
        image, word = self.seite()
        bild = gm.comparison_image(
            image,
            word,
            texts=["CLUB"],
            scores={"CLUB": 0.9},
            source=gm.GlyphSource(size=24),
        )
        assert bild.width > 3 * 80, "Ausschnitt muesste ueber das Wort hinausgehen"

    def test_lesarten_sind_kein_negativ(self):
        """Grund hell, Striche dunkel -- sonst wird's zum Negativ."""
        image, word = self.seite()
        bild = gm.comparison_image(
            image,
            word,
            texts=["CLVB"],
            scores={"CLVB": 0.3},
            source=gm.GlyphSource(size=24),
        )
        panel = bild.crop((bild.width - 120, 0, bild.width, 20)).convert("L")
        werte = sorted(panel.getdata())
        assert werte[len(werte) // 2] > 128, "Grund muss hell sein"

    def test_ohne_vorlage_wird_hingewiesen(self):
        """Zeichen ohne Vorlage erzeugen im Bild eine Lucke -- die steht dabei."""
        assert gm.missing_glyphs("rotarv", FakeLeer()) == "rotav"
        assert gm.missing_glyphs("club", FakeLeer()) == "club"
        assert gm.missing_glyphs("", FakeLeer()) == ""

    def test_vorhandene_zeichen_fehlen_nicht(self):
        assert gm.missing_glyphs("club", gm.GlyphSource(size=24)) == ""

    def test_doppelte_zeichen_stehen_einmal(self):
        assert gm.missing_glyphs("aabb", FakeLeer()) == "ab"

    def test_leerzeichen_zaehlen_nicht(self):
        assert gm.missing_glyphs(" ", FakeLeer()) == ""
