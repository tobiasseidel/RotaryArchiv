"""Prueft die Deutung von ``bboxes.bbox_pixel`` reproduzierbar.

Aufruf::

    python -m scripts.poc_textverify.coords_check
    python -m scripts.poc_textverify.coords_check --tesseract   # langsamer

Zwei voneinander unabhaengige Verfahren:

**1. Geometrie gegen den PDF-Textlayer (Standard, ohne Tesseract)**

Fuer jede ``OLLAMA_VISION``-Box von Dokument 15 werden die nativen Woerter
des Textlayers nach beiden Deutungen zugewiesen und die Uebereinstimmung
zwischen Erkennung und zugewiesenem Text gemessen. Die Ground Truth wird
hier *nicht* ueber Textalignment gebildet -- genau das waere zirkulaer.

**2. Ausschnittstest mit Tesseract (``--tesseract``)**

Beide Varianten ausschneiden, mit Tesseract lesen und gegen den in der DB
gespeicherten Boxtext messen. Der Boxtext stammt vom LLM, das die ganze
Seite sah, und ist damit unabhaengig vom Ausschnitt -- der Test ist also
nicht zirkulaer. Erwartungsbild: bei der falschen Deutung fehlen jeweils
die Zeilenanfaenge, weil die Box nach rechts verrueckt ist.

Ergebnis der Feststellung (2026-10-03): Deutung ``0-1000`` gewinnt
214:2 geometrisch und 10:0 bzw. 16:2 beim Ausschnittstest.
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys

from scripts.poc_textverify.dataset import (
    NATIVE_DOCUMENT_ID,
    ROOT,
    _connect,
    extract_native_words,
    overlap_words,
)
from scripts.poc_textverify.textalign import agreement

# Hypothesen: Name -> False (Wert sind Pixel) / True (Wert auf 0-1000-Raster)
HYPOTHESES = (
    ("A  bbox_pixel als Pixel", False),
    ("B  bbox_pixel auf 0-1000-Raster", True),
)


def _to_pixels(raw: list[float], iw: int, ih: int, grid: bool) -> list[float]:
    """``grid=True`` -> Umrechnung vom 0-1000-Raster, sonst Rohwerte."""
    if not grid:
        return [float(v) for v in raw]
    return [v / 1000.0 * d for v, d in zip(raw, (iw, ih, iw, ih), strict=False)]


def geometric_check(limit: int | None = None) -> bool:
    """Vergleicht beide Deutungen gegen den PDF-Textlayer. True wenn B gewinnt."""
    con = _connect()
    doc = con.execute(
        "select file_path from documents where id=?", (NATIVE_DOCUMENT_ID,)
    ).fetchone()
    pdf = ROOT / doc["file_path"].replace("\\", "/")

    rows = con.execute(
        "select b.id, b.text, b.bbox_pixel, o.image_width, o.image_height, "
        "p.page_number "
        "from bboxes b "
        "join ocr_results o on o.id = b.ocr_result_id "
        "join document_pages p on p.id = o.document_page_id "
        "where o.document_id=? and o.source='OLLAMA_VISION' and b.box_type='ocr' "
        "order by p.page_number, b.id",
        (NATIVE_DOCUMENT_ID,),
    ).fetchall()
    con.close()
    if limit:
        rows = rows[:limit]

    page_cache: dict[int, tuple] = {}
    scores: dict[bool, dict[int, float]] = {True: {}, False: {}}

    for r in rows:
        pn = r["page_number"]
        if pn not in page_cache:
            page_cache[pn] = extract_native_words(pdf, pn)
        words, pt_w, pt_h = page_cache[pn]
        iw, ih = r["image_width"], r["image_height"]
        if not words or not pt_w or not iw or not ih:
            continue

        sx, sy = iw / pt_w, ih / pt_h
        try:
            raw = json.loads(r["bbox_pixel"])
        except (ValueError, TypeError):
            continue

        for _, grid in HYPOTHESES:
            box = _to_pixels(raw, iw, ih, grid)
            hits = overlap_words(words, box, sx, sy)
            if not hits:
                continue
            sim = agreement(
                r["text"] or "", " ".join(w.text for w in hits), spaced=True
            )
            if sim is not None:
                scores[grid][r["id"]] = sim

    print("=== 1. Geometrie gegen den PDF-Textlayer (Dokument 15) ===")
    won = {}
    for name, grid in HYPOTHESES:
        vals = list(scores[grid].values())
        if not vals:
            print(f"  {name}: keine auswertbaren Boxen")
            continue
        ge95 = sum(1 for v in vals if v >= 0.95)
        won[grid] = len(vals)
        print(f"  {name}")
        print(f"      Boxen mit GT : {len(vals)}")
        print(f"      Median        : {statistics.median(vals):.3f}")
        print(f"      >= 95 %       : {ge95:4d}  ({100 * ge95 / len(vals):.1f} %)")

    common = set(scores[True]) & set(scores[False])
    better_b = sum(1 for k in common if scores[True][k] > scores[False][k] + 0.02)
    better_a = sum(1 for k in common if scores[False][k] > scores[True][k] + 0.02)
    print(
        f"  Paarvergleich ({len(common)} Boxen): 0-1000 besser {better_b}, "
        f"Pixel besser {better_a}"
    )
    print(f"  -> Favorit: {'B (0-1000)' if better_b >= better_a else 'A (Pixel)'}")
    return better_b >= better_a


def tesseract_check(limit: int = 18) -> bool:
    """Ausschnittstest. True wenn B (0-1000) gewinnt."""
    import pytesseract
    from PIL import Image

    from src.rotary_archiv.config import settings
    from src.rotary_archiv.utils.pdf_utils import extract_page_as_image
    from scripts.poc_textverify.textalign import is_placeholder, similarity

    if settings.tesseract_cmd and settings.tesseract_cmd != "tesseract":
        pytesseract.pytesseract.tesseract_cmd = settings.tesseract_cmd

    def f1(expected: str, read: str) -> float:
        prec = similarity(read, expected, spaced=True)
        rec = similarity(expected, read, spaced=True)
        if not prec or not rec:
            return 0.0
        return 2 * prec * rec / (prec + rec)

    def crop(img, box, padding: int = 5):
        w, h = img.size
        x1, y1, x2, y2 = (float(v) for v in box)
        x1, x2 = sorted((x1, x2))
        y1, y2 = sorted((y1, y2))
        left = max(0, min(w, int(x1) - padding))
        top = max(0, min(h, int(y1) - padding))
        right = max(0, min(w, int(x2) + padding))
        bottom = max(0, min(h, int(y2) + padding))
        if right - left < 6 or bottom - top < 6:
            return None
        return img.crop((left, top, right, bottom))

    con = _connect()
    doc = con.execute(
        "select file_path from documents where id=?", (NATIVE_DOCUMENT_ID,)
    ).fetchone()
    pdf = ROOT / doc["file_path"].replace("\\", "/")
    rows = con.execute(
        "select b.id, b.text, b.bbox_pixel, o.image_width, o.image_height, "
        "p.page_number "
        "from bboxes b "
        "join ocr_results o on o.id = b.ocr_result_id "
        "join document_pages p on p.id = o.document_page_id "
        "where o.document_id=? and o.source='OLLAMA_VISION' and b.box_type='ocr' "
        "and length(b.text) > 25 order by p.page_number, b.id limit ?",
        (NATIVE_DOCUMENT_ID, limit),
    ).fetchall()
    con.close()

    print("\n=== 2. Ausschnittstest mit Tesseract ===")
    print(f"  Version: {pytesseract.get_tesseract_version()}")
    counts = {"A": 0, "B": 0, "-": 0}
    sum_a = sum_b = 0.0
    n = 0
    cache: dict[int, Image.Image] = {}

    for r in rows:
        text = (r["text"] or "").strip()
        if is_placeholder(text):
            continue
        pn = r["page_number"]
        if pn not in cache:
            img = extract_page_as_image(pdf, pn, dpi=200)
            cache[pn] = img.resize(
                (r["image_width"], r["image_height"]), Image.LANCZOS
            ).convert("RGB")
        img = cache[pn]
        raw = json.loads(r["bbox_pixel"])
        box_a = _to_pixels(raw, img.width, img.height, grid=False)
        box_b = _to_pixels(raw, img.width, img.height, grid=True)
        ca, cb = crop(img, box_a), crop(img, box_b)
        if ca is None or cb is None:
            continue

        ta = pytesseract.image_to_string(ca, lang="deu+eng").strip()
        tb = pytesseract.image_to_string(cb, lang="deu+eng").strip()
        sa, sb = f1(text, ta), f1(text, tb)
        n += 1
        sum_a += sa
        sum_b += sb
        if abs(sa - sb) < 0.03:
            counts["-"] += 1
        elif sa > sb:
            counts["A"] += 1
        else:
            counts["B"] += 1

    if not n:
        print("  keine auswertbaren Boxen")
        return True
    print(f"  Boxen getestet : {n}")
    print(f"  A (Pixel) besser: {counts['A']}   (Ø F1 {sum_a / n:.3f})")
    print(f"  B (0-1000) besser: {counts['B']}   (Ø F1 {sum_b / n:.3f})")
    print(f"  unentschieden  : {counts['-']}")
    return counts["B"] >= counts["A"]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--tesseract",
        action="store_true",
        help="zusaetzlich den langsamen Ausschnittstest laufen lassen",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=None,
        help="maximale Anzahl Boxen (nur Geometrie-Test)",
    )
    args = parser.parse_args()

    ok = geometric_check(args.limit)
    if args.tesseract:
        ok = tesseract_check() and ok

    print("\nErwartet: Deutung '0-1000' gewinnt.")
    print(f"Ergebnis: {'BESTAETIGT' if ok else 'WIDERLEGT'}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
