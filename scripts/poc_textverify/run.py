"""CLI des PoC: Wortlokalisierung und Überlagerung erzeugen (Phase 1).

Aufruf::

    python -m scripts.poc_textverify --n 10
    python -m scripts.poc_textverify --pages 1236,1300
    python -m scripts.poc_textverify --all

Liest ``boxes.json`` (vollstaendiger Boxbestand, Cache aus der DB) und --
falls vorhanden -- ``dataset.json`` (Ground-Truth-Fixpunkt), außerdem die
PDFs. Schreibt nach ``data/poc/textverify/<document_page_id>/``:

``overlay.png``
    Originalseite mit BBoxen (blau) und Tesseract-Wortboxen nach Konfidenz.
``words.json``
    Wortboxen, Konfidenzen, zugeordnete BBoxen, Lesetexte sowie die
    Pruefung der ganzen Seite als eine Box (``page``).

Seitenauswahl: standardmaessig repraesentativ statt gleichverteilt --
hoechstens ``--native`` geburtige Seiten, die Scans ueber die Dokumente
verteilt und innerhalb eines Dokuments ueber die Boxzahl quantilverteilt.
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

from scripts.poc_textverify.dataset import (
    BOXES_PATH,
    NATIVE_DOCUMENT_ID,
    OUT_PATH,
    ROOT,
)
from scripts.poc_textverify.overlay import render_overlay
from scripts.poc_textverify.textalign import agreement
from scripts.poc_textverify.verify import (
    DEFAULT_INK_WEIGHT,
    DEFAULT_THRESHOLD,
    DEFAULT_TRUST_WEIGHT,
    dark_pixels,
    format_errors,
    glyph_count,
    ink_per_char,
    is_suspect,
    page_ink_reference,
    rank_boxes,
    score_box,
)
from scripts.poc_textverify.wordloc import (
    PageGeometry,
    bbox_on_page,
    join_words,
    load_page_image,
    page_words,
    words_in_box,
)

OUT_DIR = Path(ROOT / "data" / "poc" / "textverify")


@dataclass
class PageGroup:
    """Alle Boxen einer Seite in einem Bildraum (ein OCR-Lauf)."""

    document_page_id: int
    document_id: int
    pdf_path: Path
    pdf_page: int
    ocr_width: int
    ocr_height: int
    samples: list[dict] = field(default_factory=list)

    @property
    def deskew_angle(self) -> float | None:
        """Winkel, der beim OCR-Lauf angewandt wurde (nicht der nachträgliche)."""
        angles = {s.get("deskew_angle") for s in self.samples}
        angles.discard(None)
        return sorted(angles, key=abs, reverse=True)[0] if angles else None


def load_dataset(path: Path) -> dict:
    if not path.exists():
        raise SystemExit(
            f"Datensatz nicht gefunden: {path}\n"
            "Vorher erzeugen mit: python -m scripts.poc_textverify.dataset"
        )
    return json.loads(path.read_text(encoding="utf-8"))


def load_payload(gt_path: Path, boxes_path: Path) -> tuple[dict, str]:
    """Liest Ground-Truth-Fixpunkt und -- falls vorhanden -- den Boxbestand.

    Gearbeitet wird mit ``boxes.json``, weil dort jede Seite **alle** ihrer
    Boxen traegt. Fehlt die Datei (frischer Clone), greift das Skript auf
    den GT-Fixpunkt zurueck. Der enthaelt nur gepruefte Boxen und stellt
    eine Seite damit unvollstaendig dar -- genau der Effekt, der dazu
    fuehrte, dass Seiten mit 18 Boxen wie "das LLM erkennt fast nichts"
    aussahen. Deshalb wird dieser Rueckfall ausdruecklich gemeldet.

    Returns:
        ``(payload, quelle)`` mit ``quelle`` = ``"boxes"`` oder
        ``"ground_truth"``.
    """
    if not gt_path.exists():
        load_dataset(gt_path)  # wirft mit Hilfetext

    if not boxes_path.exists():
        gt_payload = load_dataset(gt_path)
        print(
            f"HINWEIS: {boxes_path.name} fehlt -- es werden ausschliesslich die "
            f"{gt_payload.get('n_samples', len(gt_payload['samples']))} "
            "Ground-Truth-Boxen angezeigt, nicht der vollstaendige Boxbestand. "
            "Dadurch erscheinen Seiten deutlich leerer, als sie sind.\n"
            "Vollstaendig neu erzeugen mit: python -m scripts.poc_textverify.dataset"
        )
        return gt_payload, "ground_truth"

    if boxes_path.stat().st_mtime < gt_path.stat().st_mtime:
        print(
            f"Warnung: {boxes_path.name} ist aelter als {gt_path.name} -- "
            "der Boxbestand ist evtl. veraltet. Neu erzeugen mit: "
            "python -m scripts.poc_textverify.dataset"
        )
    return json.loads(boxes_path.read_text(encoding="utf-8")), "boxes"


def _pick_evenly(items: list, k: int) -> list:
    """``k`` Elemente gleichmaessig ueber eine sortierte Liste.

    Deterministisch, damit eine Auswahl reproduzierbar ist. Bei ``k == 1``
    wird die Mitte genommen -- bei nach Boxzahl sortierter Eingabe also die
    typische Seite statt einer Randseite.
    """
    if k <= 0 or not items:
        return []
    if k >= len(items):
        return list(items)
    if k == 1:
        return [items[len(items) // 2]]
    step = (len(items) - 1) / (k - 1)
    return [items[round(i * step)] for i in range(k)]


def _doc_quotas(by_doc: dict[int, list], k: int) -> dict[int, int]:
    """Verteilt ``k`` Seitenplaetze auf die Dokumente.

    Solange die Anzahl reicht, bekommt jedes Dokument mindestens einen
    Platz; der Rest geht proportional zur Seitenzahl nach dem Verfahren der
    groessten Reste (damit nie ein Platz verlorengeht). Reichen die Plaetze
    nicht fuer jedes Dokument, entfaellt das Mindestkontingent und es wird
    rein proportional verteilt -- sonst wuerden die kleinen Dokumente die
    grossen verdrängen.
    """
    docs = sorted(by_doc)
    if k <= 0 or not docs:
        return {}
    total = sum(len(by_doc[d]) for d in docs)
    if not total:
        return {}

    if k >= len(docs):
        quotas = dict.fromkeys(docs, 1)
        rest = k - len(docs)
    else:
        quotas = dict.fromkeys(docs, 0)
        rest = k

    frac = {d: rest * len(by_doc[d]) / total for d in docs}
    for d in docs:
        quotas[d] += int(frac[d])

    # Guard gegen negativen Slice (float-Rundung); verlorene Plaetze gehen
    # an die groessten Nachkommareste.
    left = max(0, k - sum(quotas.values()))
    for d in sorted(docs, key=lambda d: (-(frac[d] % 1), d))[:left]:
        quotas[d] += 1

    # Dokumente ohne Platz nicht auffuehren -- die Aufruferliste soll nur
    # tatsaechlich bediente Dokumente enthalten.
    return {d: q for d, q in quotas.items() if q > 0}


def select_pages(
    groups: list[PageGroup], n: int, *, native_quota: int = 1
) -> list[PageGroup]:
    """Repraesentative Teilmenge der Seiten.

    Die geburtigen Seiten (Dokument 15) sind ohne Scanfehler und damit die
    Ausnahme -- hoechstens ``native_quota`` davon. Bei genau einem Platz
    wird die Seite mit der mittleren Boxzahl genommen, also die
    typische.

    Die Scans werden zweifach gestreut:

    1. **ueber die Dokumente** -- jedes mindestens einmal, wenn die Plaetze
       reichen, der Rest proportional zur Seitenzahl.
    2. **ueber die Boxzahl innerhalb des Dokuments** -- sortiert nach
       ``len(samples)`` gleichmaessig gepickt. Damit sind sowohl sehr
       sparsame Seiten (1-2 Boxen) als auch dichte (20+) in der Auswahl,
       waehrend eine rein gleichverteilte Auswahl nach ``document_page_id``
       die Dokumente als Blöcke zieht und die Boxzahl ignoriert.
    """
    native = [g for g in groups if g.document_id == NATIVE_DOCUMENT_ID]
    scans = [g for g in groups if g.document_id != NATIVE_DOCUMENT_ID]

    n_native = max(0, min(native_quota, n, len(native)))
    picked = _pick_evenly(sorted(native, key=lambda g: len(g.samples)), n_native)

    by_doc: dict[int, list[PageGroup]] = {}
    for g in sorted(scans, key=lambda g: (g.document_id, g.document_page_id)):
        by_doc.setdefault(g.document_id, []).append(g)

    for doc_id, quota in sorted(_doc_quotas(by_doc, n - n_native).items()):
        by_boxes = sorted(by_doc[doc_id], key=lambda g: len(g.samples))
        picked.extend(_pick_evenly(by_boxes, quota))

    return sorted(picked, key=lambda g: g.document_page_id)


def group_pages(
    payload: dict,
    *,
    page_ids: list[int] | None = None,
    n: int | None = None,
    native_quota: int = 1,
    documents: dict[str, str] | None = None,
) -> list[PageGroup]:
    """Fasst die Samples zu Seiten zusammen.

    Args:
        payload: Inhalt von ``boxes.json`` (oder ``dataset.json``).
        page_ids: Nur diese ``document_page_id``; ``None`` = Auswahl über ``n``.
        n: Anzahl repraesentativ verteilter Seiten, wenn ``page_ids`` fehlt.
        native_quota: Hoechstens so viele geburtige Seiten (Dokument 15).
        documents: Dokument-ID → PDF-Pfad; Vorgabe ist ``payload["documents"]``.
    """
    documents = documents if documents is not None else payload.get("documents", {})

    grouped: dict[tuple, PageGroup] = {}
    for s in payload["samples"]:
        key = (s["document_page_id"], s.get("ocr_width"), s.get("ocr_height"))
        if key not in grouped:
            pdf_rel = documents.get(str(s["document_id"]))
            if not pdf_rel:
                continue
            grouped[key] = PageGroup(
                document_page_id=s["document_page_id"],
                document_id=s["document_id"],
                pdf_path=Path(ROOT / pdf_rel),
                pdf_page=s["pdf_page"],
                ocr_width=s.get("ocr_width") or 0,
                ocr_height=s.get("ocr_height") or 0,
            )
        grouped[key].samples.append(s)

    groups = sorted(grouped.values(), key=lambda g: g.document_page_id)

    if page_ids:
        wanted = set(page_ids)
        groups = [g for g in groups if g.document_page_id in wanted]
        missing = wanted - {g.document_page_id for g in groups}
        if missing:
            print(f"Hinweis: nicht im Datensatz: {sorted(missing)}")
    elif n and n < len(groups):
        groups = select_pages(groups, n, native_quota=native_quota)

    return groups


def process_page(
    group: PageGroup,
    *,
    language: str,
    psm: int,
    page_text: str | None = None,
    draw_overlay: bool = True,
    threshold: float = DEFAULT_THRESHOLD,
    ink_weight: float = DEFAULT_INK_WEIGHT,
    trust_weight: float = DEFAULT_TRUST_WEIGHT,
) -> dict:
    """Erkennt die Wörter einer Seite, ordnet sie den BBoxen zu und prüft sie.

    Args:
        page_text: Vollstaendiger Seitentext des LLM (``ocr_results.text``).
            ``None`` = nur Deckung pruefen, keine Seitenabgleichung.
        draw_overlay: False spart das Zeichnen (Kalibrierung braucht nur Zahlen).
        threshold: Verdaechtigkeits-Schwelle des Pruefscores.
        ink_weight: Anteil der Tintenabweichung am Pruefscore.
        trust_weight: Wie stark die Tesseract-Konfidenz die Diskrepanz dämpft.

    Returns:
        Ergebnisdict, wie es in ``words.json`` geschrieben wird.

    Raises:
        FileNotFoundError: Wenn die PDF-Datei fehlt.
    """
    started = time.time()

    image = load_page_image(
        group.pdf_path, group.pdf_page, deskew_angle=group.deskew_angle
    )
    geometry = PageGeometry(
        page_width=image.width,
        page_height=image.height,
        ocr_width=group.ocr_width,
        ocr_height=group.ocr_height,
        deskew_angle=group.deskew_angle,
    )

    tess = page_words(image, language=language, psm=psm)
    words = tess.get("words") or []
    # Stabiler Seitenindex: erlaubt, Wörter zaehlen zu koennen, die in mehr
    # als einer BBox liegen (ueberlappende Boxen), ohne sie doppelt zu zaehlen.
    for i, w in enumerate(words):
        w["_i"] = i

    # Erster Durchgang: Geometrie, zugeordnete Wörter, Tintenmessung.
    boxes_out = []
    for s in group.samples:
        box_page = bbox_on_page(s.get("bbox_px"), geometry)
        hits = words_in_box(words, box_page) if box_page else []
        boxes_out.append(
            {
                "bbox_id": s["bbox_id"],
                "category": s["category"],
                "bbox_px_ocr": s.get("bbox_px"),
                "bbox_px_page": [round(v, 1) for v in box_page] if box_page else None,
                "llm_text": s.get("text"),
                "gt_text": s.get("gt_text"),
                "ref_sim": s.get("ref_sim"),
                "words": hits,
                "joined_text": join_words(hits),
                "agreement": agreement(
                    s.get("text") or "", join_words(hits), spaced=True
                ),
                "_dark": dark_pixels(image, box_page) if box_page else None,
                "_confs": [w["conf"] for w in hits if w.get("conf") is not None],
            }
        )

    # Zweiter Durchgang: Der Seitenbezug der Tintemetrik braucht erst alle
    # Einzelwerte, sonst wuerde die Medianbildung auf einer halben Seite
    # auf einem Ausreisser sitzen.
    for b in boxes_out:
        text = b.get("llm_text") or ""
        b["glyphs"] = glyph_count(text)
        b["ink_per_char"] = ink_per_char(b["_dark"], text)
    ink_ref = page_ink_reference(boxes_out)

    for b in boxes_out:
        b["verify"] = score_box(
            b.get("llm_text") or "",
            b["joined_text"],
            b["_confs"],
            dark=b["_dark"],
            ink_ref=ink_ref,
            ink_weight=ink_weight,
            trust_weight=trust_weight,
        )
        b["suspect"] = is_suspect(b["verify"], threshold)
        # Dunkle Pixel als Rohwert stehen lassen: Die Kalibrierung muss den
        # Score bei gepflanzten Fehlern neu rechnen, und dafuer braucht sie
        # den Zaehler, nicht das bereits durch die Zeichenzahl geteilte
        # Ergebnis.
        b["ink_dark"] = b.pop("_dark")
        b.pop("_confs")

    overlay = None
    if draw_overlay:
        overlay = render_overlay(
            image,
            [
                {
                    "box": b["bbox_px_page"],
                    "words": b["words"],
                    "label": b["bbox_id"],
                    "suspect": b["suspect"],
                    "score": (b["verify"] or {}).get("score"),
                }
                for b in boxes_out
            ],
            threshold=threshold,
        )

    covered = {w["_i"] for b in boxes_out for w in b["words"]}
    n_words = len(words)
    coverage = len(covered) / n_words if n_words else None
    tess_page = join_words(words)

    # Pruefung der GANZEN Seite als eine Box: Deckung sagt, wie viel der
    # Seite ueberhaupt eingekastelt ist; der Abgleich mit dem LLM-Seitentext
    # sagt, ob der Rest noch irgendwo im Ergebnis steht. Beides unabhaengig
    # davon, wie gut das LLM segmentiert hat -- genau das ist der Punkt bei
    # Seiten, auf denen nur wenige Boxen liegen.
    page_check = {
        "n_words": n_words,
        "n_words_in_bboxes": len(covered),
        "coverage": round(coverage, 4) if coverage is not None else None,
        "llm_page_text": page_text,
        "tesseract_page_text": tess_page,
        "agreement_page": (
            agreement(page_text, tess_page, spaced=True) if page_text else None
        ),
    }

    n_words_assigned = sum(len(b["words"]) for b in boxes_out)
    empty_boxes = [b["bbox_id"] for b in boxes_out if not b["words"]]
    suspects = [b["bbox_id"] for b in boxes_out if b["suspect"]]

    return {
        "document_page_id": group.document_page_id,
        "document_id": group.document_id,
        "pdf_path": str(group.pdf_path.relative_to(ROOT)),
        "pdf_page": group.pdf_page,
        "page_size": [image.width, image.height],
        "ocr_size": [group.ocr_width, group.ocr_height],
        "geometry_reliable": geometry.is_reliable,
        "aspect_deviation": round(geometry.aspect_deviation, 5),
        "deskew_angle": group.deskew_angle,
        "tesseract": {
            "language": language,
            "psm": psm,
            "n_words": tess.get("n_words"),
            "confidence": tess.get("confidence"),
            "processing_time_ms": tess.get("processing_time_ms"),
            "error": tess.get("error"),
        },
        "verify_params": {
            "threshold": threshold,
            "ink_weight": ink_weight,
            "trust_weight": trust_weight,
        },
        "ink_reference": round(ink_ref, 3) if ink_ref else None,
        "n_bboxes": len(boxes_out),
        "n_words_in_bboxes": n_words_assigned,
        "n_suspect": len(suspects),
        "page": page_check,
        "bbox_ids_without_words": empty_boxes,
        "suspect_bbox_ids": suspects,
        "bboxes": boxes_out,
        "wall_time_ms": int((time.time() - started) * 1000),
        "_overlay": overlay,
    }


def write_page(result: dict, out_dir: Path) -> Path:
    """Schreibt overlay.png (falls gezeichnet) und words.json, gibt den Ordner zurück."""
    page_dir = out_dir / str(result["document_page_id"])
    page_dir.mkdir(parents=True, exist_ok=True)

    if result.get("_overlay") is not None:
        result["_overlay"].save(page_dir / "overlay.png")

    serializable = {k: v for k, v in result.items() if k != "_overlay"}
    (page_dir / "words.json").write_text(
        json.dumps(serializable, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return page_dir


def print_summary(results: list[dict]) -> None:
    """Druckt die Übersicht. Platzhalter bleiben draußen.

    ``image``/``image_caption`` tragen als Erkennungstext ein Kennwort,
    keinen Inhalt - eine Übereinstimmung mit dem tatsächlich gelesenen
    Text darunter zu mitteln wäre Aussageverschleierung.
    """
    if not results:
        return

    def content_boxes(r: dict) -> list[dict]:
        return [b for b in r["bboxes"] if b["category"] != "placeholder"]

    def empty_boxes(r: dict) -> list[str]:
        return [b["bbox_id"] for b in content_boxes(r) if not b["words"]]

    print()
    print(
        f"{'Seite':>7} {'Boxen':>6} {'Platzh.':>8} {'Verd.':>6} {'Wörter':>7} "
        f"{'in Boxen':>9} {'Deckung':>8} {'Ø Konf':>7} {'Ø Aehnl.':>9} {'ms':>6}  "
        f"{'Hinweis'}"
    )
    print("-" * 108)
    for r in results:
        t = r["tesseract"]
        conf = t.get("confidence")
        conf_s = f"{conf:.2f}" if conf is not None else "  -"
        sims = [
            b["agreement"] for b in content_boxes(r) if b.get("agreement") is not None
        ]
        sim_s = f"{statistics.fmean(sims):.2f}" if sims else "  -"
        cov = (r.get("page") or {}).get("coverage")
        cov_s = f"{cov * 100:.0f}%" if cov is not None else "   -"
        n_ph = len(r["bboxes"]) - len(content_boxes(r))
        notes = []
        if not r["geometry_reliable"]:
            notes.append(f"Geometrie {r['aspect_deviation'] * 100:.1f}% daneben")
        if t.get("error"):
            notes.append(f"Tesseract: {t['error'][:30]}")
        if empty_boxes(r):
            notes.append(f"{len(empty_boxes(r))} Boxen ohne Wort")
        if cov is not None and cov < 0.8:
            notes.append(f"nur {cov * 100:.0f}% der Seite eingekastelt")
        if conf is not None and conf < 0.6:
            notes.append("Konfidenz niedrig")
        print(
            f"{r['document_page_id']:>7} {r['n_bboxes']:>6} {n_ph:>8} "
            f"{r.get('n_suspect', 0):>6} "
            f"{t.get('n_words') or 0:>7} {r['n_words_in_bboxes']:>9} "
            f"{cov_s:>8} {conf_s:>7} {sim_s:>9} {r['wall_time_ms']:>6}  "
            f"{'; '.join(notes)}"
        )

    totals = [r["tesseract"].get("n_words") or 0 for r in results]
    all_sims = [
        b["agreement"]
        for r in results
        for b in content_boxes(r)
        if b.get("agreement") is not None
    ]
    coverages = [
        r["page"]["coverage"] for r in results if r["page"].get("coverage") is not None
    ]
    page_agrs = [
        r["page"]["agreement_page"]
        for r in results
        if r["page"].get("agreement_page") is not None
    ]
    all_empty = [empty_boxes(r) for r in results]
    print("-" * 108)
    print(
        f"{len(results)} Seiten, {sum(totals)} Wörter insgesamt, "
        f"{sum(r['n_bboxes'] for r in results)} BBoxen ausgewertet"
    )
    if coverages:
        print(
            f"Deckung der Seite durch BBoxen: Ø {statistics.fmean(coverages):.1%}, "
            f"Median {statistics.median(coverages):.1%}, "
            f"< 80%: {sum(1 for c in coverages if c < 0.8)} von {len(coverages)} Seiten"
        )
    if page_agrs:
        print(
            f"Abgleich ganze Seite (LLM-Seitentext vs. Tesseract): "
            f"Ø {statistics.fmean(page_agrs):.3f}, "
            f"Median {statistics.median(page_agrs):.3f}, "
            f"< 0,80: {sum(1 for a in page_agrs if a < 0.8)}"
        )
    if all_sims:
        print(
            f"Übereinstimmung ohne Platzhalter (n={len(all_sims)} Boxen): "
            f"Ø {statistics.fmean(all_sims):.3f}, "
            f"Median {statistics.median(all_sims):.3f}, "
            f"< 0,80: {sum(1 for s in all_sims if s < 0.8)}"
        )
    n_empty = sum(len(x) for x in all_empty)
    if n_empty:
        print(
            f"Boxen ohne zugeordnetes Wort: {n_empty} "
            f"(von {sum(r['n_bboxes'] for r in results)}; "
            f"Platzhalter mit Bildinhalt ohne Text sind normal)"
        )
    print_ranking(results)


def print_ranking(results: list[dict], *, limit: int = 10) -> list[dict]:
    """Druckt die hoechsten Pruefscores -- die Boxen, die ein Mensch zuerst ansehen muss.

    Returns:
        Die vollstaendige Rangliste (nicht nur die ausgegebenen Zeilen).
    """
    if not results:
        return []
    params = results[0].get("verify_params") or {}
    threshold = params.get("threshold", DEFAULT_THRESHOLD)
    ranked = rank_boxes(results, threshold=threshold)
    suspects = [r for r in ranked if r["suspect"]]
    undecidable = sum(
        1
        for r in results
        for b in r["bboxes"]
        if not (b.get("verify") or {}).get("decidable")
    )
    print(
        f"Prüfscore (Schwelle {threshold:g}): {len(suspects)} von {len(ranked)} "
        f"entscheidbaren Boxen auffaellig"
        + (
            f", {undecidable} ohne Tesseract-Wort nicht beurteilbar"
            if undecidable
            else ""
        )
    )
    if not suspects:
        return ranked

    print(
        f"  {'Score':>6} {'Seite':>7} {'Box':>7} {'Wort':>6} {'Konf':>5} "
        f"{'Tinte':>6}  {'Felder'}"
    )
    for r in suspects[:limit]:
        counts = r.get("counts") or {}
        field = (
            f"{counts.get('mismatch', 0)} abw., {counts.get('missing', 0)} fehlt, "
            f"{counts.get('extra', 0)} extra"
        )
        conf = r.get("mean_conf")
        ink = r.get("ink_rel")
        print(
            f"  {r['score']:>6.3f} {r['document_page_id']:>7} {r['bbox_id']:>7} "
            f"{(r.get('word_sim') or 0):>6.3f} "
            f"{f'{conf:.2f}' if conf is not None else '  -':>5} "
            f"{f'{ink:.2f}' if ink is not None else '  -':>6}  {field}"
        )
        print(f"          LLM: {r['llm_text']}")
        print(f"          OCR: {r['tess_text']}")
        detail = format_errors(r.get("errors") or [])
        if detail:
            print(f"          Unterschiede: {detail}")
    if len(suspects) > limit:
        print(f"  ... und {len(suspects) - limit} weitere")
    return ranked


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m scripts.poc_textverify",
        description="Wortlokalisierung, Überlagerung und Prüfscore (Phase 1+2).",
    )
    parser.add_argument(
        "--pages",
        type=str,
        default=None,
        help="document_page_id, kommagetrennt (z. B. 1236,1300)",
    )
    parser.add_argument(
        "--n",
        type=int,
        default=10,
        help="Anzahl repraesentativ verteilter Seiten (Standard 10)",
    )
    parser.add_argument(
        "--native",
        type=int,
        default=1,
        help=(
            "hoechstens so viele geburtige Seiten aus Dokument 15 "
            "(Standard 1, 0 = keine; die sind ohne Scanfehler)"
        ),
    )
    parser.add_argument(
        "--all", action="store_true", help="alle Seiten des Datensatzes verarbeiten"
    )
    parser.add_argument("--dataset", type=Path, default=OUT_PATH)
    parser.add_argument(
        "--boxes",
        type=Path,
        default=BOXES_PATH,
        help="vollstaendiger Boxbestand (Cache aus der Datenbank)",
    )
    parser.add_argument("--out", type=Path, default=OUT_DIR)
    parser.add_argument("--lang", default="deu+eng", help="Tesseract-Sprachen")
    parser.add_argument(
        "--psm",
        type=int,
        default=3,
        help="Page Segmentation Mode (3=auto, Standard; 6 wie Bestandscode)",
    )
    parser.add_argument(
        "--threshold",
        type=float,
        default=DEFAULT_THRESHOLD,
        help=(
            "ab welchem Pruefscore eine Box als auffaellig gilt "
            f"(Standard {DEFAULT_THRESHOLD}; Richtwert aus "
            "python -m scripts.poc_textverify.calibrate)"
        ),
    )
    parser.add_argument(
        "--ink-weight",
        type=float,
        default=DEFAULT_INK_WEIGHT,
        help="Anteil der Tintenabweichung am Pruefscore",
    )
    parser.add_argument(
        "--trust-weight",
        type=float,
        default=DEFAULT_TRUST_WEIGHT,
        help="wie stark die Tesseract-Konfidenz die Diskrepanz daempft",
    )
    args = parser.parse_args(argv)

    payload, quelle = load_payload(args.dataset, args.boxes)
    if quelle == "ground_truth":
        print(
            f"HINWEIS: {args.boxes.name} fehlt -- es werden ausschliesslich die "
            f"{payload.get('n_samples', len(payload['samples']))} Ground-Truth-"
            "Boxen angezeigt, nicht der vollstaendige Boxbestand. Dadurch "
            "erscheinen Seiten deutlich leerer, als sie sind.\n"
            "Vollstaendig neu erzeugen mit: python -m scripts.poc_textverify.dataset"
        )

    page_texts: dict[str, str] = {}
    page_text_path = args.dataset.with_name("page_text.json")
    if page_text_path.exists():
        page_texts = json.loads(page_text_path.read_text(encoding="utf-8"))

    page_ids = None
    if args.pages:
        page_ids = [int(p) for p in args.pages.split(",") if p.strip()]

    groups = group_pages(
        payload,
        page_ids=page_ids,
        n=None if args.all else args.n,
        native_quota=args.native,
    )
    if not groups:
        print("Keine Seiten ausgewählt.")
        return 1

    per_doc: dict[int, int] = {}
    for g in groups:
        per_doc[g.document_id] = per_doc.get(g.document_id, 0) + 1
    boxes_total = sum(len(g.samples) for g in groups)
    print(
        f"{len(groups)} Seite(n) mit {boxes_total} Boxen verarbeiten "
        f"({'vollstaendiger Boxbestand' if quelle == 'boxes' else 'nur Ground Truth'})"
    )
    print(
        "  Auswahl nach Dokument: "
        + ", ".join(f"{d}:{n}" for d, n in sorted(per_doc.items()))
    )

    results: list[dict] = []
    for i, group in enumerate(groups, 1):
        print(
            f"  [{i}/{len(groups)}] document_page {group.document_page_id} "
            f"(Dok {group.document_id}, PDF-Seite {group.pdf_page}, "
            f"{len(group.samples)} Boxen)",
            end="",
            flush=True,
        )
        try:
            result = process_page(
                group,
                language=args.lang,
                psm=args.psm,
                page_text=page_texts.get(str(group.document_page_id)),
                threshold=args.threshold,
                ink_weight=args.ink_weight,
                trust_weight=args.trust_weight,
            )
        except FileNotFoundError as exc:
            print(f" -> uebersprungen: {exc}")
            continue
        page_dir = write_page(result, args.out)
        print(
            f" -> {result['tesseract'].get('n_words') or 0} Wörter, "
            f"{result['n_bboxes']} Boxen, {result['wall_time_ms']} ms "
            f"-> {page_dir.relative_to(ROOT)}"
        )
        results.append(result)

    print_summary(results)
    if results:
        ranked = rank_boxes(results, threshold=args.threshold)
        report = {
            "threshold": args.threshold,
            "ink_weight": args.ink_weight,
            "trust_weight": args.trust_weight,
            "n_boxes": len(ranked),
            "n_suspect": sum(1 for r in ranked if r["suspect"]),
            "boxes": ranked,
        }
        (args.out / "verify.json").write_text(
            json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        print(f"\nSichtprüfung: {args.out}/<document_page_id>/overlay.png")
        print(f"Rangliste:    {args.out}/verify.json")
    return 0


if __name__ == "__main__":
    sys.exit(main())
