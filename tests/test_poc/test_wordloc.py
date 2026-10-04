"""Unit-Tests fuer die Wortlokalisierung -- ohne DB, PDF und Tesseract."""

from typing import ClassVar

import pytest

from scripts.poc_textverify.coords import bbox_to_pixels
from scripts.poc_textverify.wordloc import (
    PageGeometry,
    bbox_on_page,
    join_words,
    overlap_ratio,
    words_in_box,
)


def word(
    text: str,
    box: list[float],
    conf: float = 0.9,
    block: int = 1,
    par: int = 1,
    line: int = 1,
) -> dict:
    return {
        "text": text,
        "conf": conf,
        "box": box,
        "block": block,
        "par": par,
        "line": line,
    }


class TestOverlapRatio:
    def test_identische_box(self):
        assert overlap_ratio([10, 10, 50, 30], [10, 10, 50, 30]) == 1.0

    def test_keine_beruehrung(self):
        assert overlap_ratio([0, 0, 10, 10], [20, 20, 30, 30]) == 0.0

    def test_gleiche_hoehe_aber_groesser(self):
        # kleine Box komplett in der grossen: 100 % der kleineren
        assert overlap_ratio([0, 0, 10, 10], [0, 0, 100, 100]) == 1.0

    def test_halbe_ueberdeckung(self):
        # 10x10-Box, zur Haelfte ueberlappt -> 0.5 der kleineren Flaeche
        assert overlap_ratio([0, 0, 10, 10], [5, 0, 15, 10]) == pytest.approx(0.5)

    def test_reihenfolge_egal(self):
        assert overlap_ratio([0, 0, 10, 10], [5, 0, 15, 10]) == overlap_ratio(
            [5, 0, 15, 10], [0, 0, 10, 10]
        )

    def test_vertauschte_ecken(self):
        # x1 > x2 wie in einer Quelldaten-Box
        assert overlap_ratio([10, 10, 0, 0], [0, 0, 10, 10]) == 1.0

    def test_ungueltige_eingabe(self):
        assert overlap_ratio([0, 0, 10, 10], None) == 0.0
        assert overlap_ratio([0, 0, 10], [0, 0, 10, 10]) == 0.0


class TestPageGeometry:
    def test_massstab(self):
        g = PageGeometry(
            page_width=1348, page_height=2000, ocr_width=674, ocr_height=1000
        )
        assert g.scale_x == pytest.approx(2.0)
        assert g.scale_y == pytest.approx(2.0)
        assert g.is_reliable

    def test_aspekt_abweichung(self):
        # 1 % zu breit -> noch toleriert, 5 % -> nicht mehr
        assert PageGeometry(681, 1000, 674, 1000).aspect_deviation == pytest.approx(
            0.01, abs=1e-3
        )
        assert PageGeometry(681, 1000, 674, 1000).is_reliable
        assert not PageGeometry(708, 1000, 674, 1000).is_reliable

    def test_leere_massgabe(self):
        assert not PageGeometry(0, 0, 674, 1000).is_reliable


class TestBboxOnPage:
    def test_umrechnung_llm_raum_in_seitenbild(self):
        # LLM sah 674x1000, Seitenbild ist 1348x2000 (Faktor 2)
        g = PageGeometry(1348, 2000, 674, 1000)
        box_llm = bbox_to_pixels([408, 100, 562, 118], 674, 1000)
        assert bbox_on_page(box_llm, g) == pytest.approx(
            [549.984, 200.0, 757.576, 236.0]
        )

    def test_fehlende_geometrie(self):
        g = PageGeometry(1348, 2000, 674, 1000)
        assert bbox_on_page(None, g) is None
        assert bbox_on_page([1, 2, 3], g) is None

    def test_unzuverlaessige_geometrie(self):
        # Seitenverhaeltnis weicht 20 % ab -> liefer None statt falscher Box
        g = PageGeometry(1600, 1000, 674, 1000)
        assert not g.is_reliable
        assert bbox_on_page([10, 10, 500, 500], g) is None

    def test_wird_auf_seite_gekappt(self):
        g = PageGeometry(674, 1000, 674, 1000)
        # bbox_pixel > 1000 kommt vor (Box ragt ueber den Rand)
        box = bbox_to_pixels([0, 0, 1500, 1500], 674, 1000)
        out = bbox_on_page(box, g)
        assert out[2] <= 674
        assert out[3] <= 1000


