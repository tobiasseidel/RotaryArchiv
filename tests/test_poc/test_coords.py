"""Unit-Tests fuer die Koordinatentransformation -- ohne DB und ohne Tesseract."""

import pytest

from scripts.poc_textverify.coords import bbox_to_pixels, pixels_to_bbox_pixel


class TestBboxToPixels:
    def test_grundfall(self):
        # Seite 8 von Dokument 15: Bild 674x1000, Ueberschrift "Sabine Wenzel"
        assert bbox_to_pixels([408, 100, 562, 118], 674, 1000) == pytest.approx(
            [274.992, 100.0, 378.788, 118.0], abs=1e-6
        )

    def test_identitaet_bei_1000x1000(self):
        # Auf einem 1000x1000-Bild ist das Raster bereits Pixel
        assert bbox_to_pixels([136, 265, 829, 458], 1000, 1000) == [
            136.0,
            265.0,
            829.0,
            458.0,
        ]

    def test_x_wird_verraumt_y_nicht(self):
        # Querformat 1000x724: x bleibt, y wird mit 724/1000 skaliert
        out = bbox_to_pixels([500, 500, 800, 900], 1000, 724)
        assert out[0] == pytest.approx(500)
        assert out[1] == pytest.approx(362)
        assert out[3] == pytest.approx(651.6)

    def test_randwerte_werden_gekappt(self):
        out = bbox_to_pixels([0, 0, 1000, 1000], 694, 1000)
        assert out == [0.0, 0.0, 694.0, 1000.0]

    def test_ueberlauf_wird_gekappt(self):
        # Werte > 1000 kommen vor (Box ragt ueber den Rand)
        out = bbox_to_pixels([136, 265, 1230, 458], 674, 1000)
        assert out[2] == pytest.approx(674.0)
        assert out[3] == pytest.approx(458.0)

    def test_negative_werte(self):
        out = bbox_to_pixels([-50, -50, 500, 500], 674, 1000)
        assert out[0] == 0.0
        assert out[1] == 0.0

    def test_reihenfolge_bleibt_erhalten(self):
        # x1 > x2 wird NICHT sortiert -- crop_bbox_from_image sortiert selbst
        out = bbox_to_pixels([800, 500, 200, 100], 1000, 1000)
        assert out[0] > out[2]
        assert out[1] > out[3]

    def test_falsches_format(self):
        with pytest.raises(ValueError):
            bbox_to_pixels([1, 2, 3], 674, 1000)
        with pytest.raises(ValueError):
            bbox_to_pixels(None, 674, 1000)

    def test_fehlende_bildmasse(self):
        with pytest.raises(ValueError):
            bbox_to_pixels([1, 2, 3, 4], 0, 1000)
        with pytest.raises(ValueError):
            bbox_to_pixels([1, 2, 3, 4], 674, 0)


class TestPixelsToBboxPixel:
    def test_inverse(self):
        raw = [408, 100, 562, 118]
        px = bbox_to_pixels(raw, 674, 1000)
        back = pixels_to_bbox_pixel(px, 674, 1000)
        assert back[0] == pytest.approx(raw[0])
        assert back[2] == pytest.approx(raw[2])
        # y bleibt, weil die Hoehe 1000 ist
        assert back[1] == pytest.approx(raw[1])

    def test_falsches_format(self):
        with pytest.raises(ValueError):
            pixels_to_bbox_pixel([1, 2], 674, 1000)
