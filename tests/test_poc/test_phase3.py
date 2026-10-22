"""Unit-Tests fuer phase3 -- ohne PDF, ohne Tesseract, ohne Daten.

Gemessen wird auf handgebastelten Einheiten, also genau dort, wo die
Regeln wohnen: Wortsuche, Streitregeln, Tintenprobe, Entscheidung und
die Kennzahlen, aus denen spaeter die Abnahme kommt.
"""

from collections import Counter

from PIL import Image, ImageDraw
import pytest

from scripts.poc_textverify import glyphmatch as gm
from scripts.poc_textverify import phase3 as p3
from scripts.poc_textverify.align import EXTRA, MISMATCH, MISSING, AlignedToken
from scripts.poc_textverify.calibrate import Case

HAS_FONT = gm.render_glyph("m", 24) is not None


def zaehler(*tokens: str) -> Counter:
    """Wortzaehler, wie ihn die Streitregeln erwarten."""
    return Counter(tokens)


def fall(**kw) -> Case:
    """Kleiner Bewertungsfall; die Texte sind frei wählbar."""
    base = {
        "page": 14,
        "bbox_id": 1,
        "label": 0,
        "kind": None,
        "discrepancy": 0.0,
        "mean_conf": 0.95,
        "ink_signal": None,
        "llm_text": "",
        "tess_text": "",
        "gt_text": "",
    }
    base.update(kw)
    return Case(**base)


def box_mit(*texts: str, conf: float = 0.95) -> dict:
    """BBox mit Tesserat-Woertern, jede Box auf Platzhalter-Koordinaten."""
    return {
        "words": [
            {"text": text, "conf": conf, "box": [i * 60, 0, i * 60 + 50, 24]}
            for i, text in enumerate(texts)
        ]
    }


def eintrag(
    page: int,
    bbox_id: int,
    *,
    label: int,
    delta,
    kind: str = MISMATCH,
    wrong: bool = False,
    best=None,
    gt_token=None,
    method: str = "B",
) -> dict:
    """Ein Satz aus ``phase3.json``, so wie ihn die Kennzahlen lesen."""
    methods = {}
    for name in "ABC":
        active = name == method
        methods[name] = {
            "decidable": bool(active and delta is not None),
            "reason": "" if active and delta is not None else "unentscheidbar",
            "delta": delta if active else None,
            "best": best if active else None,
            "scores": {},
        }
    return {
        "page": page,
        "bbox_id": bbox_id,
        "label": label,
        "images": {"A": "", "B": "", "C": ""},
        "unit": {
            "kind": kind,
            "pos": 0,
            "tess": "rotary",
            "candidate": "rotarv",
            "wrong": wrong,
            "gt_token": gt_token,
            "skip": False,
            "note": "",
        },
        "methods": methods,
    }


class TestWortsuche:
    def test_eigenes_wort(self):
        words = [{"text": "Prag."}, {"text": "Governor"}]
        assert p3.word_for(words, "prag")["text"] == "Prag."

    def test_token_im_mehrfachwort(self):
        """``st`` steht mitten in ``RC.St.Moritz,`` -- das ist sein Wort."""
        words = [{"text": "RC.St.Moritz,"}, {"text": "KLUB"}]
        assert p3.word_for(words, "st")["text"] == "RC.St.Moritz,"

    def test_eigenes_wort_hat_vorrang(self):
        words = [{"text": "RC.St.Moritz,"}, {"text": "St"}]
        assert p3.word_for(words, "st")["text"] == "St"

    def test_wort_mit_leerraum_traegt_kein_token(self):
        assert p3.word_for([{"text": "CLUB DRESDEN"}], "club") is None

    def test_nichts_gefunden(self):
        assert p3.word_for([{"text": "Prag."}], "dresden") is None


