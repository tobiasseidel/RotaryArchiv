"""Sichtpruefung: markierte Boxen als Scan-Ausschnitt mit allen Texten (Phase 2).

Der Pruefscore markiert Boxen, das Overlay zeigt sie magenta -- aber ob die
Markierung **berechtigt** ist, entscheidet sich erst, wenn man den Ausschnitt
neben den Texten sieht. Genau das baut dieses Skript: eine HTML-Datei, in der
je Box stehen

* der Ausschnitt aus dem Originalscan,
* der LLM-Text (der zu pruefende),
* die Tesseract-Lesung derselben Box,
* die Ground Truth, falls vorhanden,
* die Einzelwerte des Pruefscores und die erkannten Unterschiede,

zuzueglich zweier Urteilsknopfe pro Box ("berechtigt" / "Fehlalarm"). Das
Urteil landet im localStorage des Browsers, damit sich die Sichtpruefung
fortsetzen laesst, ohne dass eine Ergebnisdatei gepflegt werden muss.

Aufruf::

    venv/Scripts/python -m scripts.poc_textverify
    venv/Scripts/python -m scripts.poc_textverify.report
    venv/Scripts/python -m scripts.poc_textverify.report --all --limit 100

Liest ``verify.json`` (Rangliste aus ``run``) und je Seite ``<seite>/words.json``
(Ausschnittkoordinaten). Schreibt ``report.html`` und die Ausschnitte unter
``report/crops/`` nach ``data/poc/textverify/``.
"""

from __future__ import annotations

import argparse
import html
import json
import sys
from pathlib import Path

from PIL import Image, ImageDraw

from scripts.poc_textverify.calibrate import CLEAN_CATEGORIES
from scripts.poc_textverify.dataset import ROOT
from scripts.poc_textverify.overlay import BBOX_COLOR, SUSPECT_COLOR, crop_box
from scripts.poc_textverify.wordloc import load_page_image

OUT_DIR = Path(ROOT / "data" / "poc" / "textverify")
DEFAULT_VERIFY = OUT_DIR / "verify.json"
DEFAULT_OUT = OUT_DIR / "report.html"

# Ausschnitte breiter als dieser Wert bleiben unveraendert (der Browser
# verkleinert alles, was breiter als die Spalte ist, ohnehin wieder);
# schmale Boxen werden auf FILL_WIDTH hochskaliert, damit alle Ausschnitte
# auf dem Bildschirm dieselbe Textgroesse haben.
FILL_MIN_WIDTH = 900
FILL_WIDTH = 1400
MAX_SCALE = 4

# Rand um die Box, als Anteil der Boxhoehe -- so bleibt die Zeile drumherum
# stehen, an der man sonst nicht sieht, ob die Box am richtigen Ort liegt.
CROP_PAD_RATIO = 0.4

# Statusbezeichnungen der Wortalignment-Fehler (siehe align.py).
STATUS_LABEL = {
    "match": "stimmt",
    "mismatch": "weichen ab",
    "missing": "Tesseract liest es, LLM nicht",
    "extra": "LLM behauptet es, Tesseract liest es nicht",
}


# ------------------------------------------------------------- Datenzugriff


class PageArtifacts:
    """``words.json`` und Seitenbild einer Seite, jeweils nur einmal geladen."""

    def __init__(self, out_dir: Path):
        self.out_dir = out_dir
        self._words: dict[int, dict | None] = {}
        self._images: dict[int, Image.Image | None] = {}

    def words(self, page_id: int) -> dict | None:
        if page_id not in self._words:
            path = self.out_dir / str(page_id) / "words.json"
            self._words[page_id] = (
                json.loads(path.read_text(encoding="utf-8")) if path.exists() else None
            )
        return self._words[page_id]

    def image(self, page_id: int) -> Image.Image | None:
        if page_id in self._images:
            return self._images[page_id]
        meta = self.words(page_id)
        image = None
        pdf_rel = (meta or {}).get("pdf_path")
        if pdf_rel and meta.get("pdf_page"):
            try:
                image = load_page_image(
                    ROOT / pdf_rel,
                    meta["pdf_page"],
                    deskew_angle=meta.get("deskew_angle"),
                )
            except (FileNotFoundError, OSError, KeyError) as exc:
                print(f"  Hinweis: Seitenbild Seite {page_id} nicht lesbar: {exc}")
        self._images[page_id] = image
        return image

    def bbox(self, page_id: int, bbox_id) -> dict | None:
        meta = self.words(page_id)
        if not meta:
            return None
        for b in meta.get("bboxes") or []:
            if b.get("bbox_id") == bbox_id:
                return b
        return None


