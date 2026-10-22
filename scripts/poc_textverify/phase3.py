"""Phase 3: bildliche Nachpruefung der auffaelligen Woerter (A, B, C).

Phase 2 sagt, *dass* eine Box auffaellig ist -- welches Wort darin falsch
ist, zeigt das Wortalignment bei Einzelzeichenfehlern nicht (Doku). Hier
wird pro Streitstelle entschieden, welche Lesart die Striche des Scans
erklaert. Drei Varianten laufen parallel, wie in der Doku vorgesehen:

======  ==========================================================
A       Raster: Courier-Glyphe als Vorlage, Schriftgrad aus der
        Strichhoehe des Wortes
B       Dokument: Stempel aus den sicher erkannten Zeichen
        derselben Seite, auf die Zielbreite skaliert
C       Referenz: zweite Tesseract-Lektuere (PSM 6) als
        Mehrheitsvotum ueber die Lesarten
======  ==========================================================

Bewertet werden nur die **Streitstellen**, also die Zeichen, in denen sich
LLM-Lesart und Tesseract-Lesung unterscheiden, plus die Faelle, in denen
ein Token der einen Seite der anderen fehlt. Wert ist der Vorsprung
``delta`` der Herausforderin ueber die zu pruefende Lesart;
``delta > margin`` setzt das Flag. Die Skala von ``delta`` haengt von der
Einheitenart ab, die Regel ist ueberall dieselben:

========================  ==============================================
``mismatch`` (Glyphen)   Vorsprung an den Streitstellen, ueblich 0..0.2
``missing`` (Tintenprobe) Tesseract-Konfidenz des Fundorts, 0..1
``extra`` (Votum)        nur C: 1.0 oder Enthaltung
========================  ==============================================

Caches, alles unter ``data/poc/textverify``::

    <seite>/words.json      erste Lektuere (genau wie run.py)
    phase3/second.json      zweite Lektuere
    phase3/phase3.json      Kennzahlen und Einzelbefunde
    phase3/img/*_cmp.png    Vergleichsbilder der markierten Woerter
    phase3.html             Sichtpruef-Index

Aufruf::

    python -m scripts.poc_textverify.phase3
    python -m scripts.poc_textverify.phase3 --margin 0.02 --rebuild

Wichtigste Ausgabe ist nicht das Flag, sondern die Abnahme: Wie viele der
von Phase 2 gefundenen Fehler bestaetigen A und B, wie viele erkennt A oder
B **zusaetzlich**, wie hoch ist die Fehlalarmquote und wie oft schlaegt die
Variante die richtige Korrektur vor (Doku, Phase-3-Abnahme).
"""

from __future__ import annotations

import argparse
import contextlib
import html
import json
import random
import time
from collections import Counter
from collections.abc import Sequence
from pathlib import Path

from scripts.poc_textverify import glyphmatch as gm
from scripts.poc_textverify.align import (
    EXTRA,
    MATCH,
    MISMATCH,
    MISSING,
    align_tokens,
    tokenize,
)
from scripts.poc_textverify.calibrate import (
    Case,
    build_cases,
    clean_gt_by_page,
    select_gt_pages,
)
from scripts.poc_textverify.clean_text import ink_rect
from scripts.poc_textverify.dataset import BOXES_PATH, OUT_PATH, ROOT
from scripts.poc_textverify.run import (
    PageGroup,
    group_pages,
    load_payload,
    process_page,
)
from scripts.poc_textverify.verify import (
    DEFAULT_INK_WEIGHT,
    DEFAULT_THRESHOLD,
    DEFAULT_TRUST_WEIGHT,
)
from scripts.poc_textverify.wordloc import (
    join_words,
    load_page_image,
    page_words,
    words_in_box,
)

#: Ergebnisverzeichnis des PoC.
OUT_DIR = ROOT / "data" / "poc" / "textverify"

#: Caches und Bericht.
CACHE_DIR = OUT_DIR / "phase3"
SECOND_PATH = CACHE_DIR / "second.json"
IMAGE_DIR = CACHE_DIR / "img"

#: Empfehlung aus Phase 2 -- sie liefert den Vergleichsbogen.
PHASE2 = {"threshold": 0.05, "ink_weight": 0.0, "trust_weight": 0.0}

#: Die drei Varianten.
METHODS = ("A", "B", "C")

#: Deutsch fuer die Anzeige.
NAMES = {"A": "A Raster", "B": "B Dokument", "C": "C Votum"}

#: Margins fuer den Sweep; der volle Steck kommt in phase3.json.
MARGINS = tuple(round(i / 100, 2) for i in range(101))

#: Was die HTML-Ansicht vom Sweep zeigt.
SWEEP_SHOWN = (0.0, 0.01, 0.02, 0.03, 0.04, 0.05, 0.075, 0.1, 0.15, 0.2, 0.3, 0.5, 0.9)

#: Hoechstzahl markierter Woerter mit Vergleichsbild.
MAX_IMAGES = 600

#: Tintenanteil, ab dem ein Ausschnitt ueberhaupt Schrift zeigen kann.
MIN_INK_RATIO = 0.04


# ------------------------------------------------------------------ Caches


class SecondReader:
    """Zweite Tesseract-Lektuere; merkt sich die Sprache, die da ist.

    ``deu_latf`` ist nicht auf jeder Maschine installiert, und der
    vergebliche Versuch kostet pro Seite einen Tesseract-Lauf. Deshalb
    wird die Sprache einmal gesucht und dann festgehalten.
    """

    def __init__(self, *, psm: int = 6) -> None:
        self.psm = psm
        self.language: str | None = None

    def read(self, image) -> tuple[list[dict], str] | None:
        """Zweite Lektuere des Seitenbildes, oder ``None`` ohne Sprache."""
        if self.language is None:
            got = gm.second_reading(image, psm=self.psm)
            if got is None:
                return None
            words, language = got
            self.language = language
            return words, language
        try:
            words = (
                page_words(image, language=self.language, psm=self.psm).get("words")
                or []
            )
        except Exception:  # Sprache nachtraeglich weg, Lesehochlauf stoerbar
            return None
        return (words, self.language) if words else None


def load_second_cache(rebuild: bool) -> dict:
    """Gespeicherte zweite Lektuere, leer wenn ``--rebuild`` oder unlesbar."""
    if rebuild or not SECOND_PATH.exists():
        return {}
    try:
        return json.loads(SECOND_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}


def save_second_cache(cache: dict) -> None:
    """Legt die zweite Lektuere ab -- sie kostet je Seite einen Lauf."""
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    SECOND_PATH.write_text(json.dumps(cache, ensure_ascii=False), encoding="utf-8")


def load_or_process(
    group: PageGroup, *, language: str, psm: int, rebuild: bool
) -> dict:
    """Erste Lektuere einer Seite: aus dem Words-Cache oder frisch gerechnet.

    Identisch zu ``run.py``/``calibrate.py``, nur mit dauerhaftem Cache:
    Tesseract braucht rund fuenf Sekunden je Seite, und die Sortierung der
    Streitstellen wird dafuer mehrfach gebraucht.
    """
    page_dir = OUT_DIR / str(group.document_page_id)
    path = page_dir / "words.json"
    if path.exists() and not rebuild:
        try:
            cached = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            cached = None
        tess = (cached or {}).get("tesseract") or {}
        if cached and tess.get("language") == language and tess.get("psm") == psm:
            return cached

    result = process_page(
        group,
        language=language,
        psm=psm,
        draw_overlay=False,
        threshold=DEFAULT_THRESHOLD,
        ink_weight=DEFAULT_INK_WEIGHT,
        trust_weight=DEFAULT_TRUST_WEIGHT,
    )
    page_dir.mkdir(parents=True, exist_ok=True)
    serial = {k: v for k, v in result.items() if k != "_overlay"}
    path.write_text(json.dumps(serial, ensure_ascii=False, indent=2), encoding="utf-8")
    return serial


# ----------------------------------------------------------------- Einheiten


def word_for(words: Sequence[dict], token: str) -> dict | None:
    """Tesseract-Wort, das dieses Token traegt.

    Oft steht das Token nur in einem Teil der Wortbox (``20`` in
    ``20.12.1998``, ``st`` in ``RC.St.Moritz``). Gemessen wird ohnehin nur
    der Zeichenbereich des Tokens (:func:`glyphmatch.token_span`), deshalb
    darf das Wort hier auch ein Mehrfach-Wort sein -- sonst bliebe genau
    dort jede Streitstelle unentscheidbar. Ein Wort, das den Token allein
    traegt, hat Vorrang vor einem, das ihn nur mitfuehrt.

    Args:
        words: Woerter einer BBox, ``{text, conf, box, ...}``.
        token: das gesuchte Token.
    """
    nested: dict | None = None
    for word in words:
        text = (word.get("text") or "").strip()
        if not text or any(ch.isspace() for ch in text):
            continue
        tokens = tokenize(text, restore_hyphens=True)
        if len(tokens) == 1 and tokens[0] == token:
            return word
        if nested is None and token in tokens:
            nested = word
    return nested


