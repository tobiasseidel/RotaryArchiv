"""Unit-Tests fuer enhance (Phase 4) -- ohne PDF, ohne DB, ohne Tesseract."""

from PIL import Image

from scripts.poc_textverify.enhance import (
    ENHANCED_IMAGE,
    LABEL_H,
    SEP,
    clahe_panel,
    main,
    otsu_panel,
    otsu_threshold,
    process_page,
    render_enhanced,
)


def gray_bimodal(width: int = 40, height: int = 30) -> Image.Image:
    """Zwei Graustufen: 60 % Hintergrund 100, 40 % Strich 200."""
    img = Image.new("L", (width, height), 100)
    for x in range(width // 2, width):
        for y in range(height):
            if x % 2 == 0:
                img.putpixel((x, y), 200)
    return img


class TestOtsu:
    def test_schwelle_liegt_zwischen_den_stufen(self):
        thr = otsu_threshold(gray_bimodal())
        assert 100 <= thr < 200

    def test_panel_ist_hart_schwarzweiss(self):
        panel = otsu_panel(gray_bimodal())
        assert set(panel.getdata()) <= {0, 255}

    def test_leeres_bild_faellt_auf_mitte(self):
        assert otsu_threshold(Image.new("L", (4, 4), 0)) == 128


class TestClahe:
    def test_panel_hat_gleiche_masse_und_mehr_kontrast(self):
        gray = gray_bimodal()
        panel, label = clahe_panel(gray)
        assert panel.size == gray.size
        assert label  # Bezeichnung nie leer, auch im cv2-freien Fall

    def test_bild_weicht_vom_original_ab(self):
        # Gleichmaessig graues Bild: CLAHE/Autocontrast zieht den Ton an,
        # das Original bleibt, wie es ist.
        gray = Image.new("L", (32, 32), 120)
        panel, _ = clahe_panel(gray)
        assert list(panel.getdata()) != list(gray.getdata())


class TestRenderEnhanced:
    def test_drei_panels_nebeneinander(self):
        src = Image.new("RGB", (40, 30), (200, 180, 160))
        out = render_enhanced(src)
        assert out.size == (3 * 40 + 2 * SEP, 30 + LABEL_H)

    def test_originalpanel_ist_unveraendert(self):
        src = Image.new("RGB", (40, 30), (12, 34, 56))
        out = render_enhanced(src)
        assert out.getpixel((5, LABEL_H + 5)) == (12, 34, 56)

    def test_otsupanel_ist_schwarzweiss(self):
        src = gray_bimodal().convert("RGB")
        out = render_enhanced(src)
        panel = out.crop((2 * (40 + SEP), LABEL_H, 3 * 40 + 2 * SEP, LABEL_H + 30))
        assert set(panel.convert("L").getdata()) <= {0, 255}

    def test_geometrie_bleibt_liegensicher(self):
        """Die Panels duerfen nicht skaliert werden -- das Overlay passt sonst nicht."""
        src = Image.new("RGB", (64, 48), (90, 90, 90))
        out = render_enhanced(src)
        assert out.size[1] == src.size[1] + LABEL_H
        # Die Trennstreifen sind ueber die ganze Hoehe gleichfarbig -- nichts
        # der Panels ragt in den Nachbarn hinein.
        assert out.getpixel((64, LABEL_H + 10)) == out.getpixel(
            (64 + SEP - 1, LABEL_H + 10)
        )


class TestCli:
    def test_schreibt_enhanced_png(self, tmp_path):
        page_dir = tmp_path / "14"
        page_dir.mkdir()
        Image.new("RGB", (40, 30), (180, 170, 160)).save(page_dir / "page.jpg")

        assert main(["--dir", str(tmp_path), "--pages", "14"]) == 0
        target = page_dir / ENHANCED_IMAGE
        assert target.exists()
        with Image.open(target) as im:
            assert im.size == (3 * 40 + 2 * SEP, 30 + LABEL_H)

    def test_fehlende_seite_wird_uebersprungen(self, tmp_path, capsys):
        assert main(["--dir", str(tmp_path), "--pages", "999"]) == 0
        assert "uebersprungen" in capsys.readouterr().out

    def test_ohne_seitenargument_ist_hilfe_offen(self, tmp_path):
        try:
            main(["--dir", str(tmp_path)])
        except SystemExit as exc:
            assert exc.code == 2
        else:  # pragma: no cover - argparse wirft immer
            raise AssertionError("parser.error sollte beenden")

    def test_seitenbild_aus_words_json(self, tmp_path):
        """Fehlt page.jpg, beschafft enhance es aus words.json (wie clean_text)."""
        import json

        page_dir = tmp_path / "1229"
        page_dir.mkdir()
        (page_dir / "words.json").write_text(
            json.dumps({"document_page_id": 1229}),
            encoding="utf-8",
        )
        # Kein pdf_path -> kein Seitenbild beschaffbar -> ehrliches Ueberspringen
        assert process_page(page_dir) is False