def make_crop(
    image: Image.Image, box: list[float], *, suspect: bool
) -> Image.Image | None:
    """Ausschnitt um eine Box, passend skaliert und mit Rahmen in Boxfarbe."""
    if not box or len(box) != 4:
        return None
    height = abs(float(box[3]) - float(box[1]))
    pad = max(6, round(height * CROP_PAD_RATIO))
    crop = crop_box(image, box, padding=pad)
    if crop is None:
        return None

    # Nur hochskalieren, nie verkleinern; breite Ausschnitte bleiben, was sie
    # sind, weil die Anzeige ohnehin auf die Spaltenbreite begrenzt ist.
    factor = (
        min(MAX_SCALE, FILL_WIDTH / max(1, crop.width))
        if crop.width < FILL_MIN_WIDTH
        else 1.0
    )
    if factor > 1:
        crop = crop.resize(
            (round(crop.width * factor), round(crop.height * factor)), Image.LANCZOS
        )

    draw = ImageDraw.Draw(crop)
    draw.rectangle(
        [0, 0, crop.width - 1, crop.height - 1],
        outline=SUSPECT_COLOR if suspect else BBOX_COLOR,
        width=4,
    )
    return crop


def write_crop(crop: Image.Image, crops_dir: Path, page_id: int, bbox_id) -> str:
    crops_dir.mkdir(parents=True, exist_ok=True)
    name = f"p{page_id}_b{bbox_id}.png"
    crop.save(crops_dir / name)
    return f"report/crops/{name}"


# ------------------------------------------------------------------ HTML

CSS = """
:root { color-scheme: light; }
* { box-sizing: border-box; }
body { margin: 0; font: 15px/1.45 system-ui, sans-serif; background: #f4f4f4; color: #161616; }
header.bar { position: sticky; top: 0; z-index: 10; background: #1d1d1f; color: #f5f5f7;
  padding: 10px 18px; display: flex; gap: 18px; align-items: baseline; flex-wrap: wrap; }
header.bar h1 { font-size: 16px; margin: 0; font-weight: 600; }
header.bar .meta { font-size: 13px; opacity: .85; }
header.bar .counter { margin-left: auto; font-size: 14px; font-variant-numeric: tabular-nums; }
main { padding: 18px; display: grid; gap: 16px; }
.card { background: #fff; border: 1px solid #d8d8d8; border-radius: 8px; padding: 14px 16px; }
.card.suspect { border-left: 6px solid #ff008c; }
.card.plain { border-left: 6px solid #005aff; }
.card > .head { display: flex; gap: 12px; align-items: center; flex-wrap: wrap; }
.score { font: 600 18px/1 ui-monospace, monospace; padding: 5px 9px; border-radius: 6px;
  background: #ffe3f1; color: #a1005c; }
.score.low { background: #e8eefb; color: #123a86; }
.card h2 { font-size: 15px; margin: 0; }
.tag { font-size: 12px; padding: 2px 7px; border-radius: 999px; background: #ececec; color: #444; }
.tag.warn { background: #fff0d6; color: #8a5300; }
img.crop { display: block; margin-top: 12px; max-width: 100%; height: auto;
  border-radius: 4px; background: #fff; }
.texts { display: grid; gap: 10px; margin-top: 12px; grid-template-columns: repeat(auto-fit, minmax(260px, 1fr)); }
.texts h3 { font-size: 12px; text-transform: uppercase; letter-spacing: .04em; color: #666; margin: 0 0 4px; }
.texts p { margin: 0; padding: 8px 10px; background: #f7f7f7; border-radius: 5px;
  font: 14px/1.4 ui-monospace, "Cascadia Mono", monospace; white-space: pre-wrap; word-break: break-word; }
.texts p.gt { background: #eef7ee; }
dl.metrics { display: flex; flex-wrap: wrap; gap: 6px 18px; margin: 12px 0 0; font-size: 13px; }
dl.metrics div { display: flex; gap: 6px; }
dl.metrics dt { color: #777; }
dl.metrics dd { margin: 0; font-family: ui-monospace, monospace; }
ul.errors { margin: 10px 0 0; padding-left: 18px; font-size: 13px; }
ul.errors li { font-family: ui-monospace, monospace; }
.verdict { margin-top: 12px; display: flex; gap: 16px; align-items: center; font-size: 14px; }
.verdict label { display: flex; gap: 6px; align-items: center; cursor: pointer; }
.verdict input { width: 16px; height: 16px; }
a { color: #0a58d0; }
.foot { font-size: 12px; color: #777; padding: 0 18px 30px; }
"""