def build_units(case: Case, box: dict) -> list[dict]:
    """Streitstellen einer Box zwischen Tesserat-Lesung und Kandidatin.

    Args:
        case: Bewertungsfall mit ``llm_text``, ``tess_text``, ``gt_text``.
        box: BBox-Ergebnis der ersten Lektuere samt ``words``.

    Returns:
        Je Einheit ``kind`` (``mismatch``/``missing``/``extra``),
        ``tess`` (Lesung), ``candidate`` (zu pruefende Lesart),
        ``wrong`` (ist die Kandidatin hier tatsaechlich falsch?),
        ``gt_token`` (was die Ground Truth an ihrer Stelle hat) und
        ``word`` (Tesseract-Wort fuer die Pixelmessung, sonst ``None``).
        ``wrong`` und ``gt_token`` stammen aus der Ground Truth und
        waeren im Betrieb unbekannt -- hier sind sie das Etikett.
    """
    words = box.get("words") or []
    tess_tokens = tokenize(case.tess_text, restore_hyphens=True)
    cand_tokens = tokenize(case.llm_text)
    gt_tokens = tokenize(case.gt_text)
    gt_counts = Counter(gt_tokens)
    cand_counts = Counter(cand_tokens)
    tess_counts = Counter(tess_tokens)

    # Wohin die Ground Truth die Kandidatin einordnet -- noetig, um zu
    # sagen, ob eine vorgeschlagene Korrektur auch trifft.
    truth: dict[str, str] = {}
    for field in align_tokens(a=gt_tokens, b=cand_tokens).tokens:
        if field.status == MISMATCH and field.llm and field.tess:
            truth.setdefault(field.llm, field.tess)

    units: list[dict] = []
    fields = align_tokens(a=tess_tokens, b=cand_tokens).tokens
    # Deckt die Kandidatin diese Stelle ueberhaupt? Die Tintenprobe will
    # nur dort etwas behaupten, wo die eigene Lesart links und rechts von
    # der Luecke weiterlaeuft -- am Rand, wo sie schlicht frueher aufhoert,
    # sagt "das fehlt" nichts darueber, ob es je dazugehoerte.
    covered_before: list[bool] = []
    seen = False
    for field in fields:
        covered_before.append(seen)
        seen = seen or bool(field.llm)
    covered_after = [False] * len(fields)
    seen = False
    for index in range(len(fields) - 1, -1, -1):
        covered_after[index] = seen
        seen = seen or bool(fields[index].llm)

    for position, field in enumerate(fields):
        if field.status == MATCH:
            continue
        unit: dict = {
            "kind": field.status,
            "pos": position,
            "tess": field.tess,
            "candidate": field.llm,
            "wrong": False,
            "gt_token": None,
            "skip": False,
            "word": None,
            "note": "",
        }
        if field.status == MISMATCH:
            unit["wrong"] = gt_counts[field.llm] == 0
            if unit["wrong"]:
                unit["gt_token"] = truth.get(field.llm) or (
                    field.tess if gt_counts[field.tess] else None
                )
            else:
                # Die Kandidatin stimmt -- Tesseract hat falsch gelesen.
                unit["gt_token"] = field.llm
        elif field.status == MISSING:
            unit["wrong"] = gt_counts[field.tess] > cand_counts[field.tess]
            unit["gt_token"] = field.tess
        else:  # EXTRA
            unit["wrong"] = cand_counts[field.llm] > gt_counts[field.llm]

        token = field.tess if field.status in (MISMATCH, MISSING) else None
        if token:
            # Auch ein Mehrfach-Wort darf tragen (``E.JAHRGANG``,
            # ``RC.St.Moritz``): gemessen wird allein der Zeichenbereich
            # des Tokens. Ohne diesen Rueckfall bliebe genau dort jede
            # Streitstelle unentscheidbar.
            unit["word"] = word_for(words, token)
            if unit["word"] is None:
                unit["note"] = f"kein Tesseract-Wort fuer {token!r}"
        note = dispute_note(
            field,
            cand_counts=cand_counts,
            tess_counts=tess_counts,
            covered_before=covered_before[position],
            covered_after=covered_after[position],
        )
        if note:
            unit["skip"] = True
            unit["note"] = note
            unit["word"] = None
        units.append(unit)
    return units


def dispute_note(
    field,
    *,
    cand_counts: Counter,
    tess_counts: Counter,
    covered_before: bool,
    covered_after: bool,
) -> str:
    """Grund, eine scheinbare Streitstelle gar nicht erst zu messen, oder ``""``.

    Alle drei Varianten sollen dieselbe Frage beantworten: erklaert die
    Kandidatin die Striche an dieser Stelle? Was hier aussieht wie ein
    Unterschied, ist oft keiner -- die Lesarten trennen nur woanders, oder
    die Kandidatin kennt das Wort, nur nicht an dieser Position, oder sie
    deckt den Ausschnitt schlicht nicht ab. Solche Stellen zu bewerten
    muesste eine der beiden Seiten verurteilen, ohne dass ueberhaupt
    gestritten wurde.
    """
    if field.status == MISMATCH:
        # Um mehr als ein Zeichen abweichende Lesarten sind keine
        # Laengenvariante (rn gegen m), sondern eine andere Segmentierung:
        # die eine meint "club", die andere "clubdresden" -- denselben
        # Strichbereich erklaeren sie damit nicht. Wer hier Spalten zaehlt,
        # vergleicht Teil gegen Ganzes, und die kuerzere Lesart gewinnt
        # jedes Mal: weil sie in die schmaleren Zellen paßt, nicht weil sie
        # stimmt.
        if field.tess and field.llm and abs(len(field.llm) - len(field.tess)) > 1:
            return f"Laenge {len(field.llm)} gegen {len(field.tess)} -- andere Segmentierung"
        return ""

    if field.status == MISSING:
        text = field.tess or ""
        if absorbed(text, cand_counts):
            return f"Kandidatin schreibt {text!r} in einem Wort mit"
        if cand_counts[text]:
            return f"Kandidatin kennt {text!r} an anderer Stelle"
        if not (covered_before and covered_after):
            return "Kandidatin deckt diesen Ausschnitt nicht ab"
        return ""

    text = field.llm or ""
    if absorbed(text, tess_counts):
        return f"Tesserat schreibt {text!r} in einem Wort mit"
    if cand_counts[text] <= tess_counts[text]:
        return "Tesserat kennt das Wort in gleicher Zahl"
    return ""


def absorbed(text: str, counts: Counter) -> bool:
    """Ein anderes Token enthaelt den Text -- getrennt geschrieben, aber da."""
    if len(text) < 2:
        return False
    return any(text != token and text in token for token in counts)


# ---------------------------------------------------------------- Varianten


def ink_evidence(image, word: dict, token: str | None) -> dict:
    """Tintenprobe fuer ein Wort, das der Kandidat nicht hat.

    Der Kandidat behauptet, an dieser Stelle stehe nichts. Waere das
    wahr, gaebe es dort weder Striche noch ein Wort mit Schriftkoepfen --
    und genau das wird hier gemessen. Die Konfidenz von Tesseract sagt,
    wie sicher die Fundstelle selbst gelesen ist; sie traegt als
    ``delta`` die Margins, die Strichpruefung ist die Vorbedingung.

    Returns:
        ``delta`` = Konfidenz der Fundstelle (0..1, wie sie in
        ``words.json`` steht), wenn Striche und Schriftkoepfe passen,
        sonst ``None`` (die Einheit faellt fuer jede Margin aus -- kein
        Raten, kein Katalogisieren von Strichmengen).
    """
    out: dict = {
        "decidable": False,
        "reason": "",
        "delta": None,
        "best": None,
        "scores": {},
        "rect": None,
        "size": None,
        "anchor": None,
    }
    rect = ink_rect(image, word.get("box"))
    if rect is None:
        out["reason"] = "kein Strich an der Fundstelle"
        return out
    mask = gm.binarize(image, rect)
    printed = (word.get("text") or "").strip()
    if mask is None or not printed:
        out["reason"] = "Fundstelle leer"
        return out
    ink = sum(mask.histogram()[1:])
    if ink < MIN_INK_RATIO * mask.width * mask.height:
        out["reason"] = "kein nennenswerter Strich"
        return out
    if gm.glyph_cells(mask, printed) is None:
        out["reason"] = "Strich ohne Wortbau"
        return out
    # Konfidenz der Fundstelle liegt in words.json bereits in 0..1
    # (wie ueberall sonst im PoC, s. overlay.py und verify.py) -- hier
    # durch 100 zu teilen, haette die Tintenprobe auf Hoechstens 0.01
    # gedrueckt und damit still auf "nie" gestellt.
    conf = max(0.0, min(1.0, float(word.get("conf") or 0.0)))
    score = round(conf, 4)
    out.update(
        {
            "decidable": True,
            "delta": score,
            "best": token,
            "scores": {token or "": score},
            "rect": list(rect),
        }
    )
    return out