class TestEinheiten:
    def test_gleicher_text_ist_kein_streit(self):
        box = box_mit("ROTARY", "KLUB", "DRESDEN")
        case = fall(
            llm_text="rotary klub dresden",
            tess_text="rotary klub dresden",
            gt_text="rotary klub dresden",
        )
        assert p3.build_units(case, box) == []

    def test_zeichenfehler_wird_zur_einheit(self):
        box = box_mit("ROTARY", "KLUB", "DRESDEN")
        case = fall(
            llm_text="rotarv klub dresden",
            tess_text="rotary klub dresden",
            gt_text="rotary klub dresden",
        )
        units = p3.build_units(case, box)
        assert len(units) == 1
        unit = units[0]
        assert unit["kind"] == MISMATCH
        assert (unit["tess"], unit["candidate"]) == ("rotary", "rotarv")
        assert unit["wrong"] is True
        assert unit["gt_token"] == "rotary"
        assert unit["skip"] is False
        assert unit["word"]["text"] == "ROTARY"

    def test_mehrfachwort_liefert_den_treffer(self):
        """Die Lesart sitzt in einem Teil der Wortbox -- sie wird trotzdem gefunden."""
        box = box_mit("RC.St.Moritz,", "KLUB")
        case = fall(llm_text="ts klub", tess_text="st klub", gt_text="st klub")
        units = p3.build_units(case, box)
        assert [u["kind"] for u in units] == [MISMATCH]
        assert units[0]["wrong"] is True
        assert units[0]["word"]["text"] == "RC.St.Moritz,"

    def test_andere_segmentierung_wird_nicht_gemessen(self):
        box = box_mit("CLUB", "DRESDEN")
        case = fall(
            llm_text="clubdresden", tess_text="club dresden", gt_text="clubdresden"
        )
        units = p3.build_units(case, box)
        laenge = [u for u in units if u["kind"] == MISMATCH]
        assert laenge
        assert all(u["skip"] for u in laenge)
        assert all("andere Segmentierung" in u["note"] for u in laenge)
        assert all(u["word"] is None for u in laenge)

    def test_schreibt_mit_wird_uebersprungen(self):
        box = box_mit("CLUB", "DRESDEN")
        case = fall(
            llm_text="clubdresden", tess_text="club dresden", gt_text="clubdresden"
        )
        units = p3.build_units(case, box)
        notes = [u["note"] for u in units if u["kind"] == MISSING]
        assert notes and all("in einem Wort mit" in n for n in notes)

    def test_duplikat_ist_eine_extra_einheit(self):
        box = box_mit("CLUB")
        case = fall(llm_text="club club", tess_text="club", gt_text="club")
        units = p3.build_units(case, box)
        assert [u["kind"] for u in units] == [EXTRA]
        assert units[0]["wrong"] is True
        assert units[0]["skip"] is False