JS = """
const KEY = "textverify-verdicts";
const store = JSON.parse(localStorage.getItem(KEY) || "{}");

function update() {
  const cards = document.querySelectorAll("[data-key]");
  let done = 0, ok = 0;
  cards.forEach((card) => {
    const v = store[card.dataset.key];
    card.querySelectorAll("input[type=radio]").forEach((r) => {
      r.checked = r.value === v;
    });
    if (v) { done++; if (v === "ok") ok++; }
  });
  document.getElementById("counter").textContent =
    `${done} von ${cards.length} bewertet · ${ok} berechtigt · ${done - ok} Fehlalarme`;
}

document.addEventListener("change", (ev) => {
  const radio = ev.target;
  if (!radio.matches("input[type=radio]")) return;
  const card = radio.closest("[data-key]");
  if (!card) return;
  store[card.dataset.key] = radio.value;
  localStorage.setItem(KEY, JSON.stringify(store));
  update();
});

document.getElementById("reset").addEventListener("click", () => {
  if (!confirm("Alle Urteile zuruecksetzen?")) return;
  Object.keys(store).forEach((k) => delete store[k]);
  localStorage.setItem(KEY, JSON.stringify(store));
  update();
});

update();
"""


def esc(value) -> str:
    return html.escape("" if value is None else str(value))


def metric(label: str, value) -> str:
    if value is None:
        return ""
    return f"<div><dt>{esc(label)}</dt><dd>{esc(value)}</dd></div>"


def card_html(
    row: dict,
    *,
    crop_src: str | None,
    gt_text: str | None,
    crop_note: str | None = None,
) -> str:
    page_id = row["document_page_id"]
    bbox_id = row["bbox_id"]
    suspect = bool(row.get("suspect"))
    score = row.get("score")
    category = row.get("category") or ""
    known_ok = category in CLEAN_CATEGORIES and gt_text == (row.get("llm_text") or "")

    tags = [f'<span class="tag">{esc(category)}</span>']
    if known_ok:
        tags.append(
            '<span class="tag warn">bekannt korrekt &rarr; Markierung = Fehlalarm</span>'
        )
    if not suspect:
        tags.append('<span class="tag">nicht markiert</span>')

    counts = row.get("counts") or {}
    metrics = "".join(
        [
            metric("Wort-Aehnlichkeit", row.get("word_sim")),
            metric("Zeichen-Aehnlichkeit", row.get("char_sim")),
            metric("Tesseract-Konf.", row.get("mean_conf")),
            metric("Treffer", counts.get("match")),
            metric("Abweichend", counts.get("mismatch")),
            metric("Im LLM fehlend", counts.get("missing")),
            metric("Vom LLM zugegeben", counts.get("extra")),
            metric("Tinte (rel.)", row.get("ink_rel")),
        ]
    )

    errors = "".join(
        "<li>{status}: <b>{tess}</b> &harr; <b>{llm}</b> (sim {sim})</li>".format(
            status=esc(STATUS_LABEL.get(e.get("status"), e.get("status"))),
            tess=esc(e.get("tess")) if e.get("tess") else "&mdash;",
            llm=esc(e.get("llm")) if e.get("llm") else "&mdash;",
            sim=esc(e.get("sim")),
        )
        for e in row.get("errors") or []
    )

    if crop_src:
        picture = f'<img class="crop" src="{esc(crop_src)}" alt="Ausschnitt Seite {page_id} Box {esc(bbox_id)}" loading="lazy">'
    else:
        picture = (
            f'<p class="crop-note">{esc(crop_note or "kein Ausschnitt verfuegbar")}</p>'
        )

    key = f"{page_id}:{bbox_id}"
    score_txt = f"{score:.3f}" if score is not None else "&ndash;"
    score_cls = "score" if suspect else "score low"
    return f"""
<article class="card {'suspect' if suspect else 'plain'}" data-key="{esc(key)}">
  <div class="head">
    <span class="{score_cls}">{score_txt}</span>
    <h2>Seite {esc(page_id)} &middot; Box {esc(bbox_id)}</h2>
    {''.join(tags)}
    <a href="{esc(page_id)}/overlay.png" target="_blank">ganze Seite (Overlay)</a>
  </div>
  {picture}
  <div class="texts">
    <div><h3>LLM-Text (zu pruefen)</h3><p>{esc(row.get('llm_text'))}</p></div>
    <div><h3>Tesseract liest</h3><p>{esc(row.get('tess_text'))}</p></div>
    <div><h3>Ground Truth</h3><p class="gt">{esc(gt_text) if gt_text else 'nicht vorhanden'}</p></div>
  </div>
  <dl class="metrics">{metrics}</dl>
  <ul class="errors">{errors}</ul>
  <div class="verdict">
    <span>Urteil:</span>
    <label><input type="radio" name="v_{esc(key)}" value="ok"> berechtigt</label>
    <label><input type="radio" name="v_{esc(key)}" value="fp"> Fehlalarm</label>
  </div>
</article>"""