def abstain(reason: str) -> dict:
    """Keine Meinung: an dieser Stelle ist nichts zu entscheiden.

    ``delta=None`` und nicht ``0.0`` -- eine Entscheidung ohne Vorsprung
    darf spaeter keine echte überschreiben.
    """
    return {
        "decidable": False,
        "reason": reason,
        "delta": None,
        "best": None,
        "scores": {},
        "rect": None,
        "size": None,
        "anchor": None,
    }


def run_glyph(image, unit: dict, *, templates: dict | None) -> dict:
    """Variante A oder B fuer eine Einheit.

    Args:
        image: Seitenbild in Graustufen.
        unit: Einheit aus :func:`build_units`.
        templates: Stempel der Seite -> Variante B, ``None`` = Courier (A).
    """
    if unit["kind"] == EXTRA:
        # Nur die Kandidatin kennt das Wort: es gibt keine Tesserat-Lesung,
        # die als Anker dienen koennte, und "steht dort kein Wort?" laesst
        # sich an den Strichen nicht beweisen -- gemessen wird immer nur
        # gegen eine zweite Lesung. Deshalb entscheidet hier allein C.
        return abstain("Tesserat liest dieses Wort nicht")
    if unit.get("skip"):
        return abstain(unit["note"] or "kein Streit")
    word = unit["word"]
    if word is None:
        return abstain(unit["note"] or "kein Tesseract-Wort")
    if unit["kind"] == MISSING:
        return ink_evidence(image, word, unit["tess"])

    candidates: list[str] = []
    for text in (unit["candidate"], unit["tess"]):
        if text and text not in candidates:
            candidates.append(text)
    positions = gm.disagreement_positions(unit["candidate"], unit["tess"] or "")
    for variant in gm.confusion_variants(unit["candidate"], positions):
        if variant not in candidates:
            candidates.append(variant)
    return gm.match_word(
        image,
        word,
        candidates=candidates,
        token=unit["tess"],
        templates=templates,
        margin=0.0,
    )


def c_vote(
    unit: dict,
    *,
    tokens1: Sequence[str],
    tokens2: Sequence[str] | None,
    tokens_cand: Sequence[str],
) -> dict:
    """Variante C: zweite Lektuere als Mehrheitsvotum ueber die Lesarten.

    Kein Schriftbild, nur Text -- sie uebersteht damit Laengenfehler, an
    denen die Glyphenmessung scheitert. Ihr Fehler ist strukturell: beide
    Lektueren lesen dieselbe Strichseite, ein Fehler, den beide machen,
    sieht hier wie Wahrheit aus.

    Returns:
        ``delta`` 1.0 (zweite Lektuere waechst der Tesseract-Lesung zu),
        -1.0 (sie waechst der Kandidatin zu), ``None`` (keine Meinung).
        ``best`` ist die Lesart, die dadurch gewinnt.
    """
    out: dict = {
        "decidable": True,
        "reason": "",
        "delta": None,
        "best": unit["candidate"],
        "scores": {},
        "detail": {},
    }
    if tokens2 is None:
        out["decidable"] = False
        out["reason"] = "keine zweite Lektuere"
        return out

    if unit.get("skip"):
        # Gleicher Wortlaut, nur anders getrennt: die zweite Lesung zaehlt
        # dieselben Woerter -- ueber den Zettel hinweg waere das ein
        # Zufallsergebnis und keine Aussage zu dieser Stelle.
        out["decidable"] = False
        out["reason"] = unit["note"] or "kein Streit"
        return out

    if unit["kind"] == MISMATCH:
        tess, cand = unit["tess"], unit["candidate"]
        n_tess, n_cand = tokens2.count(tess), tokens2.count(cand)
        out["detail"] = {"zweite_lesung": n_tess, "kandidatin": n_cand}
        if n_tess > n_cand:
            out.update(
                delta=1.0, best=tess, reason="zweite Lektuere liest wie Tesserat"
            )
        elif n_cand > n_tess:
            out.update(
                delta=-1.0, best=cand, reason="zweite Lektuere liest wie die Kandidatin"
            )
        else:
            out["reason"] = "zweite Lektuere sagt nichts zu dieser Stelle"
        return out

    if unit["kind"] == MISSING:
        tess = unit["tess"]
        found = tokens2.count(tess)
        out["detail"] = {"zweite_lesung": found}
        if found > 0:
            out.update(
                delta=1.0, best=tess, reason="zweite Lektuere liest das Wort ebenfalls"
            )
        else:
            # Nicht widersprochen, nur nicht mitgelesen: Segmentierung
            # PSM 6 laesst Woerter weg. Kein Fund, aber auch kein Gegenbeleg.
            out["reason"] = "zweite Lektuere liest das Wort nicht mit"
        return out

    cand = unit["candidate"]
    n1 = tokens1.count(cand)
    n2 = tokens2.count(cand)
    nc = tokens_cand.count(cand)
    out["detail"] = {"tesserat": n1, "zweite_lesung": n2, "kandidatin": nc}
    if n1 > 0 and n2 == n1 and nc > n1:
        out.update(
            delta=1.0,
            best=None,
            reason="beide Lektueren lesen das Wort seltener als die Kandidatin",
        )
    elif n2 > n1:
        out.update(
            delta=-1.0, best=cand, reason="zweite Lektuere liest das Wort haeufiger"
        )
    else:
        out["reason"] = "beide Lektueren kennen das Wort nicht"
    return out


# ------------------------------------------------------------------ Kennzahlen


def phase2_flag(case: Case) -> bool:
    """Markiert Phase 2 diese Box? (Empfehlung 0,05 / 0,0 / 0,0)."""
    return (
        case.score(PHASE2["ink_weight"], PHASE2["trust_weight"]) >= PHASE2["threshold"]
    )


def unit_flagged(result: dict, margin: float) -> bool:
    """``delta > margin`` -- die eine Regel fuer alle Einheitenarten."""
    delta = result.get("delta")
    if delta is None:
        return False
    return delta > margin


def case_flags(
    records: Sequence[dict], *, method: str, margin: float
) -> dict[tuple[int, int], bool]:
    """Welche Boxen markiert eine Variante? (Einheit markiert -> Box markiert.)"""
    flags: dict[tuple[int, int], bool] = {}
    for record in records:
        if unit_flagged(record["methods"][method], margin):
            flags[(record["page"], record["bbox_id"])] = True
    return flags


def case_metrics(cases: Sequence[Case], flags: dict[tuple[int, int], bool]) -> dict:
    """Fallkennzahlen, gerechnet wie Phase 2 -- dadurch vergleichbar."""
    tp = fp = fn = tn = 0
    for case in cases:
        flagged = flags.get((case.page, case.bbox_id), False)
        if case.label:
            tp += int(flagged)
            fn += int(not flagged)
        else:
            fp += int(flagged)
            tn += int(not flagged)
    precision = tp / (tp + fp) if tp + fp else 0.0
    recall = tp / (tp + fn) if tp + fn else 0.0
    f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
    return {
        "tp": tp,
        "fp": fp,
        "fn": fn,
        "tn": tn,
        "precision": round(precision, 4),
        "recall": round(recall, 4),
        "f1": round(f1, 4),
        "fehlalarm": round(fp / (tp + fp), 4) if tp + fp else 0.0,
    }


