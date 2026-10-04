"""Unit-Tests fuer verify -- laufen ohne DB und ohne Tesseract."""

import random

from PIL import Image
import pytest

from scripts.poc_textverify.verify import (
    DEFAULT_THRESHOLD,
    dark_pixels,
    glyph_count,
    ink_per_char,
    ink_relative,
    ink_signal,
    is_suspect,
    page_ink_reference,
    plant_error,
    plant_with_fallback,
    rank_boxes,
    score_box,
)

# 10x10 schwarzer Fleck auf weissem Grund
BLACK_BOX = [10, 10, 20, 20]


def _image(size: int = 100) -> Image.Image:
    img = Image.new("L", (size, size), 255)
    for x in range(10, 20):
        for y in range(10, 20):
            img.putpixel((x, y), 0)
    return img


class TestDarkPixels:
    def test_zaehlt_nur_dunkle_pixel(self):
        assert dark_pixels(_image(), BLACK_BOX, padding=0) == 100

    def test_padding_nimmt_weissen_rand_mit(self):
        # 20x20 Ausschnitt, davon 10x10 schwarz
        assert dark_pixels(_image(), BLACK_BOX, padding=5) == 100

    def test_leerer_ausschnitt(self):
        assert dark_pixels(_image(), [200, 200, 300, 300]) is None
        assert dark_pixels(_image(), None) is None

    def test_reihenfolge_der_kanten_egal(self):
        assert dark_pixels(_image(), [20, 20, 10, 10], padding=0) == 100


class TestInk:
    def test_glyphzaehler_ignoriert_leerraum(self):
        assert glyph_count("Hallo  Welt\n") == 9
        assert glyph_count("") == 0
        # Laufweite ist kein zusaetzlicher Glyph
        assert glyph_count("S a l z") == glyph_count("Salz")

    def test_zaehler_fehlt(self):
        assert ink_per_char(None, "abcdefghijkl") is None

    def test_zu_wenig_zeichen_liefert_keinen_wert(self):
        """Ein bis sieben Zeichen sind Rundungsrauschen, kein Signal."""
        assert ink_per_char(100, "abc") is None

    def test_rechnet_dunkle_pixel_je_glyph(self):
        assert ink_per_char(800, "abcdefgh") == 100.0

    def test_seitenbezug_braucht_drei_traegfaehige_boxen(self):
        assert page_ink_reference([]) is None
        few = [{"ink_per_char": 50.0, "glyphs": 30}] * 2
        assert page_ink_reference(few) is None

    def test_median_statt_mittelwert(self):
        """Ein Ausreisser (Fussnoten-Box) darf den Bezug nicht verschieben."""
        boxes = [
            {"ink_per_char": 100.0, "glyphs": 30},
            {"ink_per_char": 101.0, "glyphs": 30},
            {"ink_per_char": 9000.0, "glyphs": 30},
        ]
        assert page_ink_reference(boxes) == 101.0

    def test_kurze_boxen_gehen_nicht_in_den_bezug(self):
        boxes = [
            {"ink_per_char": 100.0, "glyphs": 30},
            {"ink_per_char": 5000.0, "glyphs": 3},
            {"ink_per_char": 101.0, "glyphs": 30},
            {"ink_per_char": 102.0, "glyphs": 30},
        ]
        assert page_ink_reference(boxes) == 101.0

    def test_relative_tinte(self):
        assert ink_relative(10.0, 5.0) == 2.0
        assert ink_relative(None, 5.0) is None
        assert ink_relative(10.0, None) is None
        assert ink_relative(10.0, 0) is None

    def test_tintensignal_ist_zweiseitig(self):
        assert ink_signal(1.0) == 0.0
        # viermal so viel Tinte -> volles Signal
        assert ink_signal(4.0) == 1.0
        # ein Viertel (Zeichen erfunden) -> ebenso volles Signal
        assert ink_signal(0.25) == 1.0
        # dazwischen linear auf der Log-Skala
        assert 0.0 < ink_signal(2.0) < 1.0
        assert ink_signal(None) is None


