"""Unit-Tests fuer clean_text -- laufen ohne DB, ohne Tesseract und ohne PDF."""

import re

from scripts.poc_textverify.clean_text import (
    collect_page,
    ink_rect,
    map_llm_words,
    normalize_word,
    process_page,
    render_index,
    render_page_html,
    split_words,
)


def word(text, box):
    return {"text": text, "box": box, "conf": 0.9}


def meta(**kw) -> dict:
    base = {
        "document_page_id": 14,
        "document_id": 2,
        "page_size": [1600, 2304],
        "bboxes": [],
    }
    base.update(kw)
    return base


class TestNormalize:
    def test_nur_buchstaben_und_ziffern(self):
        assert normalize_word("CLUB-DRESD") == "clubdresd"
        assert normalize_word("28.9.28.") == "28928"

    def test_gross_klein_und_satzzeichen_egal(self):
        assert normalize_word("Club·Dresden") == normalize_word("club dresden")

    def test_leer(self):
        assert normalize_word(None) == ""
        assert normalize_word("") == ""

    def test_splitleertext(self):
        assert split_words("  ROTARY   CLUB \n DRESDEN ") == [
            "ROTARY",
            "CLUB",
            "DRESDEN",
        ]
        assert split_words("") == []
        assert split_words(None) == []


class TestMapLlmWords:
    def test_einfacher_fall(self):
        words = [word("ROTARY", [0, 0, 10, 5]), word("CLUB", [12, 0, 22, 5])]
        labels, extras = map_llm_words("ROTARY CLUB", words)
        assert labels == ["ROTARY", "CLUB"]
        assert extras == []

    def test_satzzeichen_stehen_nicht_im_weg(self):
        """``CLUB-DRESDEN`` gegen ``CLUB-DRESD`` + ``EN``: zwei Wortfaelle
        gegen drei -- das letzte Tesseract-Wort bleibt ohne LLM-Lesung, aber
        das Paar, das zusammengehoert, wird trotzdem zugeordnet."""
        words = [
            word("ROTARY", [0, 0, 10, 5]),
            word("CLUB-DRESD", [12, 0, 40, 5]),
            word("EN", [42, 0, 50, 5]),
        ]
        labels, extras = map_llm_words("ROTARY CLUB-DRESDEN", words)
        assert labels == ["ROTARY", "CLUB-DRESDEN", None]
        assert extras == []

    def test_markdown_praefixe_werden_weggezogen(self):
        assert split_words("# Titel") == ["Titel"]
        assert split_words("# ROTARY CLUB") == ["ROTARY", "CLUB"]

    def test_llm_wort_ohne_box_landet_in_extras(self):
        words = [word("ein", [0, 0, 5, 5])]
        labels, extras = map_llm_words("ein Wort fehlt hier", words)
        assert labels == ["ein"]
        assert extras == ["Wort", "fehlt", "hier"]

    def test_ohne_woerter_alles_extras(self):
        labels, extras = map_llm_words("nur LLM", [])
        assert labels == []
        assert extras == ["nur", "LLM"]

    def test_ohne_llm_text_nichts_gesetzt(self):
        labels, extras = map_llm_words("", [word("ROTARY", [0, 0, 10, 5])])
        assert labels == [None]
        assert extras == []


class TestCollectPage:
    def test_leere_seite(self):
        page = collect_page(meta())
        assert page["spans"] == []
        assert page["stats"]["n_spans"] == 0

    def test_uberlappende_boxen_zaehlen_nur_einmal(self):
        """Dasselbe Wort in zwei BBoxen -- die Schicht darf es nicht doppelt legen."""
        shared = word("ROTARY", [10, 20, 60, 40])
        page = collect_page(
            meta(
                bboxes=[
                    {
                        "bbox_id": 1,
                        "bbox_px_page": [8, 18, 70, 44],
                        "llm_text": "ROTARY",
                        "words": [shared],
                    },
                    {
                        "bbox_id": 2,
                        "bbox_px_page": [8, 18, 70, 44],
                        "llm_text": "ROTARY",
                        "words": [shared],
                    },
                ]
            )
        )
        assert page["stats"]["n_spans"] == 1

    def test_platzhalter_werden_uebersprungen(self):
        page = collect_page(
            meta(
                bboxes=[
                    {
                        "bbox_id": 1,
                        "category": "placeholder",
                        "llm_text": "[Bild]",
                        "bbox_px_page": [0, 0, 10, 10],
                        "words": [],
                    }
                ]
            )
        )
        assert page["spans"] == []
        assert page["boxes"] == []

    def test_boxtext_ohne_zuordnung_wird_als_block_gezeigt(self):
        """Tesseract fand kein Wort -- sonst waere der LLM-Text unsichtbar."""
        page = collect_page(
            meta(
                bboxes=[
                    {
                        "bbox_id": 1,
                        "bbox_px_page": [0, 0, 100, 30],
                        "llm_text": "Kaum zu zuordnen",
                        "words": [],
                    }
                ]
            )
        )
        assert len(page["block_boxes"]) == 1
        assert page["block_boxes"][0]["text"] == "Kaum zu zuordnen"
        assert page["stats"]["n_labelled"] == 0
        assert page["spans"] == []

    def test_woerter_und_llm_text_landen_in_den_spans(self):
        page = collect_page(
            meta(
                bboxes=[
                    {
                        "bbox_id": 1,
                        "bbox_px_page": [0, 0, 100, 30],
                        "llm_text": "ROTARY CLUB",
                        "words": [
                            word("ROTARY", [1, 2, 3, 4]),
                            word("CLUB", [5, 6, 7, 8]),
                        ],
                    }
                ]
            )
        )
        assert [s["llm"] for s in page["spans"]] == ["ROTARY", "CLUB"]
        assert [s["tess"] for s in page["spans"]] == ["ROTARY", "CLUB"]
        assert page["stats"]["n_labelled"] == 2