class TestStreitregeln:
    @staticmethod
    def feld(status, tess=None, llm=None):
        return AlignedToken(status, tess, llm, 0.0)

    @staticmethod
    def note(feld, *, cand, tess, vorher=True, nachher=True):
        return p3.dispute_note(
            feld,
            cand_counts=Counter(cand),
            tess_counts=Counter(tess),
            covered_before=vorher,
            covered_after=nachher,
        )

    def test_laenge_trennt_segmentierungen(self):
        note = self.note(
            self.feld(MISMATCH, "club", "clubdresden"),
            cand=["clubdresden"],
            tess=["club", "dresden"],
        )
        assert "andere Segmentierung" in note

    def test_eine_ziffer_abweichung_ist_ein_streit(self):
        note = self.note(
            self.feld(MISMATCH, "herr", "herrn"),
            cand=["herrn"],
            tess=["herr"],
        )
        assert note == ""

    def test_fehlende_lesart_die_mitgeschrieben_wird(self):
        note = self.note(
            self.feld(MISSING, "dresden", None),
            cand=["clubdresden"],
            tess=["club", "dresden"],
        )
        assert "in einem Wort mit" in note

    def test_fehlende_lesart_an_anderer_stelle(self):
        note = self.note(
            self.feld(MISSING, "club", None),
            cand=["club"],
            tess=["club", "club"],
        )
        assert "an anderer Stelle" in note

    def test_rand_wo_die_kandidatin_aufhoert(self):
        note = self.note(
            self.feld(MISSING, "prag", None),
            cand=["governor"],
            tess=["prag"],
            nachher=False,
        )
        assert "deckt diesen Ausschnitt nicht ab" in note

    def test_luecke_in_der_mitte_bleibt_streit(self):
        note = self.note(
            self.feld(MISSING, "prag", None),
            cand=["governor"],
            tess=["prag"],
        )
        assert note == ""

    def test_duplikat_in_gleicher_zahl_ist_alignmentsrauschen(self):
        note = self.note(
            self.feld(EXTRA, None, "den"),
            cand=["den"],
            tess=["den"],
        )
        assert "gleicher Zahl" in note

    def test_duplikat_in_groesserer_zahl_bleibt_streit(self):
        note = self.note(
            self.feld(EXTRA, None, "club"),
            cand=["club", "club"],
            tess=["club"],
        )
        assert note == ""

    def test_absorbed_verlangt_mehr_als_ein_zeichen(self):
        counts = zaehler("clubdresden")
        assert p3.absorbed("dresden", counts) is True
        assert p3.absorbed("d", counts) is False
        assert p3.absorbed("dresden", zaehler("club")) is False
        # Das Wort selbst zu nennen waere keine Aufspaltung.
        assert p3.absorbed("clubdresden", counts) is False


class TestTintenprobe:
    def test_konfidenz_traegt_die_margin(self):
        """Regression: die Skala steht in words.json auf 0..1, nicht auf 0..100."""
        if not HAS_FONT:
            pytest.skip("keine Monospace-Schrift")
        image = druck("CLUB")
        word = {"text": "CLUB", "box": [0, 0, image.width, image.height], "conf": 0.9}
        result = p3.ink_evidence(image, word, "prag")
        assert result["decidable"] is True
        assert result["delta"] == pytest.approx(0.9)

    def test_volle_konfidenz_wird_nicht_ueber_eins(self):
        if not HAS_FONT:
            pytest.skip("keine Monospace-Schrift")
        image = druck("CLUB")
        word = {"text": "CLUB", "box": [0, 0, image.width, image.height], "conf": 1.7}
        assert p3.ink_evidence(image, word, "prag")["delta"] == 1.0

    def test_tinte_ohne_wortbau_ist_keine_aussage(self):
        """Ein durchgehender Balken ist kein Wort -- auch mit Staub daneben."""
        image = Image.new("L", (100, 40), 255)
        draw = ImageDraw.Draw(image)
        draw.rectangle([30, 5, 70, 35], fill=0)
        # Zwei Pixel breit: der Staub zieht den Strichbereich bis zu sich,
        # bleibt aber unter der Spaltenbreite und traegt kein Wort.
        draw.rectangle([5, 18, 6, 21], fill=0)
        draw.rectangle([93, 18, 94, 21], fill=0)
        result = p3.ink_evidence(
            image, {"text": "CLUB", "box": [0, 0, 100, 40], "conf": 0.9}, "prag"
        )
        assert result["delta"] is None
        assert result["reason"] == "Strich ohne Wortbau"

    def test_weisse_fundstelle_sagt_nichts(self):
        image = Image.new("L", (80, 40), 255)
        result = p3.ink_evidence(
            image, {"text": "CLUB", "box": [0, 0, 80, 40], "conf": 0.9}, "prag"
        )
        assert result["decidable"] is False
        assert result["delta"] is None
        assert result["reason"]


class TestEntscheidung:
    def test_enthaltung_ist_keine_null(self):
        result = p3.abstain("ruhige Stelle")
        assert result["decidable"] is False
        assert result["delta"] is None
        assert result["reason"] == "ruhige Stelle"

    def test_flag_braucht_mehr_als_die_margin(self):
        assert p3.unit_flagged({"delta": None}, 0.02) is False
        assert p3.unit_flagged({}, 0.02) is False
        assert p3.unit_flagged({"delta": 0.0}, 0.02) is False
        assert p3.unit_flagged({"delta": 0.02}, 0.02) is False
        assert p3.unit_flagged({"delta": 0.021}, 0.02) is True


