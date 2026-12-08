"""Wort-Geometrie: hOCR-Leserichtung, Zuordnung, Raumwahl, Lauf.

Die ersten beiden Klassen pruefen die reinen Funktionen ohne Datenbank
und ohne Tesseract -- genau die Teile, die in den Messungen die Deckung
bestimmt haben: Leserichtung (Zeilen nach y, Woerter nach x,
Silbentrennung), die SequenceMatcher-Zuordnung in der Richtung von
``clean_text.map_llm_words`` und die Wahl zwischen 0-1000-Raster und
quadratischem Canvas. Die Lauf-Tests ersetzen Bild und hOCR durch feste
Rueckgaben, damit sie ohne PDF und ohne Tesseract laufen.
"""

from typing import ClassVar

from PIL import Image
import pytest
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import sessionmaker

from src.rotary_archiv.core.database import Base
from src.rotary_archiv.core.models import BBox, DocumentPage, Word
from src.rotary_archiv.ocr import word_geometry
from src.rotary_archiv.ocr.word_backfill import backfill
from src.rotary_archiv.ocr.word_geometry import (
    alignierung,
    geometrie,
    parse_hocr,
    reset,
    waehle_raum,
)


@pytest.fixture
def session_factory(tmp_path):
    """Temporaere Datenbank mit dem Modell-Schema; die Live-DB bleibt unberuehrt."""
    engine = create_engine(f"sqlite:///{tmp_path / 'geometrie.db'}")
    Base.metadata.create_all(engine)
    yield sessionmaker(bind=engine)
    engine.dispose()


HOCR = """
<html><body>
<div class='ocr_page' title='bbox 0 0 1000 1500'>
<span class='ocr_line' title='bbox 100 150 520 200; x_size 30; x_descenders 6'>
<span class='ocrx_word' title='bbox 100 150 300 200; x_wconf 96'>Rotary</span>
<span class='ocrx_word' title='bbox 400 150 520 200; x_wconf 95'>Club</span>
</span>
<span class='ocr_line' title='bbox 100 300 350 360; x_size 30'>
<span class='ocrx_word' title='bbox 100 300 350 360; x_wconf 94'>Dresden</span>
</span>
</div></body></html>
"""


@pytest.mark.unit
class TestParseHocr:
    def test_grundform_zeile_und_woerter(self):
        woerter = parse_hocr(HOCR)

        assert [w["text"] for w in woerter] == ["Rotary", "Club", "Dresden"]
        assert [w["conf"] for w in woerter] == [96, 95, 94]
        # x_size steht mit Leerzeichen und ohne "=" im title der Zeile;
        # gespeichert wird der Wert in Pixeln der Eingabe.
        assert [w["size"] for w in woerter] == [30.0, 30.0, 30.0]
        assert woerter[0]["box"] == (100, 150, 300, 200)

    def test_doppelte_anfuehrungszeichen_sind_auch_erlaubt(self):
        hocr = (
            '<span class="ocr_line" title="bbox 10 20 100 40; x_size 22">'
            '<span class="ocrx_word" title="bbox 10 20 100 40; x_wconf 80">'
            "Anfang</span></span>"
        )

        woerter = parse_hocr(hocr)

        assert [w["text"] for w in woerter] == ["Anfang"]
        assert woerter[0]["size"] == 22.0
        assert woerter[0]["conf"] == 80

    def test_leserichtung_geht_nach_y_dann_x(self):
        """Zeilen nach y, Woerter in der Zeile nach x -- nicht Dokumentreihenfolge.

        Die Dokumentreihenfolge im hOCR ist rueckwaerts; nach Boxmitte
        sortiert (die fruehere Fassung) entstunde daraus eine andere
        Lesefolge als die DB-Zeilen -- genau das senkte die Deckung auf
        64,6 %.
        """
        hocr = (
            "<span class='ocr_line' title='bbox 10 300 200 340; x_size 20'>"
            "<span class='ocrx_word' title='bbox 10 300 200 340; x_wconf 90'>zweite</span>"
            "</span>"
            "<span class='ocr_line' title='bbox 10 100 200 140; x_size 20'>"
            "<span class='ocrx_word' title='bbox 150 100 200 140; x_wconf 91'>b</span>"
            "<span class='ocrx_word' title='bbox 10 100 140 140; x_wconf 92'>a</span>"
            "</span>"
        )

        assert [w["text"] for w in parse_hocr(hocr)] == ["a", "b", "zweite"]

    def test_silbentrennung_wird_ueber_den_zeilenumbruch_fusioniert(self):
        hocr = (
            "<span class='ocr_line' title='bbox 10 100 100 140; x_size 20'>"
            "<span class='ocrx_word' title='bbox 10 100 100 140; x_wconf 88'>Ze-</span>"
            "</span>"
            "<span class='ocr_line' title='bbox 10 200 400 240; x_size 20'>"
            "<span class='ocrx_word' title='bbox 10 200 400 240; x_wconf 87'>"
            "menteinspritzungen</span>"
            "</span>"
        )

        woerter = parse_hocr(hocr)

        assert [w["text"] for w in woerter] == ["Zementeinspritzungen"]
        # Die fusionierte Box deckt beide Teile, die Groesse kommt vom
        # ersten Teil, die Konfidenz ist der niedrigere Wert.
        assert woerter[0]["box"] == (10, 100, 400, 240)
        assert woerter[0]["conf"] == 87
        assert woerter[0]["size"] == 20.0

    def test_grossbuchstabe_nach_bindestrich_wird_nicht_fusioniert(self):
        hocr = (
            "<span class='ocr_line' title='bbox 10 100 100 140; x_size 20'>"
            "<span class='ocrx_word' title='bbox 10 100 100 140; x_wconf 88'>Club-</span>"
            "</span>"
            "<span class='ocr_line' title='bbox 10 200 400 240; x_size 20'>"
            "<span class='ocrx_word' title='bbox 10 200 400 240; x_wconf 87'>Dresden</span>"
            "</span>"
        )

        assert [w["text"] for w in parse_hocr(hocr)] == ["Club-", "Dresden"]

    def test_wohne_zeile_wird_trotzdem_gelesen(self):
        hocr = "<span class='ocrx_word' title='bbox 5 5 60 30; x_wconf 70'>Los</span>"

        assert [w["text"] for w in parse_hocr(hocr)] == ["Los"]

    def test_fehlende_konfidenz_und_groesse_sind_none(self):
        hocr = (
            "<span class='ocr_line' title='bbox 10 100 100 140'>"
            "<span class='ocrx_word' title='bbox 10 100 100 140'>ohne</span>"
            "</span>"
        )

        woerter = parse_hocr(hocr)

        assert woerter[0]["conf"] is None
        assert woerter[0]["size"] is None