def corrects(record: dict, *, method: str, margin: float) -> bool:
    """Schlaegt die Variante an dieser Stelle die richtige Korrektur vor?

    Fuer ``missing`` und ``extra`` besteht die Korrektur darin, das Wort
    ueberhaupt zu benennen (fehlt bzw. ist zu oft) -- dort trifft das
    Flag selbst. Fuer ``missing``/``mismatch`` muss die vorgeschlagene
    Lesart der Ground Truth entsprechen.
    """
    result = record["methods"][method]
    if not unit_flagged(result, margin):
        return False
    unit = record["unit"]
    if not unit["wrong"]:
        return False
    if unit["kind"] != MISMATCH:
        return True
    return result.get("best") is not None and result.get("best") == unit["gt_token"]


def gt_hint(unit: dict) -> str:
    """Was die Ground Truth an dieser Stelle sagt -- zur Anzeige, nicht zur Metrik.

    ``gt_token`` ist das Etikett der Metrik und faellt bei ``missing`` auf die
    Tesserat-Lesung zurueck (Zeile: ``unit["gt_token"] = field.tess``). Solange
    die Einheit tatsaechlich falsch ist, ist das auch der GT-Wortlaut. Ist sie
    aber unbeanstandet, steht dort eine Lesung, die in der GT gar nicht
    vorkommt -- als Spalte ``GT`` waere das eine Behauptung, die niemand
    geprueft hat. Deshalb wird hier unterschieden.
    """
    if unit["kind"] == MISSING:
        return unit["gt_token"] if unit["wrong"] else "nicht in der GT"
    if unit["kind"] == EXTRA:
        return "in der GT nicht vorhanden" if unit["wrong"] else "auch in der GT"
    return unit["gt_token"] if unit["gt_token"] is not None else "nicht zuordenbar"


def unit_metrics(records: Sequence[dict], *, method: str, margin: float) -> dict:
    """Kennzahlen je Streitstelle, also auf Wortniveau statt Boxniveau."""
    tp = fp = fn = tn = decided = wrong = fixed = 0
    reasons: Counter = Counter()
    for record in records:
        result = record["methods"][method]
        if result.get("delta") is None:
            reasons[result.get("reason") or "unentscheidbar"] += 1
        else:
            decided += 1
        is_wrong = record["unit"]["wrong"]
        wrong += int(is_wrong)
        flagged = unit_flagged(result, margin)
        if is_wrong:
            tp += int(flagged)
            fn += int(not flagged)
        else:
            fp += int(flagged)
            tn += int(not flagged)
        fixed += int(corrects(record, method=method, margin=margin))
    return {
        "units": len(records),
        "decided": decided,
        "wrong": wrong,
        "u_tp": tp,
        "u_fp": fp,
        "u_fn": fn,
        "u_tn": tn,
        "u_recall": round(tp / wrong, 4) if wrong else 0.0,
        "corrected": fixed,
        "reasons": dict(reasons.most_common()),
    }


def sweep(records: Sequence[dict], cases: Sequence[Case], *, method: str) -> list[dict]:
    """Kennzahlen je Margin, fuer die Entscheidung ueber die Schwelle."""
    rows: list[dict] = []
    for margin in MARGINS:
        row = case_metrics(cases, case_flags(records, method=method, margin=margin))
        row["margin"] = margin
        units = unit_metrics(records, method=method, margin=margin)
        units.pop("reasons", None)
        row.update(units)
        rows.append(row)
    return rows


def cross_tab(
    records: Sequence[dict], cases: Sequence[Case], *, method: str, margin: float
) -> dict:
    """Gepflanzte Fehler: was fand Phase 2, was findet die Variante?

    Aus diesen Zahlen kommen die Abnahmeaussagen der Doku: wie viele der
    Phase-2-Fehler werden **zusaetzlich** bestaetigt, wie viele erwischt
    die Variante allein.
    """
    flags = case_flags(records, method=method, margin=margin)
    hit: Counter = Counter()
    for case in cases:
        if not case.label:
            continue
        in_phase2 = phase2_flag(case)
        in_p3 = flags.get((case.page, case.bbox_id), False)
        if in_phase2 and in_p3:
            hit["beide"] += 1
        elif in_phase2:
            hit["nur_phase2"] += 1
        elif in_p3:
            hit["nur_p3"] += 1
        else:
            hit["keins"] += 1

    found_p2 = hit["beide"] + hit["nur_phase2"]
    found_p3 = hit["beide"] + hit["nur_p3"]
    missed_p2 = hit["nur_p3"] + hit["keins"]
    fixed = sum(
        1
        for record in records
        if record["label"] and corrects(record, method=method, margin=margin)
    )
    # Ein Fehler kann mehrere Einheiten haben: eine pro Fall zaehlen.
    fixed_cases = len(
        {
            (r["page"], r["bbox_id"])
            for r in records
            if r["label"] and corrects(r, method=method, margin=margin)
        }
    )
    planted = sum(1 for case in cases if case.label)
    return {
        "gepflanzt": planted,
        "phase2_gefunden": found_p2,
        "variante_gefunden": found_p3,
        "beide": hit["beide"],
        "nur_phase2": hit["nur_phase2"],
        "nur_variante": hit["nur_p3"],
        "keins": hit["keins"],
        "bestaetigung_phase2": round(hit["beide"] / found_p2, 4) if found_p2 else 0.0,
        "luecken_phase2_geschlossen": round(hit["nur_p3"] / missed_p2, 4)
        if missed_p2
        else 0.0,
        "korrigiert": fixed_cases,
        "korrekturquote": round(fixed_cases / planted, 4) if planted else 0.0,
        "einheiten_korrigiert": fixed,
    }


def recommend(rows: Sequence[dict]) -> dict | None:
    """Margin mit dem besten F1, bevorzugt bei Fehlalarmquote <= 20 %."""
    pool = [r for r in rows if r["fehlalarm"] <= 0.20 and r["recall"] > 0]
    if not pool:
        pool = [r for r in rows if r["recall"] > 0]
    if not pool:
        return None
    return max(pool, key=lambda r: (r["f1"], r["precision"], r["recall"]))


# ------------------------------------------------------------------- Aufbau


def collect_units(
    cases: Sequence[Case], results: Sequence[dict]
) -> tuple[dict[int, list[tuple[Case, dict]]], dict[int, dict], Counter]:
    """Einheiten je Seite, dazu der Index der Seitenresultate."""
    box_index = {
        (r["document_page_id"], b["bbox_id"]): b for r in results for b in r["bboxes"]
    }
    results_by_page = {r["document_page_id"]: r for r in results}
    by_page: dict[int, list[tuple[Case, dict]]] = {}
    counts: Counter = Counter()
    for case in cases:
        box = box_index.get((case.page, case.bbox_id))
        if box is None:
            counts["Box ohne Seitenresultat"] += 1
            continue
        units = build_units(case, box)
        if not units:
            counts["ohne Streitstelle"] += 1
            continue
        counts["Einheiten"] += len(units)
        counts.update(f"kind:{unit['kind']}" for unit in units)
        counts["ohne Wort"] += sum(
            1 for unit in units if unit["word"] is None and not unit["skip"]
        )
        counts["kein Streit"] += sum(1 for unit in units if unit["skip"])
        by_page.setdefault(case.page, []).extend((case, unit) for unit in units)
    return by_page, results_by_page, counts


def write_comparison(
    record: dict,
    *,
    method: str,
    margin: float,
    image,
    templates: dict | None,
    unit: dict,
    n_images: int,
    limit: int,
) -> str | None:
    """Vergleichsbild einer markierten Einheit, oder ``None``."""
    result = record["methods"][method]
    if n_images >= limit or not unit_flagged(result, margin):
        return None
    word = unit.get("word")
    status = "Treffer" if record["unit"]["wrong"] else "Fehlalarm"
    title = (
        f"Seite {record['page']} / BBox {record['bbox_id']} / Variante {method} / "
        f"delta {result.get('delta')} / {status}"
    )
    if record["unit"]["kind"] == MISMATCH and word is not None:
        source = gm.GlyphSource(
            size=result.get("size"),
            templates=templates,
            anchor=result.get("anchor") or 1,
        )
        texts: list[str] = []
        for text in (
            record["unit"]["candidate"],
            record["unit"]["tess"],
            result.get("best"),
        ):
            if text and text not in texts:
                texts.append(text)
        picture = gm.comparison_image(
            image,
            word,
            texts=texts,
            scores=result.get("scores") or {},
            source=source,
            rect=result.get("rect"),
            best=result.get("best"),
            flag=True,
            title=title,
        )
    elif record["unit"]["kind"] == MISSING and word is not None:
        rect = result.get("rect")
        height = round((rect or [0, 0, 0, 10])[3]) or 10
        # Die Lesart von Tesseract wird mitgezeigt, sonst steht da nur ein
        # Ausschnitt ohne Fragezeichen: zu beurteilen ist, ob an der
        # markierten Stelle wirklich ein Wort steht.
        picture = gm.comparison_image(
            image,
            word,
            texts=[record["unit"]["tess"]],
            scores=result.get("scores") or {},
            source=gm.GlyphSource(
                size=result.get("size") or max(6, height),
                templates=templates,
                anchor=round((rect or [0, 0, 0, 0])[2]) or 1,
            ),
            rect=rect,
            best=None,
            flag=False,
            title=f"{title} / Wort {record['unit']['tess']!r} fehlt im Kandidaten",
        )
    else:
        return None

    IMAGE_DIR.mkdir(parents=True, exist_ok=True)
    name = f"{record['page']}_{record['bbox_id']}_{method}_{record['i']}_cmp.png"
    picture.save(IMAGE_DIR / name)
    return f"phase3/img/{name}"