class TestFallmetriken:
    @staticmethod
    def satz():
        """Ein Fehler, den Phase 2 verpasst hat, einer, den beide sehen, ein Fehlalarm."""
        records = [
            eintrag(
                14,
                1,
                label=1,
                delta=0.05,
                kind=MISSING,
                wrong=True,
                best="rotary",
            ),
            eintrag(
                14,
                2,
                label=1,
                delta=0.05,
                wrong=True,
                best="rotary",
                gt_token="rotary",
            ),
            eintrag(14, 3, label=0, delta=0.05, wrong=False),
        ]
        cases = [
            fall(page=14, bbox_id=1, label=1, discrepancy=0.1),
            fall(page=14, bbox_id=2, label=1, discrepancy=0.0),
            fall(page=14, bbox_id=3, label=0, discrepancy=0.0),
        ]
        return records, cases

    def test_boxflag_liest_allein_den_vorsprung(self):
        records, _ = self.satz()
        flags = p3.case_flags(records, method="B", margin=0.02)
        assert set(flags) == {(14, 1), (14, 2), (14, 3)}

        records[0]["methods"]["B"]["delta"] = None
        records[1]["methods"]["B"]["delta"] = 0.01
        flags = p3.case_flags(records, method="B", margin=0.02)
        assert set(flags) == {(14, 3)}

    def test_fallkennzahlen_gerechnet_wie_phase_2(self):
        records, cases = self.satz()
        metrics = p3.case_metrics(
            cases, p3.case_flags(records, method="B", margin=0.02)
        )
        assert (metrics["tp"], metrics["fp"], metrics["fn"]) == (2, 1, 0)
        assert metrics["precision"] == pytest.approx(0.6667, abs=1e-3)
        assert metrics["recall"] == 1.0
        assert metrics["fehlalarm"] == pytest.approx(0.3333, abs=1e-3)

    def test_quotienten_der_abnahme(self):
        records, cases = self.satz()
        tab = p3.cross_tab(records, cases, method="B", margin=0.02)
        assert tab["gepflanzt"] == 2
        assert tab["phase2_gefunden"] == 1
        assert tab["beide"] == 1
        assert tab["nur_phase2"] == 0
        assert tab["nur_variante"] == 1
        assert tab["keins"] == 0
        assert tab["bestaetigung_phase2"] == 1.0
        assert tab["korrigiert"] == 2
        assert tab["korrekturquote"] == 1.0

    def test_korrektur_nur_mit_treffendem_vorschlag(self):
        records, _ = self.satz()
        mismatch = next(r for r in records if r["unit"]["kind"] == MISMATCH)
        assert p3.corrects(mismatch, method="B", margin=0.02) is True
        mismatch["methods"]["B"]["best"] = "rotarv"
        assert p3.corrects(mismatch, method="B", margin=0.02) is False
        mismatch["methods"]["B"]["delta"] = 0.01
        assert p3.corrects(mismatch, method="B", margin=0.02) is False

    def test_einheitenkennzahlen_zaehlen_enthaltungen(self):
        records, _ = self.satz()
        records.append(eintrag(14, 4, label=0, delta=None, wrong=False, method="B"))
        records[3]["methods"]["B"]["reason"] = "keine vergleichbare Streitstelle"
        metrics = p3.unit_metrics(records, method="B", margin=0.02)
        assert metrics["units"] == 4
        assert metrics["decided"] == 3
        assert metrics["u_tp"] == 2
        assert metrics["u_fp"] == 1
        assert metrics["reasons"] == {"keine vergleichbare Streitstelle": 1}


