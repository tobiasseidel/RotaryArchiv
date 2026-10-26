"""Unit-Tests fuer den Gutachtens-Bogen (PP4-Nachpruefung) -- ohne PDF, ohne DB.

Der Bogen ist ein Messinstrument: er soll frische Boxen zeigen, zwei Urteile
je Zeile abfragen und dabei **nicht** verraten, was die eigene Geometrieregel
uber die Box denkt. Darum geht es in den Tests vor allem.
"""

import json
from pathlib import Path
import re

from PIL import Image

from scripts.poc_textverify import gutachten as gt


def eintrag(page: int, bbox_id: int, *, label: int, delta, i: int = 0) -> dict:
    """Ein Satz aus ``phase3.json``, so wie der Bogen ihn liest."""
    methods = {
        name: {
            "decidable": name == "B" and delta is not None,
            "reason": "",
            "delta": delta if name == "B" else None,
            "best": None,
            "scores": {},
        }
        for name in "ABC"
    }
    return {
        "page": page,
        "bbox_id": bbox_id,
        "label": label,
        "i": i,
        "box_text": "Rotarv Club Dresden",
        "images": {"A": "", "B": f"phase3/img/{page}_{bbox_id}_B_1_cmp.png", "C": ""},
        "unit": {
            "kind": "mismatch",
            "pos": 0,
            "tess": "club",
            "candidate": "clnb",
            "wrong": False,
            "gt_token": "club",
            "skip": False,
            "note": "",
        },
        "methods": methods,
    }


def probe(*, fp: int = 8, tp: int = 4, markiert: float = 0.5) -> list[dict]:
    """Saubere Boxen (label 0) auf Seite 14, Fundboxen (label 1) auf Seite 15."""
    records = [eintrag(14, n, label=0, delta=markiert, i=n) for n in range(1, fp + 1)]
    records += [eintrag(15, 100 + n, label=1, delta=markiert) for n in range(1, tp + 1)]
    return records


def zeilen(html: str) -> list[tuple[str, str, str, str]]:
    return re.findall(
        r"data-nr='(\d+)' data-page='(\d+)' data-bbox='(\d+)' data-label='(\d+)'",
        html,
    )


def roter_rahmen(pfad: Path) -> tuple[int, int, int, int]:
    """Bounding Box der rot markierten Pixel -- der Rahmen muss sitzen."""
    bild = Image.open(pfad).convert("RGB")
    punkte = [
        (x, y)
        for y in range(bild.height)
        for x in range(bild.width)
        if (lambda c: c[0] > 170 and c[1] < 90 and c[2] < 110)(bild.getpixel((x, y)))
    ]
    xs = [p[0] for p in punkte]
    ys = [p[1] for p in punkte]
    return min(xs), min(ys), max(xs), max(ys)


