"""Kalibrierung des Prüfscores gegen die Ground Truth (Phase 2).

Der Prüfscore aus :mod:`scripts.poc_textverify.verify` hat drei Stellschrauben
(``trust_weight``, ``ink_weight``, ``threshold``). Wo die sinnvollen Werte
liegen, laesst sich nicht aus dem Bauch entscheiden -- deshalb hier die
Messung:

1. Alle Boxen mit bekannt korrektem LLM-Text nehmen (``gt_text == text``).
2. In einem Zehntel davon einen synthetischen OCR-Fehler pflanzen
   (Wort weg, Wort doppelt, Zeichen vertauscht, Zeichen ersetzt).
3. Fuer jede Parameterkombination alle Schwellen durchlaufen und
   Precision/Recall gegen die bekannten Etiketten berechnen.

Abnahme des PoC: **Precision >= 0,60 bei Recall >= 0,70**.

Warnung zur Uebertragbarkeit: Die Negativstichprobe besteht aus Boxen, die
ein Mensch bestaetigt hat. Bestaetigt wird ueberwiegend, wo Tesseract und
LLM uebereinstimmen -- die Falte sind also guenstiger als der Durchschnitt.
Deshalb wird zusaetzlich die Auffaelligkeitsquote ueber die **ungekenn-
zeichneten** Boxen ausgegeben: liegt die deutlich ueber der Fehlerquote,
waere die Precision in der Produktion schlechter als hier gemessen.

Aufruf::

    python -m scripts.poc_textverify.calibrate
    python -m scripts.poc_textverify.calibrate --target-gt 800 --rate 0.10
"""

from __future__ import annotations

import argparse
import json
import math
import random
import sys
import time
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path

from scripts.poc_textverify.dataset import BOXES_PATH, OUT_PATH, ROOT
from scripts.poc_textverify.run import (
    _pick_evenly,
    group_pages,
    load_payload,
    process_page,
)
from scripts.poc_textverify.verify import (
    DEFAULT_INK_WEIGHT,
    DEFAULT_THRESHOLD,
    DEFAULT_TRUST_WEIGHT,
    ERROR_KINDS,
    combine_score,
    plant_with_fallback,
    score_box,
)

OUT_DIR = Path(ROOT / "data" / "poc" / "textverify")

# Nur Boxen, deren LLM-Text **exakt** der Ground Truth entspricht, sind
# belastbare Negativbeispiele. "ok" ab 95 % (ref_sim) reicht dafuer nicht.
CLEAN_CATEGORIES = ("ok", "ok_known_correct")

# Wertebereiche, die durchsucht werden. Bewusst grob: Es geht um die
# Größenordnung, nicht um die dritte Nachkommastelle.
TRUST_WEIGHTS = (0.0, 0.5, 1.0)
INK_WEIGHTS = (0.0, 0.2, 0.35, 0.5)
THRESHOLDS = [round(i / 100, 2) for i in range(101)]


@dataclass(frozen=True)
class Case:
    """Ein zu bewertender Boxenzustand mit bekanntem Etikett."""

    page: int
    bbox_id: int
    label: int  # 1 = Fehler gepflanzt, 0 = Text stimmt
    kind: str | None
    discrepancy: float
    mean_conf: float | None
    ink_signal: float | None
    llm_text: str
    tess_text: str
    gt_text: str

    def score(self, ink_weight: float, trust_weight: float) -> float:
        _, score = combine_score(
            self.discrepancy,
            self.mean_conf,
            self.ink_signal,
            ink_weight=ink_weight,
            trust_weight=trust_weight,
        )
        return score if score is not None else 0.0


def clean_gt_by_page(payload: dict) -> dict[int, dict]:
    """Seite -> ``{document_id, clean}`` für alle exakt korrekten Boxen."""
    out: dict[int, dict] = {}
    for s in payload["samples"]:
        gt = s.get("gt_text")
        if s.get("category") not in CLEAN_CATEGORIES or not gt:
            continue
        if gt != (s.get("text") or ""):
            continue
        info = out.setdefault(
            s["document_page_id"], {"document_id": s["document_id"], "clean": 0}
        )
        info["clean"] += 1
    return out


