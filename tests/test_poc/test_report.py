"""Unit-Tests fuer report -- laufen ohne DB, ohne Tesseract und ohne PDF."""

from PIL import Image

from scripts.poc_textverify.report import (
    BBOX_COLOR,
    SUSPECT_COLOR,
    PageArtifacts,
    build_html,
    card_html,
    make_crop,
)


def row(**kw) -> dict:
    """Eine Zeile der Rangliste (verify.json) mit sinnvollen Grundwerten."""
    base = {
        "document_page_id": 14,
        "bbox_id": 1,
        "category": "no_gt",
        "score": 0.62,
        "suspect": True,
        "word_sim": 0.38,
        "char_sim": 0.94,
        "mean_conf": 0.92,
        "ink_rel": 1.78,
        "counts": {"match": 1, "mismatch": 1, "missing": 2, "extra": 0},
        "errors": [
            {"status": "mismatch", "tess": "club", "llm": "clubdresden", "sim": 0.533},
            {"status": "missing", "tess": "dresd", "llm": None, "sim": 0.0},
        ],
        "llm_text": "# ROTARY CLUB-DRESDEN",
        "tess_text": "ROTARY CLUB-DRES D EN",
    }
    base.update(kw)
    return base


class TestMakeCrop:
    def test_schmaler_ausschnitt_wird_vergroessert(self):
        """Ein schmaler Ausschnitt wird auf Anzeigebreite hochskaliert."""
        image = Image.new("RGB", (600, 100), "white")
        crop = make_crop(image, [10, 40, 110, 60], suspect=True)
        assert crop is not None
        assert crop.width > 100

    def test_breiter_ausschnitt_bleibt(self):
        """Breite Ausschnitte werden nicht verkleinert -- das macht der Browser."""
        image = Image.new("RGB", (2000, 100), "white")
        crop = make_crop(image, [10, 20, 1990, 80], suspect=True)
        assert crop is not None
        assert crop.width >= 1900

    def test_rahmenfaerbe_zeichnet_verdaechtig(self):
        image = Image.new("RGB", (400, 100), "white")
        crop = make_crop(image, [10, 30, 200, 70], suspect=True)
        assert crop.getpixel((1, 1)) == SUSPECT_COLOR

    def test_rahmenfaerbe_zeichnet_normal(self):
        image = Image.new("RGB", (400, 100), "white")
        crop = make_crop(image, [10, 30, 200, 70], suspect=False)
        assert crop.getpixel((1, 1)) == BBOX_COLOR

    def test_ohne_box_kein_ausschnitt(self):
        image = Image.new("RGB", (400, 100), "white")
        assert make_crop(image, [], suspect=True) is None
        assert make_crop(image, [1, 2, 3], suspect=True) is None

    def test_box_ausserhalb_bildes(self):
        image = Image.new("RGB", (400, 100), "white")
        assert make_crop(image, [500, 600, 700, 800], suspect=True) is None


class TestCardHtml:
    def test_texte_und_urteil_sind_da(self):
        html_text = card_html(row(), crop_src="report/crops/p14_b1.png", gt_text=None)
        assert "# ROTARY CLUB-DRESDEN" in html_text
        assert "ROTARY CLUB-DRES D EN" in html_text
        assert "kein Ausschnitt" not in html_text
        assert 'value="ok"' in html_text
        assert 'value="fp"' in html_text
        assert 'data-key="14:1"' in html_text

    def test_html_in_texten_wird_escaped(self):
        """Ein LLM-Text mit ``<b>`` darf die Seite nicht zerlegen."""
        html_text = card_html(
            row(llm_text="<script>alert(1)</script>"),
            crop_src=None,
            gt_text=None,
        )
        assert "<script>alert(1)</script>" not in html_text
        assert "&lt;script&gt;" in html_text

    def test_bekannt_korrekte_box_warnt_vor_fehlalarm(self):
        """Bei bestaetigter Ground Truth ist jede Markierung ein Fehlalarm."""
        html_text = card_html(
            row(category="ok_known_correct"),
            crop_src=None,
            gt_text="# ROTARY CLUB-DRESDEN",
        )
        assert "bekannt korrekt" in html_text

    def test_unbestaetigte_box_warnt_nicht(self):
        html_text = card_html(
            row(category="ok_known_correct"),
            crop_src=None,
            gt_text="etwas anderes",
        )
        assert "bekannt korrekt" not in html_text

    def test_fehlerliste_nach_deutsch(self):
        html_text = card_html(row(), crop_src=None, gt_text=None)
        assert "Tesseract liest es, LLM nicht" in html_text
        assert "weichen ab" in html_text

    def test_ohne_ausschnitt_steht_der_grund_darin(self):
        html_text = card_html(
            row(), crop_src=None, gt_text=None, crop_note="keine Pixelkoordinaten"
        )
        assert "keine Pixelkoordinaten" in html_text


class TestBuildHtml:
    def test_seite_ohne_words_json_bekommt_hinweis(self, tmp_path):
        """Fehlt die Seite komplett, bleibt die Karte stehen -- ohne Bild."""
        rows = [row()]
        html_text = build_html(
            rows,
            params={"threshold": 0.05},
            words_dir=tmp_path,
            html_path=tmp_path / "report.html",
        )
        assert "Sichtpruefung Pruefscore" in html_text
        assert "keine Pixelkoordinaten in words.json" in html_text
        assert 'src="report/crops/' not in html_text

    def test_words_json_ohne_pdf_liefert_karte_ohne_bild(self, tmp_path):
        """Fehlt die PDF, bleibt die Karte stehen -- mit Grund statt Bild."""
        page_dir = tmp_path / "14"
        page_dir.mkdir()
        (page_dir / "words.json").write_text(
            '{"pdf_path": "fehlt/ueberhaupt.pdf", "pdf_page": 1,'
            ' "bboxes": [{"bbox_id": 1, "bbox_px_page": [10, 40, 400, 90],'
            ' "gt_text": null}]}',
            encoding="utf-8",
        )
        out = tmp_path / "report.html"
        html_text = build_html(
            [row()], params={"threshold": 0.05}, words_dir=tmp_path, html_path=out
        )
        assert "Sichtpruefung Pruefscore" in html_text
        assert "Seitenbild nicht lesbar" in html_text
        assert 'src="report/crops/' not in html_text
        assert out.parent.exists()

    def test_urteile_zaehlen_im_kopf(self, tmp_path):
        html_text = build_html(
            [row()],
            params={"threshold": 0.05, "ink_weight": 0.0, "trust_weight": 0.0},
            words_dir=tmp_path,
            html_path=tmp_path / "report.html",
        )
        assert "1 Boxen, davon 1 markiert" in html_text
        assert "Schwelle 0.05" in html_text


class TestPageArtifacts:
    def test_bbox_liest_words_json(self, tmp_path):
        page_dir = tmp_path / "14"
        page_dir.mkdir()
        (page_dir / "words.json").write_text(
            '{"bboxes": [{"bbox_id": 7, "gt_text": "ALT"}]}', encoding="utf-8"
        )
        artifacts = PageArtifacts(tmp_path)
        assert artifacts.bbox(14, 7) == {"bbox_id": 7, "gt_text": "ALT"}
        assert artifacts.bbox(14, 8) is None
        assert artifacts.bbox(99, 7) is None

    def test_seitenbild_ohne_words_json(self, tmp_path):
        artifacts = PageArtifacts(tmp_path)
        assert artifacts.words(14) is None
        assert artifacts.image(14) is None