class TestAuswahl:
    def test_gruppiert_nur_markierte_boxen(self):
        records = probe()
        records.append(eintrag(14, 99, label=0, delta=0.0))  # unter der Margin
        groups = gt.box_groups(records, method="B", margin=0.02, label=0)
        assert len(groups) == 8
        assert (14, 99) not in groups

    def test_etikett_trennt_die_pools(self):
        records = probe()
        sauber = gt.box_groups(records, method="B", margin=0.02, label=0)
        fund = gt.box_groups(records, method="B", margin=0.02, label=1)
        assert len(sauber) == 8
        assert len(fund) == 4
        assert not set(sauber) & set(fund)

    def test_distinkte_boxen_und_repraesentant(self):
        # Zwei Einheiten in derselben Box: der Bogen zeigt sie einmal.
        records = [*probe(), eintrag(14, 1, label=0, delta=0.4, i=5)]
        picks = gt.sample_boxes(records, method="B", margin=0.02, label=0, n=8, seed=23)
        key = [(r["page"], r["bbox_id"]) for r in picks]
        assert len(picks) == len(set(key)) == 8
        wiederholung = [r for r in picks if (r["page"], r["bbox_id"]) == (14, 1)]
        assert len(wiederholung) == 1
        assert wiederholung[0]["i"] == 1  # erste Einheit, sortiert nach i

    def test_exclude_haelt_boxen_heraus(self):
        records = probe()
        picks = gt.sample_boxes(
            records,
            method="B",
            margin=0.02,
            label=0,
            n=8,
            seed=23,
            exclude={(14, 1), (14, 2), (14, 3)},
        )
        assert len(picks) == 5
        assert all((r["page"], r["bbox_id"]) != (14, 1) for r in picks)

    def test_gleicher_seed_gibt_gleiche_ziehung(self):
        records = probe()
        erste = gt.sample_boxes(records, method="B", margin=0.02, label=0, n=5, seed=23)
        zweite = gt.sample_boxes(
            records, method="B", margin=0.02, label=0, n=5, seed=23
        )
        assert [(r["page"], r["bbox_id"]) for r in erste] == [
            (r["page"], r["bbox_id"]) for r in zweite
        ]
        anderer = gt.sample_boxes(
            records, method="B", margin=0.02, label=0, n=5, seed=4
        )
        assert {(r["page"], r["bbox_id"]) for r in anderer} != {
            (r["page"], r["bbox_id"]) for r in erste
        }

    def test_leerer_pool_ist_kein_fehler(self):
        assert gt.sample_boxes([], method="B", margin=0.02, label=0, n=5, seed=1) == []


class TestUebersicht:
    @staticmethod
    def seite(
        tmp_path: Path,
        *,
        box=(200.0, 300.0, 600.0, 360.0),
        ids=(7,),
    ) -> Path:
        """Seitenbild 1000x1400 mit den BBoxen in Seitenkoordinaten."""
        ordner = tmp_path / "14"
        ordner.mkdir()
        Image.new("RGB", (1000, 1400), (250, 250, 250)).save(ordner / "page.jpg")
        (ordner / "words.json").write_text(
            json.dumps(
                {
                    "page_size": [1000, 1400],
                    "bboxes": [
                        {"bbox_id": box_id, "bbox_px_page": list(box)} for box_id in ids
                    ],
                }
            ),
            encoding="utf-8",
        )
        return ordner

    def test_bild_trifft_die_box(self, tmp_path):
        ordner = self.seite(tmp_path)
        name = gt.page_overview(ordner, 7, tmp_path / "aus")
        assert name == "14_7_uebersicht.png"
        bild = Image.open(tmp_path / "aus" / name)
        assert bild.width == gt.UEBERSICHT_BREITE
        assert bild.height == round(1400 * gt.UEBERSICHT_BREITE / 1000)
        scale = gt.UEBERSICHT_BREITE / 1000
        rahmen = roter_rahmen(tmp_path / "aus" / name)
        erwartet = tuple(round(v * scale) for v in (200, 300, 600, 360))
        assert all(abs(a - b) <= 2 for a, b in zip(rahmen, erwartet, strict=True))

    def test_ohne_seitenbild_und_ohne_box_kein_fehler(self, tmp_path):
        assert gt.page_overview(tmp_path / "fehlt", 7, tmp_path / "aus") is None
        ordner = self.seite(tmp_path)
        assert gt.page_overview(ordner, 999, tmp_path / "aus") is None
        (ordner / "page.jpg").unlink()
        assert gt.page_overview(ordner, 7, tmp_path / "aus") is None