def select_gt_pages(page_info: dict[int, dict], target_gt: int) -> list[int]:
    """Waehlt Seiten, bis rund ``target_gt`` saubere GT-Boxen zusammen sind.

    Zwei Streuungen, wie in ``run.select_pages``:

    1. **ueber die Dokumente** -- anteilig zu deren Anteil an den sauberen
       GT-Boxen, damit nicht ein einziges dokument die Stichprobe stellt.
    2. **ueber die Seitenreihenfolge** innerhalb des Dokuments, gleichmaessig
       gespickt. Ausdruecklich **nicht** nach GT-Dichte: die dichtesten
       Seiten waeren naemlich fast ausnahmslos Dokument 5, und die Aussage
       waere dann "der Prüfscore funktioniert in Dokument 5".
    """
    by_doc: dict[int, list[int]] = defaultdict(list)
    for page in sorted(page_info):
        by_doc[page_info[page]["document_id"]].append(page)

    doc_clean = {
        d: sum(page_info[p]["clean"] for p in pages) for d, pages in by_doc.items()
    }
    total = sum(doc_clean.values())
    if not total or target_gt <= 0:
        return []

    picked: set[int] = set()
    for doc in sorted(by_doc):
        pages = by_doc[doc]
        want = round(target_gt * doc_clean[doc] / total)
        if want <= 0 or not doc_clean[doc]:
            continue
        # Aufgerundete Seitenzahl, die im Mittel ``want`` Boxen liefert.
        need = min(math.ceil(want * len(pages) / doc_clean[doc]), len(pages))
        picked.update(_pick_evenly(pages, need))
    return sorted(picked)


def build_cases(
    results: list[dict], *, rate: float, seed: int
) -> tuple[list[Case], Counter]:
    """Erzeugt die Bewertungsfaelle: korrekte Boxen, teils mit Fehler.

    Args:
        results: Resultate aus ``run.process_page`` (ohne Overlay).
        rate: Anteil der Boxen, in die ein Fehler gepflanzt wird.
        seed: Zufallsquelle fuer Auswahl und Fehlerart -- macht den Lauf
            reproduzierbar.

    Returns:
        ``(faelle, auszaehlung)``. Die Auszaehlung enthaelt die
        Fehlerarten und die Gründe, warum eine Box nicht in die Bewertung
        kam.
    """
    rng = random.Random(seed)
    cases: list[Case] = []
    counts: Counter = Counter()

    for r in sorted(results, key=lambda x: x["document_page_id"]):
        ink_ref = r.get("ink_reference")
        for b in r["bboxes"]:
            gt = b.get("gt_text")
            text = b.get("llm_text") or ""
            if b.get("category") not in CLEAN_CATEGORIES or not gt or gt != text:
                continue
            counts["saubere GT-Boxen"] += 1

            confs = [
                w["conf"] for w in b.get("words") or [] if w.get("conf") is not None
            ]
            if not confs:
                counts["ohne Tesseract-Wort"] += 1
                continue

            kind: str | None = None
            candidate = text
            if rng.random() < rate:
                planted = plant_with_fallback(gt, rng.choice(ERROR_KINDS), rng)
                if planted is None:
                    # Text ohne Buchstaben -- bleibt ein Negativbeispiel.
                    counts["Fehler nicht anwendbar"] += 1
                else:
                    candidate, kind = planted
                    counts["gepflanzt"] += 1
                    counts[f"kind:{kind}"] += 1

            # Gewichte egal: es gehen nur die Einzelkomponenten in die
            # spaetere Zusammenfuegung ein.
            v = score_box(
                candidate,
                b.get("joined_text") or "",
                confs,
                dark=b.get("ink_dark"),
                ink_ref=ink_ref,
                ink_weight=0.0,
                trust_weight=0.0,
            )
            if not v["decidable"] or v["discrepancy"] is None:
                counts["nicht vergleichbar"] += 1
                continue

            cases.append(
                Case(
                    page=r["document_page_id"],
                    bbox_id=b["bbox_id"],
                    label=1 if kind else 0,
                    kind=kind,
                    discrepancy=v["discrepancy"],
                    mean_conf=v["mean_conf"],
                    ink_signal=v["ink_signal"],
                    llm_text=candidate,
                    tess_text=b.get("joined_text") or "",
                    gt_text=gt,
                )
            )
    return cases, counts