@pytest.mark.unit
class TestAlignierung:
    def test_identische_listen_vollstaendig_gepaart(self):
        treffer, paarung = alignierung(["a", "b", "c"], ["a", "b", "c"])

        assert treffer == 3
        assert paarung == {0: 0, 1: 1, 2: 2}

    def test_geloeschtes_db_wort_bekommt_keine_fremde_box(self):
        """delete/insert lassen das Wort ohne Geometrie statt es zu verpaaren."""
        treffer, paarung = alignierung(["a", "b", "c"], ["a", "c"])

        assert treffer == 2
        assert paarung == {0: 0, 2: 1}

        treffer, paarung = alignierung(["a"], ["x", "a"])

        assert treffer == 1
        assert paarung == {0: 1}

    def test_ocr_fehler_wird_als_replace_gepaart(self):
        """Ein falsch gelesenes Wort steht am richtigen Platz -- die Position
        des DB-Wortes ist die brauchbare, nicht der Fehlschlag."""
        treffer, paarung = alignierung(["telephon"], ["telephown"])

        assert treffer == 1
        assert paarung == {0: 0}

    def test_leere_listen(self):
        assert alignierung([], ["a"]) == (0, {})
        assert alignierung(["a"], []) == (0, {})
        assert alignierung([], []) == (0, {})