class TestBogen:
    @staticmethod
    def bauen(tmp_path: Path, **kw) -> str:
        daten = {
            "records": probe(),
            "method": "B",
            "margin": 0.02,
            "seed": 23,
            "n_fp": 5,
            "n_tp": 3,
            "pages_root": tmp_path,
            "out_dir": tmp_path / "aus",
            "img_prefix": "aus",
            "exclude": set(),
        }
        daten.update(kw)
        return gt.render_review(**daten)

    def test_zwei_urteile_je_zeile(self, tmp_path):
        html = self.bauen(tmp_path)
        assert len(zeilen(html)) == 8
        # je Zeile drei Buttons fuer die Box, drei fuer die GT
        assert html.count("name='b") == 8 * 3
        assert html.count("name='g") == 5 * 3

    def test_gt_frage_nur_bei_etikett_0(self, tmp_path):
        html = self.bauen(tmp_path)
        assert html.count("data-gt='1'") == 5
        assert html.count("data-gt='0'") == 3
        assert html.count("entf&auml;llt (gepflanzter Fehler)") == 3

    def test_zaehlleiste_und_exportknopf(self, tmp_path):
        html = self.bauen(tmp_path)
        assert "id='zaehl'" in html
        assert "id='kopieren'" in html
        assert "JSON.stringify" in html
        # die Gegenrechnung, aus der die echten Funde entstehen
        assert "echte Funde" in html
        assert "tally()" in html

    def test_blind_ohne_messwerte(self, tmp_path):
        # Weder die Boxwerte noch das Ergebnis der Geometrieregel stehen drin.
        html = self.bauen(tmp_path)
        for begriff in ("Randabstand", "Promille", "‰", "Breite", "Hoehe"):
            assert begriff not in html

    def test_uebersicht_wird_verlinkt(self, tmp_path):
        # nur Seite 14 liegt vor, die Fundboxen liegen auf Seite 15 -> leer
        TestUebersicht.seite(tmp_path, box=(10.0, 20.0, 210.0, 60.0), ids=range(1, 9))
        html = self.bauen(tmp_path)
        assert re.search(r"aus/14_\d+_uebersicht\.png", html)
        assert html.count("_uebersicht.png'") == 5  # eine pro sauberer Box
        assert html.count("kein Seitenbild") == 3  # die Fundboxen ohne Seite

    def test_erste_stichprobe_wird_nicht_wiederholt(self, tmp_path):
        # ohne eigenes exclude zieht der Bogen die erste Stichprobe und
        # verwirft deren Boxen -- uebrig bleiben allein die Fundboxen
        html = self.bauen(tmp_path, exclude=None)
        assert len(zeilen(html)) == 3
        assert html.count("data-label='1'") == 3
        assert html.count("name='g") == 0


class TestAufruf:
    def test_cli_schreibt_bogen_bilder(self, tmp_path: Path):
        # mehr saubere Boxen als die erste Stichprobe abdeckt (40 Einheiten),
        # damit fruehes Material uebrig bleibt
        records = probe(fp=60)
        TestUebersicht.seite(tmp_path, ids=range(1, 61))
        json_pfad = tmp_path / "phase3.json"
        json_pfad.write_text(
            json.dumps(
                {"config": {"margin": 0.02}, "records": records}, ensure_ascii=False
            ),
            encoding="utf-8",
        )
        out = tmp_path / "gutachten.html"
        bilder = tmp_path / "bilder"
        code = gt.main(
            [
                "--json",
                str(json_pfad),
                "--fp",
                "3",
                "--tp",
                "2",
                "--out",
                str(out),
                "--bilder",
                str(bilder),
                "--pages",
                str(tmp_path),
            ]
        )
        assert code == 0
        assert out.exists()
        html = out.read_text(encoding="utf-8")
        assert html.count("src='bilder/") == 3  # eine pro sauberer Box
        assert html.count("kein Seitenbild") == 2  # Fundboxen auf Seite 15
        assert bilder.is_dir()
        assert len(list(bilder.glob("*.png"))) == 3

    def test_cli_meldet_fehlendes_json(self, tmp_path: Path, capsys):
        code = gt.main(["--json", str(tmp_path / "fehlt.json")])
        assert code == 1
        assert "fehlt" in capsys.readouterr().out