def evaluate(
    cases: list[Case], *, ink_weight: float, trust_weight: float, threshold: float
) -> dict:
    """Precision und Recall einer Parameterkombination."""
    tp = fp = fn = tn = 0
    for c in cases:
        flagged = c.score(ink_weight, trust_weight) >= threshold
        if c.label:
            tp += int(flagged)
            fn += int(not flagged)
        else:
            fp += int(flagged)
            tn += int(not flagged)
    precision = tp / (tp + fp) if tp + fp else 0.0
    recall = tp / (tp + fn) if tp + fn else 0.0
    f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
    return {
        "ink_weight": ink_weight,
        "trust_weight": trust_weight,
        "threshold": threshold,
        "tp": tp,
        "fp": fp,
        "fn": fn,
        "tn": tn,
        "precision": precision,
        "recall": recall,
        "f1": f1,
    }


def sweep(
    cases: list[Case],
    *,
    ink_weights: tuple[float, ...],
    trust_weights: tuple[float, ...],
    min_recall: float,
) -> list[dict]:
    """Beste Schwell je Parameterkombination, sortiert nach Precision."""
    out = []
    for tw in trust_weights:
        for iw in ink_weights:
            candidates = [
                evaluate(cases, ink_weight=iw, trust_weight=tw, threshold=t)
                for t in THRESHOLDS
            ]
            eligible = [r for r in candidates if r["recall"] >= min_recall]
            best = (
                max(eligible, key=lambda r: (r["precision"], r["recall"]))
                if eligible
                else None
            )
            if best is None:
                continue
            out.append(best)
    out.sort(key=lambda r: (r["precision"], r["recall"]), reverse=True)
    return out


def per_kind_recall(
    cases: list[Case], *, ink_weight: float, trust_weight: float, threshold: float
) -> dict[str, str]:
    """Je Fehlerart: wie viele der gepflanzten Fehler wurden gefunden."""
    found: Counter = Counter()
    total: Counter = Counter()
    for c in cases:
        if not c.kind:
            continue
        total[c.kind] += 1
        if c.score(ink_weight, trust_weight) >= threshold:
            found[c.kind] += 1
    return {k: f"{found[k]}/{total[k]}" for k in sorted(total)}