class TestEmpfehlung:
    @staticmethod
    def zeilen():
        return [
            {
                "margin": 0.01,
                "f1": 0.5,
                "precision": 0.4,
                "recall": 0.6,
                "fehlalarm": 0.9,
            },
            {
                "margin": 0.5,
                "f1": 0.4,
                "precision": 0.9,
                "recall": 0.1,
                "fehlalarm": 0.1,
            },
        ]

    def test_bevorzugt_die_stelle_mit_wenig_fehlalarmen(self):
        assert p3.recommend(self.zeilen())["margin"] == 0.5

    def test_ohne_saubere_stelle_und_doch_etwas(self):
        rows = [
            {
                "margin": 0.01,
                "f1": 0.3,
                "precision": 0.2,
                "recall": 0.5,
                "fehlalarm": 0.8,
            }
        ]
        assert p3.recommend(rows)["margin"] == 0.01

    def test_gar_nichts(self):
        assert p3.recommend([]) is None


def druck(text: str, *, size: int = 24) -> Image.Image:
    """Gedrucktes Wort: dunkle Striche auf weissem Grund wie im Scan."""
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
    return laid.point(lambda value: 255 - value)


class TestKontext:
    def test_markiert_das_wort(self):
        out = p3.context_html("der Rotary Club Dresden", "Club")
        assert out == "der Rotary <mark>Club</mark> Dresden"

    def test_sonderzeichen_sind_escaped(self):
        out = p3.context_html("a <b> Club", "Club")
        assert out == "a &lt;b&gt; <mark>Club</mark>"

    def test_ohne_token_ist_nur_text(self):
        assert p3.context_html("Club Dresden", "") == "Club Dresden"

    def test_leerer_boxtext(self):
        assert p3.context_html("", "Club") == "<span class='muted'>leer</span>"

    def test_token_fehlt_im_text(self):
        assert p3.context_html("Club Dresden", "Verein") == "Club Dresden"

    def test_nur_das_erste_vorkommen(self):
        out = p3.context_html("Club und Club", "Club")
        assert out == "<mark>Club</mark> und Club"


def eintrag_mit_bild(page: int, bbox_id: int, *, delta, i: int = 0) -> dict:
    """Ein markierter Satz mit Kontext und Vergleichsbild."""
    rec = eintrag(page, bbox_id, label=0, delta=delta, wrong=False, method="B")
    rec["i"] = i
    rec["box_text"] = f"der Club Dresden {bbox_id} rotarv"
    rec["images"] = {"A": "", "B": f"phase3/img/{page}_{bbox_id}_B_{i}_cmp.png"}
    return rec


class TestStichprobe:
    def test_zieht_nur_markierte(self):
        records = [
            eintrag_mit_bild(14, 1, delta=0.5),
            eintrag_mit_bild(14, 2, delta=None),
        ]
        picks = p3.sample_flagged(records, method="B", margin=0.02, n=10)
        assert [r["bbox_id"] for r in picks] == [1]

    def test_ist_nach_quelle_nachrechenbar(self):
        records = [eintrag_mit_bild(14, n, delta=0.5, i=n) for n in range(20)]
        erste = p3.sample_flagged(records, method="B", margin=0.02, n=5, seed=3)
        zweite = p3.sample_flagged(records, method="B", margin=0.02, n=5, seed=3)
        assert erste == zweite
        assert len(erste) == 5

    def test_andere_quelle_waehlt_anders(self):
        records = [eintrag_mit_bild(14, n, delta=0.5, i=n) for n in range(20)]
        erste = p3.sample_flagged(records, method="B", margin=0.02, n=5, seed=1)
        zweite = p3.sample_flagged(records, method="B", margin=0.02, n=5, seed=2)
        assert [r["bbox_id"] for r in erste] != [r["bbox_id"] for r in zweite]

    def test_mehr_gefordert_als_da_ist(self):
        records = [eintrag_mit_bild(14, 1, delta=0.5)]
        assert len(p3.sample_flagged(records, method="B", margin=0.02, n=50)) == 1

    def test_bericht_zaehlt_mit(self):
        records = [
            eintrag_mit_bild(14, 1, delta=0.5),
            eintrag_mit_bild(15, 2, delta=0.7),
        ]
        out = p3.render_sample(records=records, method="B", margin=0.02, seed=7, n=0)
        assert out.count("data-nr=") == 2
        assert "tally()" in out
        assert "phase3/img/14_1_B_0_cmp.png" in out
        assert "<mark>rotarv</mark>" in out

    def test_bericht_ohne_bild(self):
        rec = eintrag_mit_bild(14, 1, delta=0.5)
        rec["images"] = {"A": "", "B": ""}
        out = p3.render_sample(records=[rec], method="B", margin=0.02, seed=7, n=0)
        assert "kein Bild" in out