class TestInkRect:
    def _image(self, size=(100, 100), fill=255):
        from PIL import Image

        return Image.new("L", size, fill)

    def test_strichbereich_trifft_den_buchstaben(self):
        img = self._image()
        # Strich: schwarzes Rechteck wie ein gesetztes Wort.
        for x in range(10, 40):
            for y in range(20, 30):
                img.putpixel((x, y), 0)
        assert ink_rect(img, [8, 18, 44, 34]) == [10, 20, 30, 10]

    def test_einzelpixel_staub_wird_nicht_mitzgezaehlt(self):
        """Ein Staubkorn am Rand der Box darf die Schrift nicht vergroessern."""
        img = self._image()
        for x in range(10, 40):
            for y in range(20, 30):
                img.putpixel((x, y), 0)
        img.putpixel((9, 19), 0)
        img.putpixel((41, 32), 0)
        assert ink_rect(img, [8, 18, 44, 34]) == [10, 20, 30, 10]

    def test_gleichmaessig_grauer_ausschnitt_ist_kein_strich(self):
        img = self._image(fill=200)
        assert ink_rect(img, [8, 18, 44, 34]) is None

    def test_box_ausserhalb_des_bildes_gedaempft(self):
        """Box ueber den Bildrand hinaus wird eingeklemmt, kein Absturz."""
        img = self._image()
        assert ink_rect(img, [90, 90, 400, 400]) is None


class TestRenderPage:
    def _page(self) -> tuple[dict, dict]:
        data = meta(
            bboxes=[
                {
                    "bbox_id": 1,
                    "bbox_px_page": [10, 20, 300, 60],
                    "llm_text": "ROTARY CLUB",
                    "words": [
                        word("ROTARY", [12, 22, 90, 58]),
                        word("CLUB", [100, 22, 180, 58]),
                    ],
                }
            ]
        )
        return data, collect_page(data)

    def test_alle_vom_javascript_benutzten_ids_existieren(self):
        """Ein Tippfehler in ``el("...")`` waere sonst ein toter Regler."""
        _, page = self._page()
        html_text = render_page_html(14, page, image_name="page.jpg")
        used = set(re.findall(r'el\("([a-z]+)"\)', html_text))
        present = set(re.findall(r'id="([a-z]+)"', html_text))
        assert used
        assert used <= present, sorted(used - present)

    def test_woerter_tragen_beide_lesarten_und_koordinaten(self):
        _, page = self._page()
        html_text = render_page_html(14, page, image_name="page.jpg")
        assert 'data-t="ROTARY"' in html_text
        assert 'data-l="ROTARY"' in html_text
        assert 'data-x="12"' in html_text and 'data-y="22"' in html_text

    def test_strichbereich_liegt_im_datensatz(self):
        """Ohne Bild gilt die Wortbox als Strichbereich, mit Bild die Messung."""
        _, page = self._page()
        html_text = render_page_html(14, page, image_name="page.jpg")
        assert 'data-ix="12"' in html_text and 'data-ih="36"' in html_text

    def test_text_wird_escaped(self):
        data = meta(
            bboxes=[
                {
                    "bbox_id": 1,
                    "bbox_px_page": [0, 0, 9, 9],
                    "llm_text": "<script>x</script>",
                    "words": [word("<b>", [0, 0, 8, 8])],
                }
            ]
        )
        html_text = render_page_html(14, collect_page(data), image_name="page.jpg")
        assert "&lt;script&gt;x&lt;/script&gt;" in html_text
        assert "&lt;b&gt;" in html_text
        assert "<script>x" not in html_text

    def test_bild_und_steuerung_stehen_darin(self):
        _, page = self._page()
        html_text = render_page_html(14, page, image_name="page.jpg")
        assert 'src="page.jpg"' in html_text
        assert 'id="fs"' in html_text and 'id="scan"' in html_text
        assert 'data-w="1600"' in html_text

    def test_index_verlinkt_die_seiten(self):
        index = render_index(
            [{"id": 14, "document_id": 2, "n_spans": 10, "n_labelled": 8}]
        )
        assert 'href="14/clean_text.html"' in index
        assert "10 Wortboxen" in index


class TestProcessPage:
    def test_ohne_words_json_nichts(self, tmp_path):
        assert process_page(tmp_path / "14") is None