def flag_rates(
    results: list[dict], *, ink_weight: float, trust_weight: float, threshold: float
) -> dict:
    """Auffaelligkeitsquote ausserhalb der beschrifteten Stichprobe."""
    all_n = all_f = nogt_n = nogt_f = 0
    for r in results:
        ink_ref = r.get("ink_reference")
        for b in r["bboxes"]:
            if b.get("category") == "placeholder":
                continue
            confs = [
                w["conf"] for w in b.get("words") or [] if w.get("conf") is not None
            ]
            if not confs:
                continue
            v = score_box(
                b.get("llm_text") or "",
                b.get("joined_text") or "",
                confs,
                dark=b.get("ink_dark"),
                ink_ref=ink_ref,
                ink_weight=ink_weight,
                trust_weight=trust_weight,
            )
            if not v["decidable"] or v["discrepancy"] is None:
                continue
            _, score = combine_score(
                v["discrepancy"],
                v["mean_conf"],
                v["ink_signal"],
                ink_weight=ink_weight,
                trust_weight=trust_weight,
            )
            flagged = score is not None and score >= threshold
            all_n += 1
            all_f += int(flagged)
            if not b.get("gt_text"):
                nogt_n += 1
                nogt_f += int(flagged)
    return {
        "all_flagged": all_f,
        "all_total": all_n,
        "all_rate": all_f / all_n if all_n else 0.0,
        "no_gt_flagged": nogt_f,
        "no_gt_total": nogt_n,
        "no_gt_rate": nogt_f / nogt_n if nogt_n else 0.0,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m scripts.poc_textverify.calibrate",
        description="Prüfscore gegen die Ground Truth kalibrieren (Phase 2).",
    )
    parser.add_argument(
        "--target-gt",
        type=int,
        default=400,
        help="wie viele saubere GT-Boxen angestrebt sind (Standard 400)",
    )
    parser.add_argument(
        "--rate",
        type=float,
        default=0.10,
        help="Anteil der Boxen mit gepflanztem Fehler (Standard 0.10)",
    )
    parser.add_argument(
        "--seed", type=int, default=7, help="Zufallsquelle fuer reproduzierbare Läufe"
    )
    parser.add_argument(
        "--min-recall",
        type=float,
        default=0.70,
        help="Recall-Schwelle, unterhalb derer keine Kombination gewaehlt wird",
    )
    parser.add_argument("--min-precision", type=float, default=0.60)
    parser.add_argument("--dataset", type=Path, default=OUT_PATH)
    parser.add_argument("--boxes", type=Path, default=BOXES_PATH)
    parser.add_argument("--lang", default="deu+eng")
    parser.add_argument("--psm", type=int, default=3)
    parser.add_argument(
        "--trust-weights",
        type=str,
        default=",".join(str(v) for v in TRUST_WEIGHTS),
        help="durchsuchte trust_weight-Werte, kommagetrennt",
    )
    parser.add_argument(
        "--ink-weights",
        type=str,
        default=",".join(str(v) for v in INK_WEIGHTS),
        help="durchsuchte ink_weight-Werte, kommagetrennt",
    )
    parser.add_argument(
        "--out", type=Path, default=OUT_DIR / "calibration.json", help="Ergebnisdatei"
    )
    parser.add_argument(
        "--dump-cases",
        type=Path,
        default=None,
        help=(
            "alle Bewertungsfaelle mit Einzelkomponenten als JSON ablegen -- "
            "fuer die Analyse, warum eine Box auffaellt"
        ),
    )
    args = parser.parse_args(argv)

    payload, _ = load_payload(args.dataset, args.boxes)
    page_info = clean_gt_by_page(payload)
    if not page_info:
        print("Keine Boxen mit gt_text == text gefunden -- Datensatz neu erzeugen.")
        return 1
    total_clean = sum(i["clean"] for i in page_info.values())

    page_ids = select_gt_pages(page_info, args.target_gt)
    groups = group_pages(payload, page_ids=page_ids)
    if not groups:
        print("Keine Seiten ausgewaehlt.")
        return 1

    expected = sum(page_info[p]["clean"] for p in page_ids if p in page_info)
    print(
        f"saubere GT-Boxen im Datensatz: {total_clean} auf {len(page_info)} Seiten\n"
        f"Auswahl: {len(groups)} Seiten mit rund {expected} davon"
    )

    trust_weights = tuple(float(v) for v in args.trust_weights.split(",") if v.strip())
    ink_weights = tuple(float(v) for v in args.ink_weights.split(","))

    started = time.time()
    results: list[dict] = []
    for i, group in enumerate(groups, 1):
        if i == 1 or i % 10 == 0 or i == len(groups):
            print(
                f"  [{i}/{len(groups)}] Seite {group.document_page_id} ...", flush=True
            )
        try:
            results.append(
                process_page(
                    group,
                    language=args.lang,
                    psm=args.psm,
                    draw_overlay=False,
                    threshold=DEFAULT_THRESHOLD,
                    ink_weight=DEFAULT_INK_WEIGHT,
                    trust_weight=DEFAULT_TRUST_WEIGHT,
                )
            )
        except FileNotFoundError as exc:
            print(f"  -> uebersprungen: {exc}")
    runtime = time.time() - started

    cases, counts = build_cases(results, rate=args.rate, seed=args.seed)
    if not cases:
        print("Keine bewertbaren Faelle.")
        return 1

    if args.dump_cases:
        args.dump_cases.parent.mkdir(parents=True, exist_ok=True)
        args.dump_cases.write_text(
            json.dumps([c.__dict__ for c in cases], ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        print(f"Faelle abgelegt: {args.dump_cases}")

    n_pos = sum(c.label for c in cases)
    print(
        f"\n{len(cases)} Faelle, davon {n_pos} mit Fehler "
        f"({n_pos / len(cases):.1%} -- Zielwert {args.rate:.0%}), "
        f"{counts['ohne Tesseract-Wort']} Boxen ohne Tesseract-Wort, "
        f"{counts['nicht vergleichbar']} nicht vergleichbar"
    )
    kinds = {k.split(":", 1)[1]: v for k, v in counts.items() if k.startswith("kind:")}
    print("  Fehlerarten: " + ", ".join(f"{k} {v}" for k, v in sorted(kinds.items())))
    print(f"  Tesseract-Laeufe: {len(results)} Seiten in {runtime:.0f} s")

    rows = sweep(
        cases,
        ink_weights=ink_weights,
        trust_weights=trust_weights,
        min_recall=args.min_recall,
    )
    print(
        f"\nKombinationen (Schwelle je Kombination bestes Ergebnis bei "
        f"Recall >= {args.min_recall:.2f}):"
    )
    print(
        f"  {'trust':>6} {'ink':>6} {'Schw.':>6} {'Prec.':>7} {'Recall':>7} "
        f"{'F1':>6} {'Treffer':>9}"
    )
    for r in rows:
        print(
            f"  {r['trust_weight']:>6.2f} {r['ink_weight']:>6.2f} "
            f"{r['threshold']:>6.2f} {r['precision']:>7.3f} {r['recall']:>7.3f} "
            f"{r['f1']:>6.3f} {r['tp']:>4}/{r['tp'] + r['fn']:<4}"
        )

    if not rows:
        print("\nKeine Kombination erreicht den geforderten Recall.")
        return 1

    best = rows[0]
    ok = best["precision"] >= args.min_precision and best["recall"] >= args.min_recall
    print(
        f"\nEmpfehlung: --trust-weight {best['trust_weight']:g} "
        f"--ink-weight {best['ink_weight']:g} --threshold {best['threshold']:g}"
    )
    print(
        f"  Precision {best['precision']:.3f} bei Recall {best['recall']:.3f} "
        f"(F1 {best['f1']:.3f}; {best['tp']} von {best['tp'] + best['fn']} Fehlern "
        f"gefunden, {best['fp']} Fehlalarme)"
    )
    print(
        f"  Abnahme (Precision >= {args.min_precision:.2f} bei "
        f"Recall >= {args.min_recall:.2f}): " + ("ERFUELLT" if ok else "NICHT ERFUELLT")
    )
    print(
        "  je Fehlerart: "
        + ", ".join(
            f"{k} {v}"
            for k, v in per_kind_recall(
                cases,
                ink_weight=best["ink_weight"],
                trust_weight=best["trust_weight"],
                threshold=best["threshold"],
            ).items()
        )
    )

    rates = flag_rates(
        results,
        ink_weight=best["ink_weight"],
        trust_weight=best["trust_weight"],
        threshold=best["threshold"],
    )
    print(
        f"  Auffaelligkeitsquote ausserhalb der Stichprobe: "
        f"alle entscheidbaren Boxen {rates['all_rate']:.1%} "
        f"({rates['all_flagged']}/{rates['all_total']}), "
        f"ohne gt_text {rates['no_gt_rate']:.1%} "
        f"({rates['no_gt_flagged']}/{rates['no_gt_total']})"
    )
    print(
        "  Hinweis: die Negativbeispiele sind bestaetigte Boxen und damit "
        "guenstiger als der Durchschnitt -- die Quote ohne gt_text ist der "
        "ehrlichere Hinweis auf die Fehlalarmrate."
    )

    print("\nPR-Kurve der Empfehlung:")
    print(f"  {'Schw.':>6} {'Precision':>9} {'Recall':>7} {'F1':>6}")
    for t in (0.05, 0.10, 0.15, 0.20, 0.25, 0.30, 0.40, 0.50, 0.60, 0.70):
        r = evaluate(
            cases,
            ink_weight=best["ink_weight"],
            trust_weight=best["trust_weight"],
            threshold=t,
        )
        print(f"  {t:>6.2f} {r['precision']:>9.3f} {r['recall']:>7.3f} {r['f1']:>6.3f}")

    report = {
        "target_gt": args.target_gt,
        "rate": args.rate,
        "seed": args.seed,
        "min_recall": args.min_recall,
        "n_pages": len(results),
        "n_cases": len(cases),
        "n_positive": n_pos,
        "counts": dict(counts),
        "kinds": kinds,
        "runtime_s": round(runtime, 1),
        "sweep": rows,
        "recommendation": best,
        "per_kind": per_kind_recall(
            cases,
            ink_weight=best["ink_weight"],
            trust_weight=best["trust_weight"],
            threshold=best["threshold"],
        ),
        "flag_rates": rates,
        "accepted": ok,
    }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(f"\nErgebnis: {args.out}")
    return 0 if ok else 2


if __name__ == "__main__":
    sys.exit(main())