class TestScoreBox:
    def test_ohne_tesseract_wort_nicht_beurteilbar(self):
        """Kein unabhaengiges Gegenlesen -> kein Score, und erst recht
        kein Fehlalarm."""
        v = score_box("beliebiger Text", "", [])
        assert v["decidable"] is False
        assert v["score"] is None
        assert is_suspect(v) is False

    def test_identische_texte_bewerten_sich_null(self):
        v = score_box("Rotary Club Dresden", "Rotary Club Dresden", [0.95])
        assert v["decidable"] is True
        assert v["score"] == 0.0
        assert is_suspect(v) is False
        assert v["counts"]["match"] == 3

    def test_klare_abweichung_wird_auffaellig(self):
        v = score_box("vollig anderer Inhalt", "Rotary Club Dresden", [0.95])
        assert v["score"] is not None and v["score"] > 0.5
        assert is_suspect(v) is True

    def test_schlechte_tesseract_konfidenz_daempft(self):
        """Ein Widerspruch gegen unsicheres Lesen ist kein Beleg -- der Score
        muss sinken, sonst erzeugt jede schlecht lesbare Box einen
        Fehlalarm."""
        text = "In der Sitzung wurde der Bericht genehmigt"
        tess = "In der Sitzung ward der Bericpt genehmigt"
        stark = score_box(text, tess, [0.95])
        schwach = score_box(text, tess, [0.05])
        assert stark["score"] > schwach["score"]

    def test_gewicht_null_schaltet_komponente_ab(self):
        """Ein kaum abweichender Text liefert einen kleinen Grundscore --
        nur die Tinte darf den Unterschied ausmachen."""
        v0 = score_box(
            "Rotary Clu", "Rotary Club", [0.9], dark=8000, ink_ref=100, ink_weight=0.0
        )
        v1 = score_box(
            "Rotary Clu", "Rotary Club", [0.9], dark=8000, ink_ref=100, ink_weight=0.5
        )
        assert v0["score"] is not None and v1["score"] is not None
        assert v1["score"] > v0["score"]
        assert abs((v1["score"] - v0["score"]) - 0.5) < 1e-6

    def test_tintenabweichung_kommt_obendrauf(self):
        """Die Tinte ist der zweite Zeuge: stimmen die Zeichenzahlen nicht
        mit der Tintemenge ueberein, faellt auch ein stimmendes Alignment
        auf."""
        passend = score_box(
            "abcdefghijklmnop", "Rotary Club", [0.9], dark=1600, ink_ref=100
        )
        zu_viele_zeichen = score_box(
            "abcdefghijklmnop", "Rotary Club", [0.9], dark=160, ink_ref=100
        )
        assert zu_viele_zeichen["score"] > passend["score"]

    def test_glyphzahl_kleiner_8_gibt_kein_tintensignal(self):
        v = score_box("abc", "Rotary Club", [0.9], dark=900, ink_ref=100)
        assert v["ink_per_char"] is None
        assert v["ink_signal"] is None

    def test_schwelle_ist_trennscharf(self):
        v = score_box("vollig anderer Inhalt", "Rotary Club Dresden", [0.95])
        score = v["score"]
        assert score is not None
        assert is_suspect(v, threshold=score + 0.01) is False
        assert is_suspect(v, threshold=score - 0.01) is True
        assert is_suspect(v, threshold=DEFAULT_THRESHOLD) is True


class TestPlantError:
    TEXT = "Rotary Club Dresden"

    def test_drop_word_kuerzt(self):
        out = plant_error(self.TEXT, "drop_word", random.Random(7))
        assert out is not None
        assert len(out.split()) == 2
        assert out != self.TEXT

    def test_dup_word_verlaengert(self):
        out = plant_error(self.TEXT, "dup_word", random.Random(7))
        assert out is not None
        assert len(out.split()) == 4

    def test_dup_word_am_textende_behaelt_leerzeichen(self):
        out = plant_error("nur", "dup_word", random.Random(1))
        assert out == "nur nur"

    def test_transpose_behaelt_laenge_und_zeichen(self):
        out = plant_error(self.TEXT, "transpose", random.Random(7))
        assert out is not None
        assert len(out) == len(self.TEXT)
        assert sorted(out) == sorted(self.TEXT)
        assert out != self.TEXT

    def test_substitute_aendert_genau_ein_zeichen(self):
        out = plant_error(self.TEXT, "substitute", random.Random(7))
        assert out is not None
        assert len(out) == len(self.TEXT)
        assert out != self.TEXT
        assert sum(a != b for a, b in zip(out, self.TEXT, strict=True)) == 1

    def test_zeilenumbruch_ueberlebt_dup(self):
        out = plant_error("Zeile eins\nZeile zwei", "dup_word", random.Random(3))
        assert out is not None
        assert len(out.split()) == 5

    def test_zu_kurz_liefert_keinen_fehler(self):
        assert plant_error("ab", "drop_word", random.Random(1)) is None
        assert plant_error("", "drop_word", random.Random(1)) is None

    def test_deterministisch_mit_festem_seed(self):
        a = plant_error(self.TEXT, "transpose", random.Random(42))
        b = plant_error(self.TEXT, "transpose", random.Random(42))
        assert a == b

    def test_fallback_waehlt_anwendbaren_kind(self):
        out = plant_with_fallback("nur", "drop_word", random.Random(1))
        assert out is not None
        text, kind = out
        assert kind != "drop_word"
        assert text != "nur"

    def test_unbekannter_kind(self):
        with pytest.raises(ValueError, match="Unbekannter Fehlerkind"):
            plant_error(self.TEXT, "quatsch", random.Random(1))


class TestRankBoxes:
    @staticmethod
    def _page(*boxes):
        return {
            "document_page_id": 7,
            "document_id": 2,
            "bboxes": list(boxes),
        }

    def test_sortiert_fallend_und_lasst_undecidable_draussen(self):
        pages = [
            self._page(
                {
                    "bbox_id": 1,
                    "category": "ok",
                    "llm_text": "a",
                    "joined_text": "a",
                    "verify": {"decidable": True, "score": 0.2, "counts": {}},
                },
                {
                    "bbox_id": 2,
                    "category": "ok",
                    "llm_text": "b",
                    "joined_text": "b",
                    "verify": {"decidable": True, "score": 0.9, "counts": {}},
                },
                {
                    "bbox_id": 3,
                    "category": "ok",
                    "llm_text": "",
                    "joined_text": "",
                    "verify": {"decidable": False, "score": None, "counts": {}},
                },
            )
        ]
        rows = rank_boxes(pages, threshold=0.5)
        assert [r["bbox_id"] for r in rows] == [2, 1]
        assert [r["suspect"] for r in rows] == [True, False]

    def test_limit(self):
        pages = [
            self._page(
                *[
                    {
                        "bbox_id": i,
                        "category": "ok",
                        "llm_text": "x",
                        "joined_text": "x",
                        "verify": {"decidable": True, "score": i / 10, "counts": {}},
                    }
                    for i in range(5)
                ]
            )
        ]
        rows = rank_boxes(pages, threshold=0.5, limit=2)
        assert [r["bbox_id"] for r in rows] == [4, 3]