def evaluate(
    *,
    by_page: dict[int, list[tuple[Case, dict]]],
    results_by_page: dict[int, dict],
    groups_by_page: dict[int, PageGroup],
    args,
) -> tuple[list[dict], Counter]:
    """Misst alle Einheiten mit A, B und C und schreibt die Bilder."""
    records: list[dict] = []
    counts: Counter = Counter()
    reader = SecondReader(psm=args.second_psm)
    second_cache = load_second_cache(args.rebuild)
    pages = sorted(by_page)

    # Bilder werden pro Lauf neu bestimmt; alte entsprechen keiner
    # Entscheidung mehr und wuerden in der Sichtpruefung irrefuehren.
    if not args.no_images and IMAGE_DIR.exists():
        for stale in IMAGE_DIR.glob("*_cmp.png"):
            with contextlib.suppress(OSError):
                stale.unlink()  # liegt ggf. in einem Viewer offen

    for position, page in enumerate(pages, 1):
        if position == 1 or position % 10 == 0 or position == len(pages):
            print(f"  [{position}/{len(pages)}] Seite {page} ...", flush=True)
        group = groups_by_page.get(page)
        result = results_by_page.get(page)
        if group is None or result is None:
            counts["Seite ohne Ergebnis"] += len(by_page[page])
            continue
        try:
            image = load_page_image(
                ROOT / result["pdf_path"],
                result["pdf_page"],
                deskew_angle=result["deskew_angle"],
            )
        except (FileNotFoundError, OSError) as exc:
            print(f"  -> uebersprungen: {exc}")
            counts["Seitenbild fehlt"] += len(by_page[page])
            continue

        gray = image.convert("L")
        page_words_all = [w for b in result["bboxes"] for w in b.get("words") or []]
        templates = gm.page_templates(gray, page_words_all)
        counts["Stempelzeichen"] += len(templates)

        second = second_cache.get(str(page))
        if second is None or second.get("words") is None:
            got = reader.read(image)
            if got is None:
                counts["ohne zweite Lektuere"] += len(by_page[page])
                second = None
            else:
                words2, language = got
                second = {"language": language, "words": words2}
                second_cache[str(page)] = second
                if len(second_cache) % 20 == 0:
                    save_second_cache(second_cache)
        words2 = None if second is None else second.get("words")
        if second is not None:
            counts["zweite Lektuere"] += 1

        for index, (case, unit) in enumerate(by_page[page]):
            bbox_px = box_of(result, case.bbox_id)
            box_words2 = words_in_box(words2, bbox_px) if words2 else []
            record: dict = {
                "i": index,
                "page": case.page,
                "bbox_id": case.bbox_id,
                "label": case.label,
                "case_kind": case.kind,
                "phase2": 1 if phase2_flag(case) else 0,
                "box_text": case.llm_text,
                "unit": {
                    k: unit[k]
                    for k in (
                        "kind",
                        "pos",
                        "tess",
                        "candidate",
                        "wrong",
                        "gt_token",
                        "skip",
                        "note",
                    )
                },
                "methods": {},
            }
            for method in ("A", "B"):
                record["methods"][method] = run_glyph(
                    gray, unit, templates=templates if method == "B" else None
                )
            record["methods"]["C"] = c_vote(
                unit,
                tokens1=tokenize(case.tess_text, restore_hyphens=True),
                tokens2=None if words2 is None else tokenize(join_words(box_words2)),
                tokens_cand=tokenize(case.llm_text),
            )
            record["images"] = {}
            if not args.no_images and unit["word"] is not None:
                for method in ("A", "B"):
                    path = write_comparison(
                        record,
                        method=method,
                        margin=args.margin,
                        image=gray,
                        templates=templates if method == "B" else None,
                        unit=unit,
                        n_images=counts["Bilder"],
                        limit=args.images_limit,
                    )
                    if path:
                        record["images"][method] = path
                        counts["Bilder"] += 1
            records.append(record)
        gray.close()
        image.close()

    save_second_cache(second_cache)
    return records, counts


def box_of(result: dict, bbox_id: int) -> list[float]:
    """Seitenpixel einer BBox aus dem Seitenresultat (Fundort fuer C)."""
    for box in result["bboxes"]:
        if box["bbox_id"] == bbox_id:
            return box.get("bbox_px_page") or [0, 0, 1, 1]
    return [0, 0, 1, 1]


# --------------------------------------------------------------------- Bericht


def esc(value) -> str:
    """HTML-Sicherung; ``None`` wird zum leeren String."""
    return html.escape("" if value is None else str(value))


def _metric_row(label: str, row: dict) -> str:
    return (
        f"<tr><th>{esc(label)}</th>"
        f"<td>{row['tp']}</td><td>{row['fp']}</td><td>{row['fn']}</td>"
        f"<td>{row['precision']:.3f}</td><td>{row['recall']:.3f}</td>"
        f"<td>{row['f1']:.3f}</td><td>{row['fehlalarm']:.1%}</td>"
        + (
            f"<td>{row.get('u_recall', 0):.3f}</td><td>{row.get('corrected', 0)}</td>"
            if "u_recall" in row
            else "<td>-</td><td>-</td>"
        )
        + "</tr>"
    )


def context_html(box_text: str, token: str) -> str:
    """Boxtext mit markiertem Wort -- die Fundstelle im Zusammenhang.

    Der Sichtpruefer beurteilt eine Stelle besser im Satz als als Wortinsel
    (Rueckmeldung Sichtpruefung): drum steht hier die ganze Box und das
    zu beurteilende Wort ist darin hervorgehoben.
    """
    if not box_text:
        return "<span class='muted'>leer</span>"
    if not token or token not in box_text:
        return esc(box_text)
    head, _, tail = box_text.partition(token)
    return f"{esc(head)}<mark>{esc(token)}</mark>{esc(tail)}"


def sample_flagged(
    records: Sequence[dict],
    *,
    method: str,
    margin: float,
    n: int,
    seed: int = 7,
    only_fp: bool = False,
) -> list[dict]:
    """Zufallsstichprobe markierter Einheiten fuer die Sichtpruefung.

    Die Kennzahlen zaehlen gegen die Ground Truth aus dem PDF-Textlayer.
    Ob diese mit dem Scan uebereinstimmt, kann nur ein Mensch am Bild
    entscheiden -- und zwar an einer Zufallsstichprobe, nicht an den
    Stellen, die im Text besonders auffaellen. Deshalb wird aus allen
    markierten Einheiten mit fester Quelle zufaellig gezogen: dieselbe
    Einstellung, dieselbe Auswahl, jedes Mal.

    Args:
        records: Saetze aus ``phase3.json``.
        method: Variante, deren Markierungen gezogen werden.
        margin: eingestellte Margin.
        n: Hoechstzahl der Stichprobe (weniger, wenn weniger markiert ist).
        seed: Zufallsquelle -- fest, damit die Stichprobe nachrechenbar ist.
        only_fp: ``True`` = nur Boxen, die als sauber gelten (label 0) --
            aus denen besteht die Fehlalarmquote, um die es geht.
    """
    flagged = [
        record
        for record in records
        if unit_flagged(record["methods"][method], margin)
        and not (only_fp and record["label"])
    ]
    rng = random.Random(seed)
    picks = rng.sample(flagged, min(n, len(flagged)))
    return sorted(picks, key=lambda r: (r["page"], r["bbox_id"], r["i"]))