class TestWordsInBox:
    words: ClassVar[list[dict]] = [
        word("Erster", [100, 100, 200, 130], line=1),
        word("Zweiter", [210, 100, 300, 130], line=1),
        word("Dritter", [100, 300, 200, 330], line=2),  # andere Zeile
    ]

    def test_nur_worte_in_der_box(self):
        hits = words_in_box(self.words, [90, 90, 310, 140])
        assert [w["text"] for w in hits] == ["Erster", "Zweiter"]

    def test_leserichtung(self):
        # Reihenfolge der Eingabe ist absichtlich "falsch"
        shuffled = [self.words[2], self.words[1], self.words[0]]
        hits = words_in_box(shuffled, [0, 0, 1000, 1000])
        assert [w["text"] for w in hits] == ["Erster", "Zweiter", "Dritter"]

    def test_geneigte_zeile_wird_nicht_umgekehrt(self):
        """Regression: Sortieren nach y dreht geneigte Zeilen um.

        Rechts steht hoeher als links -- nach (y, x) ergaebe das
        "Rechts Mitte Links". Zwei Zeilen, um zu pruefen, dass die
        Gruppierung nicht darueber hinweglaeuft.
        """
        line1 = [
            word("Links", [100, 130, 200, 160], line=1),
            word("Mitte", [210, 118, 290, 148], line=1),
            word("Rechts", [300, 106, 400, 136], line=1),
        ]
        line2 = [
            word("Unten1", [100, 200, 220, 230], line=2),
            word("Unten2", [230, 188, 340, 218], line=2),
        ]
        hits = words_in_box(line1 + line2, [0, 0, 1000, 1000])
        assert [w["text"] for w in hits] == [
            "Links",
            "Mitte",
            "Rechts",
            "Unten1",
            "Unten2",
        ]

    def test_ohne_zeilenangaben_visuell_gruppiert(self):
        """Gleicher Fall ohne block/par/line -> visuelle Zeilenerkennung."""
        plain = [
            {"text": w["text"], "conf": w["conf"], "box": w["box"]}
            for w in [
                word("Links", [100, 130, 200, 160]),
                word("Mitte", [210, 118, 290, 148]),
                word("Rechts", [300, 106, 400, 136]),
                word("Unten1", [100, 200, 220, 230]),
                word("Unten2", [230, 188, 340, 218]),
            ]
        ]
        hits = words_in_box(plain, [0, 0, 1000, 1000])
        assert [w["text"] for w in hits] == [
            "Links",
            "Mitte",
            "Rechts",
            "Unten1",
            "Unten2",
        ]

    def test_wort_nur_zum_teil_in_der_box(self):
        # 30 von 100 px Breite liegen in der Box -> 0.30 < 0.35 -> draussen
        hits = words_in_box(self.words, [170, 95, 400, 140])
        assert "Erster" not in [w["text"] for w in hits]
        assert "Zweiter" in [w["text"] for w in hits]

    def test_leere_box(self):
        assert words_in_box(self.words, None) == []
        assert words_in_box([], [0, 0, 10, 10]) == []


class TestJoinWords:
    def test_verkettung(self):
        ws = [word("Hallo", [0, 0, 1, 1]), word("Welt", [2, 0, 3, 1])]
        assert join_words(ws) == "Hallo Welt"

    def test_leeres_wort_ignoriert(self):
        ws = [word("Hallo", [0, 0, 1, 1]), word("", [2, 0, 3, 1])]
        assert join_words(ws) == "Hallo"