def build_html(
    rows: list[dict], *, params: dict, words_dir: Path, html_path: Path
) -> str:
    artifacts = PageArtifacts(words_dir)
    # Ausschnitte neben die HTML-Datei legen, dann gilt der relative Link.
    crops_dir = html_path.parent / "report" / "crops"
    cards: list[str] = []
    missing = 0

    for row in rows:
        page_id = row["document_page_id"]
        bbox_id = row["bbox_id"]
        bbox = artifacts.bbox(page_id, bbox_id)
        gt_text = (bbox or {}).get("gt_text")

        crop_src = None
        note = None
        if bbox and bbox.get("bbox_px_page"):
            image = artifacts.image(page_id)
            if image is None:
                note = "Seitenbild nicht lesbar"
            else:
                crop = make_crop(
                    image, bbox["bbox_px_page"], suspect=bool(row.get("suspect"))
                )
                if crop is not None:
                    crop_src = write_crop(crop, crops_dir, page_id, bbox_id)
                else:
                    note = "Box liegt ausserhalb des Seitenbildes"
        else:
            note = "keine Pixelkoordinaten in words.json"
        if crop_src is None:
            missing += 1

        cards.append(card_html(row, crop_src=crop_src, gt_text=gt_text, crop_note=note))

    n_suspect = sum(1 for r in rows if r.get("suspect"))
    meta = " · ".join(
        f"{k} {v}"
        for k, v in (
            ("Schwelle", params.get("threshold")),
            ("ink_weight", params.get("ink_weight")),
            ("trust_weight", params.get("trust_weight")),
        )
        if v is not None
    )

    return f"""<!DOCTYPE html>
<html lang="de">
<head>
<meta charset="utf-8">
<title>Sichtpruefung Pruefscore</title>
<style>{CSS}</style>
</head>
<body>
<header class="bar">
  <h1>Sichtpruefung Pruefscore</h1>
  <span class="meta">{len(rows)} Boxen, davon {n_suspect} markiert &middot; {esc(meta)}</span>
  <span class="counter" id="counter"></span>
  <button id="reset" type="button">Urteile zuruecksetzen</button>
</header>
<main>
{''.join(cards)}
</main>
<p class="foot">
Ausschnitte unter <code>data/poc/textverify/report/crops/</code>, Ganze-Seiten-Ansichten unter
<code>data/poc/textverify/&lt;seite&gt;/overlay.png</code>.
Urteile liegen nur im Browser (localStorage) und verschwinden, wenn der Cache geleert wird.
{missing} Boxen ohne Ausschnitt.
</p>
<script>{JS}</script>
</body>
</html>"""


# -------------------------------------------------------------------- CLI


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m scripts.poc_textverify.report",
        description="Markierte Boxen als Scan-Ausschnitt mit Texten zur Sichtpruefung.",
    )
    parser.add_argument("--verify", type=Path, default=DEFAULT_VERIFY)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    parser.add_argument(
        "--dir",
        type=Path,
        default=OUT_DIR,
        help="Ordner mit den <seite>/words.json der bereits gelaufenen Seiten",
    )
    parser.add_argument(
        "--pages", type=str, default=None, help="nur diese document_page_id"
    )
    parser.add_argument(
        "--all",
        action="store_true",
        help="alle Boxen zeigen, nicht nur die markierten",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=None,
        help="hochstens N Boxen (Rangliste ist nach Score sortiert)",
    )
    args = parser.parse_args(argv)

    if not args.verify.exists():
        print(
            f"Rangliste nicht gefunden: {args.verify}\n"
            "Vorher erzeugen mit: python -m scripts.poc_textverify --pages ..."
        )
        return 1

    report = json.loads(args.verify.read_text(encoding="utf-8"))
    rows = report.get("boxes") or []
    if not args.all:
        rows = [r for r in rows if r.get("suspect")]
    if args.pages:
        wanted = {int(p) for p in args.pages.split(",") if p.strip()}
        rows = [r for r in rows if r["document_page_id"] in wanted]
    if args.limit is not None:
        rows = rows[: args.limit]

    if not rows:
        print("Keine Boxen ausgewaehlt.")
        return 1

    print(f"{len(rows)} Boxen bauen ...")
    html_text = build_html(
        rows,
        params={
            "threshold": report.get("threshold"),
            "ink_weight": report.get("ink_weight"),
            "trust_weight": report.get("trust_weight"),
        },
        words_dir=args.dir,
        html_path=args.out,
    )
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(html_text, encoding="utf-8")
    pages = sorted({r["document_page_id"] for r in rows})
    print(f"  {len(pages)} Seiten: {', '.join(str(p) for p in pages)}")
    print(f"\nBericht: {args.out}")
    print(
        f"  im Browser oeffnen; Ausschnitte unter {args.out.parent / 'report' / 'crops'}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