def render_sample(
    *,
    records: Sequence[dict],
    method: str,
    margin: float,
    seed: int,
    n: int,
    only_fp: bool = False,
) -> str:
    """Bogen fuer die Sichtpruefung: eine Stichprobenzeile je Fundstelle.

    Die Zustaende stehen im Browser, das Ergebnis traegt der Mensch in die
    Runde -- das Gegenzaehlen uebernimmt die kleine Zaehlleiste am Kopf.
    Es wird nichts gespeichert und nichts gesendet; die Datei ist eine
    Helferdatei wie die Vergleichsbilder, kein Frontend.
    """
    picks = sample_flagged(
        records,
        method=method,
        margin=margin,
        n=n or len(records),
        seed=seed,
        only_fp=only_fp,
    )
    rows: list[str] = []
    for number, record in enumerate(picks, 1):
        unit = record["unit"]
        kind = {"mismatch": "Zeichen", "missing": "fehlt", "extra": "zu oft"}.get(
            unit["kind"], unit["kind"]
        )
        image = record["images"].get(method) or ""
        picture = (
            f"<a href='{esc(image)}'><img class='cmp' src='{esc(image)}' "
            f"loading='lazy' alt='Vergleichsbild'></a>"
            if image
            else "<span class='muted'>kein Bild</span>"
        )
        art = (
            "Fehlalarm (laut Etikett)" if not record["label"] else "gepflanzter Fehler"
        )
        # Ein Kontext reicht: hervorgehoben steht, was zu beurteilen ist --
        # bei Zeichenstreit die Kandidatin, bei fehlendem Wort die Lesung,
        # die Tesserat an die Stelle setzt.
        suchwort = unit["candidate"] or unit["tess"] or ""
        rows.append(
            f"<tr data-nr='{number}'><td class='nr'>{number}</td>"
            f"<td>{record['page']} / {record['bbox_id']}</td>"
            f"<td>{esc(kind)}</td><td class='muted'>{esc(art)}</td>"
            f"<td class='ctx'>{context_html(record.get('box_text', ''), suchwort)}</td>"
            f"<td><code>{esc(unit['candidate'])}</code></td>"
            f"<td><code>{esc(unit['tess'])}</code></td>"
            f"<td><code>{esc(gt_hint(unit))}</code></td>"
            f"<td>{picture}</td>"
            f"<td class='urteil'><label><input type='radio' name='u{number}' "
            f"value='stimmt'> stimmt</label>"
            f"<label><input type='radio' name='u{number}' value='falsch'> "
            f"falsch</label>"
            f"<label><input type='radio' name='u{number}' value='unklar'> "
            f"unklar</label></td></tr>"
        )
    return "".join(
        [
            "<!doctype html><html lang='de'><head><meta charset='utf-8'>",
            f"<title>Stichprobe {esc(method)} / Margin {margin:g}</title>",
            "<style>",
            "body{font:14px/1.45 system-ui,sans-serif;margin:2rem auto;max-width:1240px;"
            "color:#1b1b1b;padding:0 1rem}",
            "table{border-collapse:collapse;margin:1rem 0;width:100%}",
            "th,td{border:1px solid #d5d5d5;padding:.3rem .5rem;text-align:left;vertical-align:top}",
            "thead th{background:#f0f0f0}",
            "code{background:#f4f4f4;padding:0 .25rem}",
            "mark{background:#ffe9a8;padding:0 .1rem}",
            ".ctx{font-size:13px;max-width:24em}",
            ".nr{width:2em;text-align:right}",
            ".cmp{image-rendering:pixelated;width:520px;max-width:100%;"
            "border:1px solid #ccc}",
            ".muted{color:#777}",
            ".zaehl{font-size:15px;padding:.4rem .6rem;background:#f4f4f4;"
            "border:1px solid #ddd;margin:.5rem 0}",
            "</style></head><body>",
            "<h1>Sichtpruefung: Zufallsstichprobe</h1>",
            f"<p class='muted'>Variante {esc(method)}, Margin {margin:g}, "
            f"Quelle {seed}. Zu beurteilen ist allein: stimmt die Ground "
            "Truth (Spalte <code>GT</code>) mit dem Scan ueberein? Also nicht, "
            "ob Tesserat recht hat -- sondern, ob die als sauber geltende "
            "Kandidatin wirklich dem Papier entspricht. Bitte in der Zeile "
            "anklicken und zaehlen lassen. Ein <code>falsch</code> hier ist "
            "ein Fund, den die Kennzahlen als Fehlalarm abgeschrieben haben."
            "</p>",
            "<div class='zaehl' id='zaehl'>Noch nichts gewaehlt.</div>",
            "<table><thead><tr><th>#</th><th>Seite / BBox</th><th>Art</th>"
            "<th>Etikett</th>"
            "<th>Kontext</th>"
            "<th>Kandidatin</th><th>Tesserat</th><th>GT</th>"
            "<th>Bild</th><th>Urteil</th></tr></thead><tbody>",
            *rows,
            "</tbody></table>",
            "<script>",
            "const box=document.getElementById('zaehl');",
            "function tally(){const on=[...document.querySelectorAll("
            '"input[type=radio]:checked")];',
            "const n=k=>on.filter(r=>r.value===k).length;",
            "const f=n('falsch'),t=n('stimmt'),u=n('unklar'),",
            's=t+f+u,total=document.querySelectorAll("input[type=radio]").length/3;',
            "box.textContent=s===0?'Noch nichts gewaehlt.':"
            "s+' von '+total+' beurteilt: '+t+' stimmt, '+f+' falsch, '+u"
            "+' unklar.';",
            "const p=s?f/s*100:0;",
            "if(s>0)box.textContent+=' -- Fehlalarmquote nach Sichtung: '+p.toFixed(1)+' %';}",
            "document.addEventListener('change',tally);",
            "</script>",
            "</body></html>",
        ]
    )