@pytest.mark.unit
class TestRaumwahl:
    """0-1000-Raster oder quadratischer Canvas -- der Score entscheidet."""

    NORM_WOERTER: ClassVar[list[dict]] = [
        {"box": (100, 150, 300, 200), "text": "Rotary", "conf": 96, "size": 30.0},
        {"box": (400, 150, 520, 200), "text": "Club", "conf": 95, "size": 30.0},
        {"box": (100, 300, 350, 360), "text": "Dresden", "conf": 94, "size": 30.0},
    ]

    def test_normalseite_behaelt_normatraster(self):
        # Bild 1000x1500; das Normatraster deckt alle drei Woerter, der
        # Canvas verschiebt die Kasten zu weit nach links und oben.
        kasten = [
            (11, [100, 100, 500, 300], [(1, "rotary"), (2, "club"), (3, "dresden")])
        ]

        raum, treffer, db_ges, updates = waehle_raum(
            kasten, self.NORM_WOERTER, 1000, 1500
        )

        assert raum == (1000, 1000)
        assert (treffer, db_ges) == (3, 3)
        assert len(updates) == 3

    def test_ueberlaufseite_waehlt_den_canvas(self):
        """Seite 16 des Bestands: Koordinaten bis 2280 bei 1600x2304.

        Im Normatraster faellt der Kasten komplett aus dem Bild, im
        quadratischen Canvas der Seitenhoehe liegt er wieder darin.
        """
        kasten = [(11, [1000, 1000, 1800, 1800], [(7, "heft")])]
        woerter = [
            {"box": (700, 1100, 800, 1190), "text": "Heft", "conf": 88, "size": 30.0}
        ]

        raum, treffer, db_ges, updates = waehle_raum(kasten, woerter, 800, 1200)

        assert raum == (1200, 1200)
        assert (treffer, db_ges) == (1, 1)
        # Zielwerte im 0-1000-Raster, Schriftgroesse in Punkten
        # (30 px bei 200 dpi = 10.8 pt).
        assert updates[0]["vid"] == 7
        assert updates[0]["x1"] == 875  # 700 / 800 * 1000
        assert updates[0]["y1"] == 917  # 1100 / 1200 * 1000
        assert updates[0]["x2"] == 1000
        assert updates[0]["y2"] == 992
        assert updates[0]["font_size"] == 10.8
        assert updates[0]["tess_conf"] == 88

    def test_seite_ohne_db_woerter_faellt_auf_normatraster(self):
        raum, treffer, db_ges, updates = waehle_raum(
            [(11, [100, 100, 500, 300], [])], self.NORM_WOERTER, 1000, 1500
        )

        assert raum == (1000, 1000)
        assert (treffer, db_ges, updates) == (0, 0, [])


def _seite_anlegen(session_factory, *boxen):
    """Seite(n) mit Boxen anlegen und Wortzeilen wie im Betrieb aufbauen."""
    with session_factory() as session:
        seiten = {b[2] for b in boxen}
        for page_id in sorted(seiten):
            session.add(
                DocumentPage(
                    id=page_id, document_id=1, page_number=page_id, file_type="pdf"
                )
            )
        for bbox_id, text, page_id in boxen:
            session.add(
                BBox(
                    id=bbox_id,
                    box_type="ocr",
                    text=text,
                    page_id=page_id,
                    bbox_pixel=[100, 100, 500, 300],
                )
            )
        session.commit()
    backfill(session_factory)


def _wortzeilen(session_factory):
    with session_factory() as session:
        return (
            session.execute(select(Word).order_by(Word.page_id, Word.ord))
            .scalars()
            .all()
        )


def _offene_seiten(session_factory) -> int:
    with session_factory() as session:
        return session.scalar(
            select(func.count(func.distinct(BBox.page_id))).where(
                BBox.words_geometry_at.is_(None)
            )
        )


@pytest.fixture
def lauf(session_factory, monkeypatch):
    """Lauf- Umgebung: Seite mit Wortzeilen, Bild und hOCR fest verdrahtet."""
    _seite_anlegen(session_factory, (11, "Rotary Club Dresden", 1))
    monkeypatch.setattr(
        word_geometry,
        "_lade_bild",
        lambda session, page: Image.new("RGB", (1000, 1500)),
    )
    monkeypatch.setattr(
        word_geometry,
        "_hocr_lauf",
        lambda bild: {"hocr": HOCR, "processing_time_ms": 5, "error": None},
    )
    return session_factory