class TestGtHinweis:
    def test_mismatch_mit_gt(self):
        unit = {"kind": MISMATCH, "gt_token": "fuer", "wrong": False}
        assert p3.gt_hint(unit) == "fuer"

    def test_mismatch_ohne_zuordnung(self):
        unit = {"kind": MISMATCH, "gt_token": None, "wrong": True}
        assert p3.gt_hint(unit) == "nicht zuordenbar"

    def test_missing_falsch_ist_der_gt_wortlaut(self):
        """Fehlt das Wort wirklich in der Kandidatin, ist die Lesung die GT."""
        unit = {"kind": MISSING, "gt_token": "etc", "wrong": True}
        assert p3.gt_hint(unit) == "etc"

    def test_missing_unbeanstandet_ist_keine_gt(self):
        """Ohne Fehler ist gt_token die Tesserat-Lesung -- nicht die GT."""
        unit = {"kind": MISSING, "gt_token": "42", "wrong": False}
        assert p3.gt_hint(unit) == "nicht in der GT"

    def test_extra_falsch(self):
        unit = {"kind": EXTRA, "gt_token": None, "wrong": True}
        assert p3.gt_hint(unit) == "in der GT nicht vorhanden"

    def test_extra_unbeanstandet(self):
        unit = {"kind": EXTRA, "gt_token": None, "wrong": False}
        assert p3.gt_hint(unit) == "auch in der GT"


class TestBericht:
    """Die Tabelle der markierten Streitstellen sagt Etikett, nicht Wahrheit."""

    @staticmethod
    def bericht() -> str:
        records = [
            eintrag(14, 1, label=0, delta=0.5, wrong=False, best="rotarv"),
            eintrag(14, 2, label=1, delta=0.9, wrong=True, best="rotarv"),
        ]
        cases: list = []
        flags = {m: p3.case_flags(records, method=m, margin=0.02) for m in p3.METHODS}
        summary = {"phase2": p3.case_metrics(cases, flags={})}
        rows: dict[str, list] = {}
        tabs: dict[str, dict] = {}
        for method in p3.METHODS:
            row = p3.case_metrics(cases, flags[method])
            row.update(p3.unit_metrics(records, method=method, margin=0.02))
            row.pop("reasons", None)
            summary[method] = row
            rows[method] = p3.sweep(records, cases, method=method)
            tabs[method] = p3.cross_tab(records, cases, method=method, margin=0.02)
        return p3.render_html(
            config={"beschreibung": "test"},
            summary=summary,
            rows=rows,
            tabs=tabs,
            records=records,
            margin=0.02,
        )

    def test_spalte_heisst_etikett(self):
        out = self.bericht()
        assert "<th>Etikett</th>" in out
        assert "Wahrheit" not in out

    def test_saubere_box_ist_kein_fehler_laut_gt(self):
        """Ein Fehlalarm wird nicht mehr als Wahrheit gefuehrt."""
        assert "kein Fehler (laut GT)" in self.bericht()

    def test_gepflanzter_fehler_steht_dabei(self):
        assert "gepflanzter Fehler" in self.bericht()

    def test_etikett_ist_nicht_wahrheit(self):
        """Der Hinweis auf die fehlbare GT fehlt nicht."""
        out = self.bericht()
        assert "kein Urteil ueber das Papier" in out
        assert "Textlayer" in out