def render_html(
    *,
    config: dict,
    summary: dict,
    rows: dict[str, list[dict]],
    tabs: dict[str, dict],
    records: Sequence[dict],
    margin: float,
) -> str:
    """Sichtpruef-Index: Kennzahlen oben, markierte Woerter mit Bild darunter."""
    parts: list[str] = [
        "<!doctype html><html lang='de'><head><meta charset='utf-8'>",
        "<title>Phase 3 - bildliche Nachpruefung</title>",
        "<style>",
        "body{font:14px/1.45 system-ui,sans-serif;margin:2rem auto;max-width:1180px;"
        "color:#1b1b1b;padding:0 1rem}",
        "table{border-collapse:collapse;margin:1rem 0;width:100%}",
        "th,td{border:1px solid #d5d5d5;padding:.3rem .5rem;text-align:left;vertical-align:top}",
        "thead th{background:#f0f0f0}",
        "code{background:#f4f4f4;padding:0 .25rem}",
        "mark{background:#ffe9a8;padding:0 .1rem}",
        ".ctx{font-size:13px;max-width:26em}",
        ".cmp{image-rendering:pixelated;width:600px;max-width:100%;border:1px solid #ccc}",
        ".bad{color:#b02020}.good{color:#187a32}.muted{color:#777}",
        "</style></head><body>",
        "<h1>Phase 3: bildliche Nachpruefung</h1>",
        f"<p class='muted'>{esc(config['beschreibung'])}</p>",
        "<h2>Kennzahlen</h2>",
        "<p>Boxniveau wie in Phase 2 (Etikett: gepflanzter Fehler), "
        f"Margin <code>{margin:g}</code>. "
        "<code>Fehlalarm</code> = FP/(TP+FP), die Abnahmegrenze liegt bei 20 %. "
        "<code>Wort-R</code> und <code>Korr.</code> sind auf Streitstellen gerechnet.</p>",
        "<table><thead><tr><th>Variante</th><th>TP</th><th>FP</th><th>FN</th>"
        "<th>Precision</th><th>Recall</th><th>F1</th><th>Fehlalarm</th>"
        "<th>Wort-R</th><th>Korr.</th></tr></thead><tbody>",
        _metric_row("Phase 2", summary["phase2"]),
        _metric_row("A Raster", summary["A"]),
        _metric_row("B Dokument", summary["B"]),
        _metric_row("C Votum", summary["C"]),
        "</tbody></table>",
        "<h2>Abnahme gegen Phase 2</h2>",
        "<p>Nur die gepflanzten Fehler. <code>bestaetigt</code> = auch Phase 2 fand sie, "
        "die Variante nennt das Wort dazu; <code>nur Variante</code> = Fund, den Phase 2 "
        "übersah; <code>Korrektur</code> = vorgeschlagener Text stimmt mit der Ground "
        "Truth überein.</p>",
        "<table><thead><tr><th>Variante</th><th>gepfl.</th><th>Phase 2</th>"
        "<th>Variante</th><th>beide</th><th>nur Variante</th><th>bestätigt</th>"
        "<th>Lücken geschl.</th><th>Korrektur</th></tr></thead><tbody>",
    ]
    for method in METHODS:
        tab = tabs[method]
        parts.append(
            f"<tr><th>{esc(NAMES[method])}</th><td>{tab['gepflanzt']}</td>"
            f"<td>{tab['phase2_gefunden']}</td><td>{tab['variante_gefunden']}</td>"
            f"<td>{tab['beide']}</td><td>{tab['nur_variante']}</td>"
            f"<td>{tab['bestaetigung_phase2']:.1%}</td>"
            f"<td>{tab['luecken_phase2_geschlossen']:.1%}</td>"
            f"<td>{tab['korrigiert']} ({tab['korrekturquote']:.1%})</td></tr>"
        )
    parts.extend(
        [
            "</tbody></table>",
            "<h2>Margin-Sweep</h2>",
            "<table><thead><tr><th rowspan='2'>Margin</th>"
            f"<th colspan='6'>{esc(NAMES['A'])}</th>"
            f"<th colspan='6'>{esc(NAMES['B'])}</th></tr><tr>"
            + "<th>Prec.</th><th>Recall</th><th>F1</th><th>Fehlalarm</th>"
            "<th>Wort-R</th><th>Korr.</th>" * 2 + "</tr></thead><tbody>",
        ]
    )
    index = {method: {r["margin"]: r for r in rows[method]} for method in ("A", "B")}
    for value in SWEEP_SHOWN:
        part = ["<tr>", f"<th>{value:g}</th>"]
        for method in ("A", "B"):
            row = index[method].get(value)
            if row is None:
                part.append("<td colspan='6'>-</td>")
                continue
            part.append(
                f"<td>{row['precision']:.3f}</td><td>{row['recall']:.3f}</td>"
                f"<td>{row['f1']:.3f}</td><td>{row['fehlalarm']:.1%}</td>"
                f"<td>{row['u_recall']:.3f}</td><td>{row['corrected']}</td>"
            )
        part.append("</tr>")
        parts.append("".join(part))
    parts.extend(
        [
            "</tbody></table>",
            "<h2>Markierte Streitstellen</h2>",
            "<p class='muted'>Alle Einheiten, die bei dieser Margin ein Flag setzen -- "
            "auch die, die als Fehlalarm gelten, denn die sind fuer die Beurteilung "
            "die interessanteren. <b>Etikett</b> ist kein Urteil ueber das Papier: es "
            "stammt aus der Ground Truth im PDF-Textlayer, und die Sichtung einer "
            "40er-Zufallsstichprobe fand in 11 von 40 Faellen, dass der Textlayer "
            "selbst nicht dem Scan entspricht -- solche Stellen sind echte Funde, "
            "hier aber als 'kein Fehler (laut GT)' gefuehrt. <code>Kontext</code> "
            "ist die ganze Box mit hervorgehobenem Wort -- unklare Stellen bitte "
            "dort beurteilen, nicht am Wort allein. "
            "Bild: Ausschnitt mit Umgebung, Druck links, daneben die Lesart auf die "
            "Druckgeometrie gelegt (gruen = Gewinner, rot = zu pruefende Lesart); der "
            "gemessene Bereich ist markiert, Zeichen ohne Vorlage stehen als Hinweis "
            "unter dem Panel.</p>",
            "<table><thead><tr><th>Seite</th><th>BBox</th><th>Art</th><th>Variante</th>"
            "<th>Kandidatin</th><th>Tesserat</th><th>Kontext (Kandidatin)</th>"
            "<th>Gewinner</th><th>delta</th>"
            "<th>Etikett</th><th>Bild</th></tr></thead><tbody>",
        ]
    )
    shown = 0
    for record in records:
        for method in METHODS:
            if not unit_flagged(record["methods"][method], margin):
                continue
            unit = record["unit"]
            result = record["methods"][method]
            kind = {"mismatch": "Zeichen", "missing": "fehlt", "extra": "zu oft"}.get(
                unit["kind"], unit["kind"]
            )
            etikett = "gepflanzter Fehler" if unit["wrong"] else "kein Fehler (laut GT)"
            cls = "good" if unit["wrong"] else "bad"
            image = ""
            if record["images"].get(method):
                image = (
                    f"<a href='{esc(record['images'][method])}'>"
                    f"<img class='cmp' src='{esc(record['images'][method])}' "
                    f"alt='Vergleichsbild' loading='lazy'></a>"
                )
            parts.append(
                f"<tr><td>{record['page']}</td><td>{record['bbox_id']}</td>"
                f"<td>{esc(kind)}</td><td>{esc(method)}</td>"
                f"<td><code>{esc(unit['candidate'])}</code></td>"
                f"<td><code>{esc(unit['tess'])}</code></td>"
                f"<td class='ctx'>{context_html(record.get('box_text', ''), unit['candidate'])}</td>"
                f"<td><code>{esc(result.get('best'))}</code></td>"
                f"<td>{'' if result.get('delta') is None else round(result['delta'], 4)}</td>"
                f"<td class='{cls}'>{etikett}</td><td>{image}</td></tr>"
            )
            shown += 1
    parts.extend(
        [
            "</tbody></table>",
            f"<p class='muted'>Gezeigt: {shown} markierte Einheiten. "
            "Nicht entscheidbare Einheiten je Variante stehen in "
            "<code>phase3/phase3.json</code> unter <code>units.reasons</code>.</p>",
            "</body></html>",
        ]
    )
    return "".join(parts)


def print_summary(
    *,
    cases: Sequence[Case],
    counts: Counter,
    summary: dict,
    tabs: dict[str, dict],
    rows: dict[str, list[dict]],
    margin: float,
    runtime: float,
) -> None:
    """Konsolenbild des Laufs, in der Art von calibrate.py."""
    planted = sum(1 for case in cases if case.label)
    kinds = {k.split(":", 1)[1]: v for k, v in counts.items() if k.startswith("kind:")}
    print(
        f"\n{len(cases)} Faelle, davon {planted} mit Fehler; "
        f"{counts['Einheiten']} Streitstellen "
        f"({', '.join(f'{k} {v}' for k, v in sorted(kinds.items()))}), "
        f"{counts['ohne Streitstelle']} Boxen ohne Streitstelle, "
        f"{counts['ohne Wort']} Einheiten ohne eigenes Tesseract-Wort, "
        f"{counts['kein Streit']} ohne Streit (gleicher Wortlaut, anders getrennt)"
    )
    print(
        f"Zweite Lektuere auf {counts['zweite Lektuere']} Seiten, {runtime:.0f} s Laufzeit\n"
    )

    print(
        f"{'Variante':>12} {'TP':>4} {'FP':>4} {'FN':>4} {'Prec.':>7} {'Recall':>7} "
        f"{'F1':>6} {'Fehlalarm':>10} {'Wort-R':>7} {'Korr.E':>7}"
    )
    print(
        f"{'Phase 2':>12} {summary['phase2']['tp']:>4} {summary['phase2']['fp']:>4} "
        f"{summary['phase2']['fn']:>4} {summary['phase2']['precision']:>7.3f} "
        f"{summary['phase2']['recall']:>7.3f} {summary['phase2']['f1']:>6.3f} "
        f"{summary['phase2']['fehlalarm']:>9.1%} {'-':>7} {'-':>7}"
    )
    for method in METHODS:
        row = summary[method]
        print(
            f"{NAMES[method]:>12} {row['tp']:>4} {row['fp']:>4} {row['fn']:>4} "
            f"{row['precision']:>7.3f} {row['recall']:>7.3f} {row['f1']:>6.3f} "
            f"{row['fehlalarm']:>9.1%} {row['u_recall']:>7.3f} {row['corrected']:>7}"
        )
    print("Korr.E = korrigierte Einheiten (Wort-Einheiten, nicht Boxen).")

    print(f"\nAbnahme (gepflanzte Fehler, Margin {margin:g}):")
    for method in ("A", "B"):
        tab = tabs[method]
        routes = []
        routes.append(
            f"bestaetigt {tab['bestaetigung_phase2']:.1%} der Phase-2-Fehler"
            + (" erfuellt" if tab["bestaetigung_phase2"] >= 0.60 else " verfehlt 60%")
        )
        routes.append(
            f"korrigiert {tab['korrekturquote']:.1%}"
            + (" erfuellt" if tab["korrekturquote"] >= 0.60 else " verfehlt 60%")
        )
        routes.append(
            f"Fehlalarmquote {summary[method]['fehlalarm']:.1%}"
            + (
                " erfuellt"
                if summary[method]["fehlalarm"] <= 0.20 and summary[method]["tp"]
                else " verfehlt 20%"
            )
        )
        ok = (
            tab["bestaetigung_phase2"] >= 0.60
            or tab["korrekturquote"] >= 0.60
            or (summary[method]["fehlalarm"] <= 0.20 and summary[method]["tp"] > 0)
        )
        print(
            f"  {NAMES[method]}: "
            + "; ".join(routes)
            + f" -> {'ABGENOMMEN' if ok else 'nicht erfuellt'}"
        )
    tab_c = tabs["C"]
    print(
        f"  {NAMES['C']}: bestaetigt {tab_c['bestaetigung_phase2']:.1%} der Phase-2-Fehler, "
        f"Fehlalarmquote {summary['C']['fehlalarm']:.1%} (Referenz)"
    )

    print("\nEmpfehlung je Variante (bester F1 bei Fehlalarmquote <= 20%):")
    for method in ("A", "B"):
        best = recommend(rows[method])
        if best is None:
            print(f"  {NAMES[method]}: kein Fund")
            continue
        print(
            f"  {NAMES[method]}: --margin {best['margin']:g} -> "
            f"Precision {best['precision']:.3f}, Recall {best['recall']:.3f}, "
            f"F1 {best['f1']:.3f}, Fehlalarm {best['fehlalarm']:.1%}, "
            f"Wort-R {best['u_recall']:.3f}, Korrekturen {best['corrected']}"
        )