@pytest.mark.ocr
class TestLauf:
    def test_lauf_schreibt_geometrie_und_marke(self, lauf):
        zaehl = geometrie(lauf)

        assert zaehl["offen"] == 1
        assert zaehl["seiten"] == 1
        assert zaehl["fehler"] == 0
        assert zaehl["woerter_zugeordnet"] == 3
        assert zaehl["treffer"] == 3
        assert zaehl["raum_norm"] == 1
        assert zaehl["raum_canvas"] == 0
        assert zaehl["niedrig"] == 0
        assert zaehl["woerter_gesamt"] == 3
        assert zaehl["ohne_zuordnung"] == 0
        assert zaehl["offen_nachher"] == 0
        assert _offene_seiten(lauf) == 0

        zeilen = _wortzeilen(lauf)
        assert [(z.x1, z.y1, z.x2, z.y2) for z in zeilen] == [
            (100, 100, 300, 133),
            (400, 100, 520, 133),
            (100, 200, 350, 240),
        ]
        assert [z.font_size for z in zeilen] == [10.8, 10.8, 10.8]
        assert [z.tess_conf for z in zeilen] == [96, 95, 94]

    def test_zweiter_lauf_ist_noop(self, lauf):
        geometrie(lauf)
        vorher = [(z.id, z.x1, z.y1, z.x2, z.y2) for z in _wortzeilen(lauf)]

        zaehl = geometrie(lauf)

        assert zaehl["offen"] == 0
        assert zaehl["seiten"] == 0
        assert [(z.id, z.x1, z.y1, z.x2, z.y2) for z in _wortzeilen(lauf)] == vorher

    def test_trockenlauf_schreibt_nichts(self, lauf):
        zaehl = geometrie(lauf, trocken=True)

        assert zaehl["offen"] == 1
        assert zaehl["seiten"] == 0
        assert zaehl["woerter_gesamt"] == 3
        assert zaehl["ohne_zuordnung"] == 0
        assert zaehl["offen_nachher"] == 3
        assert _offene_seiten(lauf) == 1
        assert all(z.x1 is None for z in _wortzeilen(lauf))

    def test_fehlerhafte_seite_bleibt_offen_statt_markiert(self, lauf, monkeypatch):
        """Ein Tesseract-Fehler darf die Seite nicht als erledigt markieren --
        sonst waere der Fehler dauerhaft versteckt."""
        monkeypatch.setattr(
            word_geometry,
            "_hocr_lauf",
            lambda bild: {"hocr": "", "processing_time_ms": 0, "error": "abgestuerzt"},
        )

        zaehl = geometrie(lauf)

        assert zaehl["seiten"] == 0
        assert zaehl["fehler"] == 1
        assert zaehl["offen_nachher"] == 3
        assert _offene_seiten(lauf) == 1
        assert all(z.x1 is None for z in _wortzeilen(lauf))

    def test_abgebrochener_lauf_wird_weitergefuehrt(self, session_factory, monkeypatch):
        _seite_anlegen(
            session_factory, (11, "Rotary Club Dresden", 1), (12, "Dresden", 2)
        )
        monkeypatch.setattr(
            word_geometry,
            "_lade_bild",
            lambda session, page: Image.new("RGB", (1000, 1500)),
        )
        monkeypatch.setattr(
            word_geometry,
            "_hocr_lauf",
            lambda bild: {"hocr": HOCR, "processing_time_ms": 5, "error": None},
        )

        teil = geometrie(session_factory, seiten=1)
        assert teil["offen"] == 2
        assert teil["seiten"] == 1
        assert _offene_seiten(session_factory) == 1

        rest = geometrie(session_factory)

        assert rest["offen"] == 1
        assert rest["seiten"] == 1
        assert _offene_seiten(session_factory) == 0
        # Beide Boxen tragen Geometrie, keine doppelt.
        zeilen = _wortzeilen(session_factory)
        assert len(zeilen) == 4
        assert all(z.x1 is not None for z in zeilen)

    def test_boxen_ohne_woerter_werden_abgehakt_statt_wiederholt(
        self, session_factory, monkeypatch
    ):
        """Leere Boxen duerfen die Seite nicht dauerhaft offen halten."""
        _seite_anlegen(session_factory, (11, None, 1))
        monkeypatch.setattr(
            word_geometry,
            "_lade_bild",
            lambda session, page: Image.new("RGB", (1000, 1500)),
        )
        monkeypatch.setattr(
            word_geometry,
            "_hocr_lauf",
            lambda bild: {"hocr": HOCR, "processing_time_ms": 5, "error": None},
        )

        zaehl = geometrie(session_factory)

        assert zaehl["seiten"] == 1
        assert zaehl["woerter_zugeordnet"] == 0
        assert zaehl["woerter_gesamt"] == 0
        assert _offene_seiten(session_factory) == 0

    def test_seite_mit_offener_box_bleibt_unmarkiert(self, lauf):
        """Eine neue Box ohne Wortzeilen haelt die Seite offen.

        Die Marke heisst "alle Boxen dieser Seite haben ihre Geometrie" --
        wuerde die Seite trotz der offenen Box markiert, kriegten deren
        spaeter eintreffende Wortzeilen nie eine Position.
        """
        with lauf() as session:
            box = session.get(BBox, 11)
            box.words_extracted_at = None  # neu eingetroffen, Backfill lief noch nicht
            session.commit()

        zaehl = geometrie(lauf)

        assert zaehl["seiten"] == 1
        assert zaehl["seiten_offen_geblieben"] == 1
        assert _offene_seiten(lauf) == 1  # Seite bleibt offen
        # Die vorhandenen Wortzeilen kriegen ihre Position trotzdem.
        assert all(z.x1 is not None for z in _wortzeilen(lauf))

    def test_zuruecksetzen_macht_geometrie_weg_und_woerter_stehen(self, lauf):
        geometrie(lauf)

        rueck = reset(lauf)

        assert rueck["woerter"] == 3
        assert rueck["boxen"] == 1
        zeilen = _wortzeilen(lauf)
        assert len(zeilen) == 3
        assert all(
            z.x1 is None and z.font_size is None and z.tess_conf is None for z in zeilen
        )
        assert _offene_seiten(lauf) == 1