# ---------------------------------------------------------------------- CLI


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m scripts.poc_textverify.phase3",
        description="Bildliche Nachpruefung der auffaelligen Woerter (A, B, C).",
    )
    parser.add_argument(
        "--target-gt", type=int, default=400, help="Stichprobe wie calibrate"
    )
    parser.add_argument(
        "--rate", type=float, default=0.10, help="Anteil gepflanzter Fehler"
    )
    parser.add_argument(
        "--seed", type=int, default=7, help="Zufallsquelle wie calibrate"
    )
    parser.add_argument("--lang", default="deu+eng", help="Sprache der ersten Lektuere")
    parser.add_argument("--psm", type=int, default=3, help="PSM der ersten Lektuere")
    parser.add_argument(
        "--second-psm", type=int, default=6, help="PSM der zweiten Lektuere"
    )
    parser.add_argument("--dataset", type=Path, default=OUT_PATH)
    parser.add_argument("--boxes", type=Path, default=BOXES_PATH)
    parser.add_argument(
        "--margin",
        type=float,
        default=0.02,
        help="Vorsprung, ab dem eine Lesart gewinnt (fuer Bilder und Bericht)",
    )
    parser.add_argument(
        "--max-pages", type=int, default=None, help="nur die ersten N Seiten"
    )
    parser.add_argument(
        "--rebuild", action="store_true", help="Words- und Lektuere-Cache verwerfen"
    )
    parser.add_argument(
        "--no-images", action="store_true", help="keine Vergleichsbilder"
    )
    parser.add_argument(
        "--images-limit", type=int, default=MAX_IMAGES, help="hoechstzahl bilder"
    )
    parser.add_argument(
        "--sample",
        type=int,
        default=0,
        metavar="N",
        help="zusaetzlich N markierte Einheiten zufaellig zum beurteilen "
        "(0 = alle markierten, kein zusatzlauf)",
    )
    parser.add_argument(
        "--sample-method",
        choices=("A", "B"),
        default="B",
        help="variante, aus der die stichprobe zieht",
    )
    parser.add_argument(
        "--sample-fp",
        action="store_true",
        help="stichprobe nur aus als sauber geltenden boxen (label 0) -- "
        "das ist die menge, aus der die fehlalarmquote kommt",
    )
    parser.add_argument(
        "--sample-seed",
        type=int,
        default=7,
        help="zufallsquelle der stichprobe -- fest, damit sie nachrechenbar ist",
    )
    parser.add_argument("--sample-html", type=Path, default=OUT_DIR / "stichprobe.html")
    parser.add_argument("--json", type=Path, default=CACHE_DIR / "phase3.json")
    parser.add_argument("--html", type=Path, default=OUT_DIR / "phase3.html")
    args = parser.parse_args(argv)

    started = time.time()
    payload, _ = load_payload(args.dataset, args.boxes)
    page_info = clean_gt_by_page(payload)
    if not page_info:
        print("Keine Boxen mit gt_text == text gefunden -- Datensatz neu erzeugen.")
        return 1
    page_ids = select_gt_pages(page_info, args.target_gt)
    if args.max_pages:
        page_ids = page_ids[: args.max_pages]
    groups = group_pages(payload, page_ids=page_ids)
    if not groups:
        print("Keine Seiten ausgewaehlt.")
        return 1
    groups_by_page = {g.document_page_id: g for g in groups}
    print(f"Auswahl: {len(groups)} Seiten, Ziel {args.target_gt} saubere GT-Boxen")

    results: list[dict] = []
    for position, group in enumerate(groups, 1):
        if position == 1 or position % 10 == 0 or position == len(groups):
            print(
                f"  [{position}/{len(groups)}] Seite {group.document_page_id} ...",
                flush=True,
            )
        try:
            results.append(
                load_or_process(
                    group, language=args.lang, psm=args.psm, rebuild=args.rebuild
                )
            )
        except FileNotFoundError as exc:
            print(f"  -> uebersprungen: {exc}")
    first_pass = time.time() - started

    cases, counts = build_cases(results, rate=args.rate, seed=args.seed)
    if not cases:
        print("Keine bewertbaren Faelle.")
        return 1
    print(f"Erste Lektuere: {len(results)} Seiten in {first_pass:.0f} s")

    by_page, results_by_page, unit_counts = collect_units(cases, results)
    counts.update(unit_counts)

    records, eval_counts = evaluate(
        by_page=by_page,
        results_by_page=results_by_page,
        groups_by_page=groups_by_page,
        args=args,
    )
    counts.update(eval_counts)

    flags_phase2 = {(c.page, c.bbox_id): phase2_flag(c) for c in cases}
    summary: dict[str, dict] = {"phase2": case_metrics(cases, flags_phase2)}
    rows: dict[str, list[dict]] = {}
    tabs: dict[str, dict] = {}
    for method in METHODS:
        summary[method] = case_metrics(
            cases, case_flags(records, method=method, margin=args.margin)
        )
        units = unit_metrics(records, method=method, margin=args.margin)
        units.pop("reasons", None)
        summary[method].update(units)
        rows[method] = sweep(records, cases, method=method)
        tabs[method] = cross_tab(records, cases, method=method, margin=args.margin)

    payload_out = {
        "config": {
            "beschreibung": (
                "Phase 3: bildliche Nachpruefung der von Phase 2 markierten Woerter "
                "mit den Varianten A (Raster), B (Dokument) und C (Votum)."
            ),
            "target_gt": args.target_gt,
            "rate": args.rate,
            "seed": args.seed,
            "lang": args.lang,
            "psm": args.psm,
            "second_psm": args.second_psm,
            "margin": args.margin,
            "phase2": PHASE2,
            "seiten": sorted(by_page),
            "laufzeit_s": round(time.time() - started, 1),
        },
        "counts": dict(counts),
        "summary": summary,
        "tabs": tabs,
        "sweep": rows,
        "recommendation": {method: recommend(rows[method]) for method in ("A", "B")},
        "records": records,
    }
    args.json.parent.mkdir(parents=True, exist_ok=True)
    args.json.write_text(
        json.dumps(payload_out, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    html_text = render_html(
        config=payload_out["config"],
        summary=summary,
        rows=rows,
        tabs=tabs,
        records=records,
        margin=args.margin,
    )
    args.html.write_text(html_text, encoding="utf-8")

    sample_text = render_sample(
        records=records,
        method=args.sample_method,
        margin=args.margin,
        seed=args.sample_seed,
        n=args.sample,
        only_fp=args.sample_fp,
    )
    args.sample_html.parent.mkdir(parents=True, exist_ok=True)
    args.sample_html.write_text(sample_text, encoding="utf-8")

    print_summary(
        cases=cases,
        counts=counts,
        summary=summary,
        tabs=tabs,
        rows=rows,
        margin=args.margin,
        runtime=time.time() - started,
    )
    print(f"\nKennzahlen: {args.json}")
    print(f"Sichtpruefung: {args.html}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
