"""Phase-4-Vorschau: echter Text positionsgenau auf dem Scan (clean_text.html).

Phase 3 soll **messen**, ob die gesetzte Schrift in Groesse, Laenge und
Position zu dem passt, was auf dem Scan steht. Diese Vorschau macht dieselbe
Frage sichtbar, bevor gemessen wird: der LLM-Boxtext wird Wort fuer Wort auf
die Tesseract-Wortboxen gelegt, die Schrift auf die **gemessene Strichhoehe**
gesetzt (dunkle Pixel je Wortbox, gegen Staub abgesichert) und das Original
darunter geschoben -- mit Reglern fuer Schriftart, Schriftgrad, Laufweite,
Deckkraft des Scans und dafuer, ob die Schrift auf die Strichbreite
gestreckt wird.

Zuordnung LLM-Wort -> Wortbox: die Leerraum-Woerter des LLM-Textes werden
gegen die Tesseract-Woerter der Box via :class:`difflib.SequenceMatcher` auf
normalisierten Woertern aligniert (Gross/Klein und Satzzeichen zaehlen nicht).
Was keine Box bekommt, steht als "LLM-Woerter ohne Box" in der Kopfzeile;
Boxen, in die kein einziges LLM-Wort passt, zeigen ihren Text als Block ueber
der Box, damit kein Text unsichtbar verschwindet.

Aufruf::

    venv/Scripts/python -m scripts.poc_textverify.clean_text --pages 14,119
    venv/Scripts/python -m scripts.poc_textverify.clean_text --all

Liest ``<seite>/words.json`` (Phase 1+2) und die PDF. Schreibt je Seite
``<seite>/page.jpg`` (Original im OCR-Zustand) und ``<seite>/clean_text.html``,
dazu ``data/poc/textverify/clean_text.html`` als Einstiegsseite.
"""

from __future__ import annotations

import argparse
import html
import json
import re
import sys
from difflib import SequenceMatcher
from pathlib import Path

from PIL import Image

from scripts.poc_textverify.dataset import ROOT
from scripts.poc_textverify.wordloc import load_page_image

OUT_DIR = Path(ROOT / "data" / "poc" / "textverify")

# Originalbild der Seite. JPEG statt PNG, weil die Datei nur Untergrund ist
# und eine Seite mit 200 dpi sonst mehrere Megabyte kostet.
PAGE_IMAGE = "page.jpg"
PAGE_IMAGE_QUALITY = 92

_WS = re.compile(r"\s+")


# -------------------------------------------------------------- Zuordnung


def normalize_word(text: str) -> str:
    """Vergleichsschluessel eines Wortes: nur Buchstaben und Ziffern.

    ``CLUB·DRESDEN``, ``CLUB-DRESD`` und ``club dresden`` ergeben denselben
    Schluessel -- genau das ist der Unterschied, den das Alignment zwischen
    LLM und Tesseract aufloesen soll, ohne dass Satzzeichen stoeren.
    """
    return "".join(ch.lower() for ch in (text or "") if ch.isalnum())


def split_words(text: str) -> list[str]:
    """Lerntext in Woerter zerlegt -- Rohtext bleibt, nur getrennt.

    Zeilenumbrueche sind Wortgrenzen, und fuehrende ``#`` der Markdown-
    Ueberschrift werden abgezogen: die stehen im Scan nirgends und wuerden
    als eigenes Wort eine Box wegfangen.
    """
    if not text:
        return []
    words: list[str] = []
    for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        line = line.lstrip()
        while line.startswith("#"):
            line = line[1:]
        words.extend(w for w in _WS.split(line.strip()) if w)
    return words


def map_llm_words(
    llm_text: str, words: list[dict]
) -> tuple[list[str | None], list[str]]:
    """Ordnet LLM-Woerter den Tesseract-Wortboxen einer Box zu.

    Args:
        llm_text: Boxtext des LLM (Rohtext, bleibt unveraendert).
        words: Tesseract-Woerter der Box in Leserichtung (``{"text", "box"}`).

    Returns:
        ``(labels, extras)`` -- ``labels`` hat die Laenge von ``words`` und
        traegt pro Box die LLM-Lesung oder ``None``; ``extras`` sind die
        LLM-Woerter, die keine Box bekommen haben.
    """
    llm_words = split_words(llm_text)
    if not words:
        return [None] * len(words), llm_words

    tess_keys = [normalize_word(w.get("text")) for w in words]
    llm_keys = [normalize_word(w) for w in llm_words]
    labels: list[str | None] = [None] * len(words)
    taken: set[int] = set()

    matcher = SequenceMatcher(None, tess_keys, llm_keys, autojunk=False)
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            for k in range(i2 - i1):
                labels[i1 + k] = llm_words[j1 + k]
                taken.add(j1 + k)
        elif tag == "replace":
            # Beide Seiten haben hier so viele Woerter wie Platz ist; was
            # übrig bleibt, haengt am naechsten Wort oder bleibt ungesetzt.
            n = min(i2 - i1, j2 - j1)
            for k in range(n):
                labels[i1 + k] = llm_words[j1 + k]
                taken.add(j1 + k)

    extras = [w for j, w in enumerate(llm_words) if j not in taken]
    return labels, extras


# --------------------------------------------------------------- Seitendaten


def collect_page(meta: dict, image=None) -> dict:
    """Baut die Span-Liste einer Seite aus ``words.json``.

    Args:
        meta: Inhalt von ``<seite>/words.json``.
        image: Graustufenbild der Seite; damit wird pro Wort der tatsaechliche
            Strichbereich gemessen, auf den die Schrift gesetzt wird.
            ``None`` = die Wortbox selbst gilt als Strichbereich.

    Returns:
        Dict mit ``page_size``, ``spans`` (Wortboxen samt beider Lesarten),
        ``boxes`` (Bohoenefuer die Kontur), ``block_boxes`` (Boxen, deren
        LLM-Text kein einziges Wort setzen konnte) und ``stats``.
    """
    spans: list[dict] = []
    boxes: list[dict] = []
    block_boxes: list[dict] = []
    extras: list[str] = []
    seen: set[tuple] = set()
    n_labelled = 0

    for b in meta.get("bboxes") or []:
        if b.get("category") == "placeholder":
            continue
        box_px = b.get("bbox_px_page")
        if box_px:
            boxes.append({"box": box_px, "bbox_id": b.get("bbox_id")})
        words = b.get("words") or []
        labels, box_extras = map_llm_words(b.get("llm_text") or "", words)
        extras.extend(box_extras)

        labelled = 0
        for w, label in zip(words, labels, strict=True):
            key = (tuple(w.get("box") or ()), w.get("text"))
            if key in seen:
                # Ueberlappende Boxen denselben Wort zweimal -- nur zeigen.
                continue
            seen.add(key)
            if not w.get("box"):
                continue
            box_px_word = w["box"]
            ink = ink_rect(image, box_px_word) if image is not None else None
            spans.append(
                {
                    "box": box_px_word,
                    # Strichbereich: wo die gedruckten Striche wirklich
                    # stehen. Ohne Bild (oder ohne Kontrast) gilt die Box.
                    "ink": ink
                    or [
                        round(box_px_word[0]),
                        round(box_px_word[1]),
                        round(max(1, box_px_word[2] - box_px_word[0])),
                        round(max(1, box_px_word[3] - box_px_word[1])),
                    ],
                    "tess": w.get("text") or "",
                    "llm": label or "",
                    "bbox_id": b.get("bbox_id"),
                }
            )
            if label:
                labelled += 1
                n_labelled += 1

        # Kein einziges LLM-Wort gesetzt, aber Text vorhanden: der ganze
        # Boxtext wird als Block gezeigt, sonst waere er unsichtbar --
        # typisch sind Boxen, in denen Tesseract gar kein Wort fand.
        if b.get("llm_text") and box_px and labelled == 0:
            block_boxes.append({"box": box_px, "text": b["llm_text"]})

    spans.sort(key=lambda s: (round(s["box"][1]), round(s["box"][0])))
    stats = {
        "n_spans": len(spans),
        "n_labelled": n_labelled,
        "n_boxes": len(boxes),
        "n_extras": len(extras),
    }
    return {
        "page_size": meta.get("page_size"),
        "spans": spans,
        "boxes": boxes,
        "block_boxes": block_boxes,
        "extras": extras,
        "stats": stats,
    }


def ensure_page_image(meta: dict, page_dir: Path) -> str:
    """Schreibt das Originalbild der Seite (falls noch nicht vorhanden).

    Returns:
        Dateiname relativ zum Seitenordner, oder ``""`` wenn kein Bild
        beschafft werden kann (dann bleibt die Seite trotzdem lesbar).
    """
    target = page_dir / PAGE_IMAGE
    if target.exists():
        return PAGE_IMAGE
    pdf_rel = meta.get("pdf_path")
    if not pdf_rel or not meta.get("pdf_page"):
        return ""
    try:
        image = load_page_image(
            ROOT / pdf_rel,
            meta["pdf_page"],
            deskew_angle=meta.get("deskew_angle"),
        )
    except (FileNotFoundError, OSError) as exc:
        print(f"  Hinweis: Seitenbild nicht lesbar: {exc}")
        return ""
    page_dir.mkdir(parents=True, exist_ok=True)
    image.convert("RGB").save(target, quality=PAGE_IMAGE_QUALITY)
    return PAGE_IMAGE


def _extent(counts: list[int]) -> tuple[int, int] | None:
    """Erste und letzte Stelle mit echter Strichdichte.

    Staub und Scanrauschen setzen dunkle Einzelpixel auch ausserhalb der
    Schrift. Ohne diese Schwelle wuerde der Strichbereich bis zum Rand der
    Wortbox anschwellen, die gemessene Hoehe waere also zu gross und die
    gesetzte Schrift spaeter zu gross.
    """
    peak = max(counts) if counts else 0
    if peak <= 0:
        return None
    limit = max(3, peak * 0.05)
    idx = [i for i, c in enumerate(counts) if c >= limit]
    if not idx:
        return None
    return idx[0], idx[-1] + 1


def ink_rect(image, box) -> list[int] | None:
    """Strichbereich (dunkle Pixel) innerhalb einer Wortbox.

    Die Tesseract-Box ist eine Naeherung -- sie kann Zeilenhochlaeufe oder
    Rauschen mitnehmen. Fuer das Setzen zaehlt aber, was tatsaechlich auf dem
    Papier steht: Hoehe und Mitte der gedruckten Striche. Deshalb wird der
    dunkle Bereich im Ausschnitt gemessen (gegen Einzelpixel aus dem Staub
    der Seite abgesichert) und die Schrift spaeter genau darauf ausgerichtet.

    Args:
        image: Graustufenbild der Seite (``L``).
        box: Wortbox in Pixeln dieses Bildes.

    Returns:
        ``[x, y, w, h]`` des Strichbereichs in Seitenpixeln oder ``None``,
        wenn im Ausschnitt kein erkennbarer Kontrast ist.
    """
    x1, y1, x2, y2 = (round(v) for v in box)
    left = max(0, min(image.width - 1, min(x1, x2)))
    top = max(0, min(image.height - 1, min(y1, y2)))
    right = max(left + 1, min(image.width, max(x1, x2)))
    bottom = max(top + 1, min(image.height, max(y1, y2)))
    if right - left < 2 or bottom - top < 2:
        return None

    crop = image.crop((left, top, right, bottom))
    lo, hi = crop.getextrema()
    if hi - lo < 40:
        # Kein nennenswerter Kontrast: Graues Feld, kein gesetzter Strich.
        return None
    threshold = (lo + hi) // 2
    table = [255 if v < threshold else 0 for v in range(256)]
    mask = crop.point(table)
    w, h = mask.size
    px = mask.load()
    rows = [sum(1 for x in range(w) if px[x, y]) for y in range(h)]
    cols = [sum(1 for y in range(h) if px[x, y]) for x in range(w)]
    row_span = _extent(rows)
    col_span = _extent(cols)
    if row_span is None or col_span is None:
        return None
    y0, y1 = row_span
    x0, x1 = col_span
    if x1 - x0 < 2 or y1 - y0 < 2:
        return None
    return [left + x0, top + y0, x1 - x0, y1 - y0]


# -------------------------------------------------------------------- HTML

CSS = """
* { box-sizing: border-box; }
body { margin: 0; background: #2a2a2c; color: #eee; font: 14px/1.4 system-ui, sans-serif; }
header.bar { position: sticky; top: 0; z-index: 10; background: #1d1d1f; color: #f5f5f7;
  padding: 9px 16px; display: flex; gap: 16px; align-items: center; flex-wrap: wrap; }
header.bar h1 { font-size: 15px; margin: 0; font-weight: 600; }
header.bar .stats { font-size: 13px; opacity: .85; font-variant-numeric: tabular-nums; }
header.bar label { font-size: 13px; display: flex; gap: 6px; align-items: center; }
header.bar select, header.bar input[type=range] { width: 110px; }
header.bar a { color: #7fb4ff; }
.page { position: absolute; left: 0; top: 0; transform-origin: left top;
  width: 1600px; }
#stage { position: relative; overflow: hidden; margin: 18px auto; width: min(100%, 1640px); }
.page img { display: block; width: 100%; height: auto; }
.w { position: absolute; white-space: nowrap; line-height: 1; color: rgba(20, 70, 220, .92);
  transform-origin: left top; }
.w.diff { color: rgba(210, 0, 0, .95); text-decoration: underline; text-decoration-thickness: 2px; }
.w.miss { color: rgba(210, 0, 0, .95); text-decoration: underline dashed;
  text-decoration-thickness: 1px; opacity: .85; }
.w.solid { background: #fff; }
.page.showboxes .bb { display: block; }
.bb, .bt { position: absolute; display: none; pointer-events: none; }
.bb { border: 2px solid rgba(255, 0, 140, .9); }
.bt { display: block; color: rgba(150, 0, 120, .95); border: 2px dashed rgba(255, 0, 140, .7);
  padding: 2px 4px; font-size: 15px !important; background: rgba(255, 255, 255, .75);
  line-height: 1.2; white-space: normal; }
footer { padding: 10px 18px 30px; font-size: 12px; color: #9a9a9a; }
"""

JS = """
const FONTS = {
  courier: '"Courier New", monospace',
  mono: 'Consolas, "Lucida Console", monospace',
  serif: '"Times New Roman", serif',
  sans: 'system-ui, sans-serif',
};
// Vergleichsschluessel wie normalize_word() in Python: nur Buchstaben und
// Ziffern, damit Satzzeichen und Gross/Klein nicht als Unterschied zaehlen.
// "Ist Buchstabe" ueber den Vergleich von Gross/Klein -- so funktionieren auch
// Umlaute, ohne dass ein Ausdruck mit Sonderzeichen noetig waere.
const isAlnum = (c) => c.toLowerCase() !== c.toUpperCase() || (c >= "0" && c <= "9");
const norm = (s) => s.split("").filter(isAlnum).map((c) => c.toLowerCase()).join("");
const page = document.getElementById("page");
const spans = [...page.querySelectorAll(".w")];
const meas = document.createElement("canvas").getContext("2d");
const el = (id) => document.getElementById(id);

function textOf(s) {
  const src = el("src").value;
  if (src === "tess") {
    s.classList.remove("miss", "diff");
    return s.dataset.t;
  }
  const l = s.dataset.l;
  const t = s.dataset.t;
  // Ohne LLM-Lesung trotzdem zeigen, was gedruckt steht -- sonst entstehen
  // blinde Flecken, in denen niemand sieht, dass Text fehlt.
  s.classList.toggle("miss", !l && !!t);
  s.classList.toggle(
    "diff",
    !!l && !!t && norm(l) !== norm(t)
  );
  return l || t;
}

function layout() {
  const factor = parseFloat(el("fs").value);
  const family = FONTS[el("font").value] || FONTS.courier;
  const mode = el("width").value;
  for (const s of spans) {
    const x = +s.dataset.x, y = +s.dataset.y, w = +s.dataset.w, h = +s.dataset.h;
    // Strichbereich: die gemessenen dunklen Pixel der Seite -- genau darauf
    // wird gesetzt, nicht auf die angenaeherte Tesseract-Box.
    const ix = +s.dataset.ix || x, iy = +s.dataset.iy || y;
    const iw = +s.dataset.iw || w, ih = +s.dataset.ih || h;
    const text = textOf(s);
    if (!text) { s.textContent = ""; continue; }

    // Schriftgrad aus der Strichhoehe: bei 100 px messen, wie hoch der
    // Strich dieser Zeichen waere, daraus die Groesse fuer "passt genau
    // in die gedruckte Zeile" berechnen. Faktor bleibt regelbar, weil die
    // Schriftart den Rest entscheidet.
    meas.font = `100px ${family}`;
    const m100 = meas.measureText(text);
    const inkRatio =
      (m100.actualBoundingBoxAscent + m100.actualBoundingBoxDescent) / 100 || 0.6;
    // Deckel: bei Text wie einem Bindestrich misst der Strich kaum Hoehe,
    // die Rechnung kaeme auf Riesengrade und muesste zum Farbbalken werden --
    // dann gilt lieber die Hoehe der Wortbox.
    const px = Math.max(6, Math.min((ih / inkRatio) * factor, 2.5 * Math.max(h, 8)));

    meas.font = `${px}px ${family}`;
    const m = meas.measureText(text);
    const fbA = m.fontBoundingBoxAscent || px * 0.8;
    const fbD = m.fontBoundingBoxDescent || px * 0.2;
    const inkA = m.actualBoundingBoxAscent || px * 0.7;
    const inkD = m.actualBoundingBoxDescent || 0;
    // Schriftstrich auf die Mitte des gedruckten Strichs legen.
    const baseline = iy + (ih - (inkA + inkD)) / 2 + inkA;
    const halfLeading = (px - (fbA + fbD)) / 2;
    const adv = m.width || 1;
    // Waagerechte Breite: gesetzte Schrift und gedruckte Zeile haben selten
    // dieselbe Laenge. Dafuer ist die **Strichbreite** (nicht die Laufbreite
    // der Zeichen) massgeblich -- die Randausschlaege am Wortanfang und -ende
    // gehoeren dazu. "Laufweite" verteilt den Unterschied auf die Abstaende
    // zwischen den Zeichen (Form bleibt, Breite stimmt), "strecken" zieht die
    // Zeichen auf die Breite, "natuerlich" zeigt den ungefilterten Unterschied.
    const n = Math.max(1, text.length);
    const inkL = Math.max(0, -(m.actualBoundingBoxLeft ?? 0));
    const inkR = m.actualBoundingBoxRight ?? adv;
    const inkW = Math.max(1, inkR - inkL);
    let ls = 0;
    let sx = 1;
    let left = ix + (iw - inkW) / 2 - inkL;
    if (mode === "track") {
      ls = n > 1 ? (iw - inkW) / (n - 1) : 0;
      // Stauchung begrenzen: ohne diese Schwelle legt sich bei einem
      // grossen Unterschied der ganze Text zu einem Farbbalken uebereinander.
      ls = Math.max(-0.3 * px, Math.min(ls, 1.5 * px));
      left = ix - inkL;
    } else if (mode === "scale") {
      sx = Math.min(3, Math.max(0.35, iw / inkW));
      left = ix - inkL * sx;
    }
    s.textContent = text;
    s.style.fontFamily = family;
    s.style.fontSize = px + "px";
    s.style.letterSpacing = ls.toFixed(3) + "px";
    s.style.left = left + "px";
    s.style.top = (baseline - halfLeading - fbA) + "px";
    s.style.transform = `scaleX(${sx.toFixed(4)})`;
  }
}

function syncScan() { page.querySelector("img").style.opacity = el("scan").value; }

// Seite in die Fensterbreite skalieren: die Koordinaten bleiben in Bild-
// pixeln, nur der ganze Rahmen wird verkleinert, sonst liegen Text und
// Scan auf groesseren Schirmen nicht mehr aufeinander.
function fitStage() {
  const w = +page.dataset.w, h = +page.dataset.h;
  const k = Math.min(1, el("stage").clientWidth / w);
  page.style.transform = `scale(${k})`;
  el("stage").style.height = Math.round(h * k) + "px";
}

function on(id, fn) {
  el(id).addEventListener("input", fn);
  el(id).addEventListener("change", fn);
}
on("src", layout);
on("fs", layout);
on("font", layout);
on("width", layout);
on("scan", syncScan);
on("boxes", () => page.classList.toggle("showboxes", el("boxes").checked));
on("solid", () =>
  spans.forEach((s) => s.classList.toggle("solid", el("solid").checked))
);
window.addEventListener("resize", fitStage);
layout();
syncScan();
fitStage();
"""


def esc(value) -> str:
    return html.escape("" if value is None else str(value), quote=True)


def render_page_html(page_id: int, page: dict, *, image_name: str) -> str:
    """Baut ``<seite>/clean_text.html``."""
    stats = page["stats"]
    spans = "".join(
        '<span class="w" data-t="{t}" data-l="{l}" data-x="{x}" data-y="{y}" '
        'data-w="{w}" data-h="{h}" data-ix="{ix}" data-iy="{iy}" '
        'data-iw="{iw}" data-ih="{ih}" style="left:{x}px;top:{y}px"></span>'.format(
            t=esc(s["tess"]),
            l=esc(s["llm"]),
            x=round(s["box"][0]),
            y=round(s["box"][1]),
            w=max(1, round(s["box"][2] - s["box"][0])),
            h=max(1, round(s["box"][3] - s["box"][1])),
            ix=round(s["ink"][0]),
            iy=round(s["ink"][1]),
            iw=max(1, round(s["ink"][2])),
            ih=max(1, round(s["ink"][3])),
        )
        for s in page["spans"]
    )
    box_rects = "".join(
        '<div class="bb" style="left:{x}px;top:{y}px;width:{w}px;height:{h}px"></div>'.format(
            x=round(b["box"][0]),
            y=round(b["box"][1]),
            w=max(1, round(b["box"][2] - b["box"][0])),
            h=max(1, round(b["box"][3] - b["box"][1])),
        )
        for b in page["boxes"]
    )
    blocks = "".join(
        '<div class="bt" style="left:{x}px;top:{y}px;width:{w}px;max-height:{h}px">{t}</div>'.format(
            x=round(b["box"][0]),
            y=round(b["box"][1]),
            w=max(1, round(b["box"][2] - b["box"][0])),
            h=max(1, round(b["box"][3] - b["box"][1])),
            t=esc(b["text"]),
        )
        for b in page["block_boxes"]
    )
    width, height = page.get("page_size") or (0, 0)

    return f"""<!DOCTYPE html>
<html lang="de">
<head>
<meta charset="utf-8">
<title>Textschicht Seite {esc(page_id)}</title>
<style>{CSS}</style>
</head>
<body>
<header class="bar">
  <h1>Seite {esc(page_id)}</h1>
  <span class="stats">{stats["n_spans"]} Wortboxen, {stats["n_labelled"]} mit
    LLM-Text, {stats["n_boxes"]} BBoxen, {stats["n_extras"]} LLM-W&ouml;rter ohne Box</span>
  <label>Text
    <select id="src">
      <option value="llm" selected>LLM</option>
      <option value="tess">Tesseract</option>
      <option value="mark">LLM, Abweichung markiert</option>
    </select>
  </label>
  <label>Schrift
    <select id="font">
      <option value="courier" selected>Schreibmaschine</option>
      <option value="mono">Mono</option>
      <option value="serif">Serife</option>
      <option value="sans">Sans</option>
    </select>
  </label>
  <label>Schriftgrad <input id="fs" type="range" min="0.7" max="1.4" step="0.01" value="1"></label>
  <label>Laufweite
    <select id="width">
      <option value="track" selected>angleichen</option>
      <option value="nat">nat&uuml;rlich</option>
      <option value="scale">strecken</option>
    </select>
  </label>
  <label>Scan <input id="scan" type="range" min="0" max="1" step="0.05" value="1"></label>
  <label><input id="boxes" type="checkbox"> BBoxen</label>
  <label><input id="solid" type="checkbox"> wei&szlig;er Grund</label>
  <a href="../clean_text.html">Index</a>
  <a href="{esc(page_id)}/overlay.png">Overlay</a>
</header>

<div id="stage">
  <div class="page" id="page" data-w="{esc(width)}" data-h="{esc(height)}"
       style="width:{esc(width)}px">
    <img src="{esc(image_name)}" alt="Seite {esc(page_id)}" style="opacity:1">
    {box_rects}{blocks}{spans}
  </div>
</div>

<footer>
Bild: <code>{esc(image_name)}</code> (Original im OCR-Zustand, {esc(width)}&times;{esc(height)} px).
Position und Strichh&ouml;he kommen aus <code>words.json</code> plus Messung der dunklen Pixel je
Wort, der Text ist der LLM-Boxtext, pro Wort gegen die Tesseract-Wortbox aligniert.
Regler im Kopf: <em>Schriftgrad</em> skaliert die gesetzte Schrift relativ zum gedruckten
Strich (1 = Strichh&ouml;he trifft). <em>Laufweite</em> entscheidet &uuml;ber die Breite:
&bdquo;angleichen&ldquo; verteilt den Unterschied zwischen gesetzter und gedruckter L&auml;nge auf die
Buchstabenabst&auml;nde (Schriftform bleibt, L&auml;nge stimmt), &bdquo;strecken&ldquo; zieht die Zeichen
auf die Strichbreite, &bdquo;nat&uuml;rlich&ldquo; zeigt den ungefilterten Unterschied -- je eher die
drei Ansichten noch daneben liegen, desto mehr weicht Schrift oder Satz ab.
&bdquo;Scan&ldquo; blendet das Original aus, um die reine Textschicht zu lesen.
Farben: blau = LLM-Lesung, rot unterstrichen = LLM-Text weicht von Tesseract ab,
rot strichpunktiert = f&uuml;r dieses Wort gibt es keine LLM-Lesung (es steht dann
der Tesseract-Text). Pink strichpunktiert mit Text = ein Kasten, dessen
LLM-Wort auf keine Wortbox passte (sonst w&auml;re er unsichtbar); die pinken
Kastengrenzen erscheinen erst bei &bdquo;BBoxen&ldquo;.
</footer>
<script>{JS}</script>
</body>
</html>"""


INDEX_CSS = """
* { box-sizing: border-box; }
body { margin: 0; background: #f4f4f4; color: #161616; font: 15px/1.5 system-ui, sans-serif; }
main { padding: 24px; max-width: 900px; }
h1 { font-size: 20px; }
li { margin: 4px 0; }
code { background: #eee; padding: 1px 4px; border-radius: 3px; }
"""


def render_index(pages: list[dict]) -> str:
    """Baut die Einstiegsseite ``data/poc/textverify/clean_text.html``."""
    items = "".join(
        f'<li><a href="{esc(p["id"])}/clean_text.html">Seite {esc(p["id"])}</a> '
        f'&mdash; {esc(p["n_spans"])} Wortboxen, {esc(p["n_labelled"])} mit LLM-Text '
        f'(Dokument {esc(p["document_id"])})</li>'
        for p in pages
    )
    return f"""<!DOCTYPE html>
<html lang="de">
<head>
<meta charset="utf-8">
<title>Textschicht -- Vorschau Phase 4</title>
<style>{INDEX_CSS}</style>
</head>
<body>
<main>
<h1>Textschicht auf dem Scan (Vorschau Phase 4)</h1>
<p>Je Seite: der erkannte Text positionsgenau auf das Original gelegt, mit Reglern
f&uuml;r Schriftart, Schriftgrad, Laufweite, Scan-Deckkraft und Streckung.
Frage, die der Anblick beantwortet: <em>passt die Schriftart und das Spacing?</em></p>
<ul>{items}</ul>
<p>Neu erzeugen: <code>python -m scripts.poc_textverify.clean_text --pages
{esc(",".join(str(p["id"]) for p in pages))}</code></p>
</main>
</body>
</html>"""


# -------------------------------------------------------------------- CLI


def process_page(page_dir: Path) -> dict | None:
    """Schreibt ``page.jpg`` und ``clean_text.html`` einer Seite."""
    words_path = page_dir / "words.json"
    if not words_path.exists():
        print(f"  uebersprungen: {words_path} fehlt (erst run.py ausfuehren)")
        return None
    meta = json.loads(words_path.read_text(encoding="utf-8"))
    image_name = ensure_page_image(meta, page_dir)
    gray = None
    if image_name:
        try:
            with Image.open(page_dir / image_name) as im:
                gray = im.convert("L")
        except OSError as exc:
            print(f"  Hinweis: {image_name} nicht lesbar: {exc}")
    page = collect_page(meta, image=gray)
    (page_dir / "clean_text.html").write_text(
        render_page_html(meta.get("document_page_id"), page, image_name=image_name),
        encoding="utf-8",
    )
    return {
        "id": meta.get("document_page_id"),
        "document_id": meta.get("document_id"),
        "n_spans": page["stats"]["n_spans"],
        "n_labelled": page["stats"]["n_labelled"],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m scripts.poc_textverify.clean_text",
        description="Echten Text positionsgenau auf den Scan legen (Vorschau Phase 4).",
    )
    parser.add_argument("--dir", type=Path, default=OUT_DIR)
    parser.add_argument(
        "--pages", type=str, default=None, help="document_page_id, kommagetrennt"
    )
    parser.add_argument(
        "--all", action="store_true", help="alle Seiten mit words.json im Ordner"
    )
    parser.add_argument(
        "--index", type=Path, default=None, help="Pfad der Einstiegsseite"
    )
    args = parser.parse_args(argv)

    if args.pages:
        wanted = {int(p) for p in args.pages.split(",") if p.strip()}
        page_dirs = [args.dir / str(p) for p in sorted(wanted)]
    elif args.all:
        page_dirs = sorted(
            (
                d
                for d in args.dir.iterdir()
                if d.is_dir() and (d / "words.json").exists()
            ),
            key=lambda d: int(d.name) if d.name.isdigit() else 0,
        )
    else:
        parser.error("Seiten angeben: --pages 14,119 oder --all")
        return 2

    results = []
    for page_dir in page_dirs:
        if not page_dir.is_dir():
            print(f"  uebersprungen: {page_dir} fehlt")
            continue
        print(f"  {page_dir.name} ...", end="", flush=True)
        info = process_page(page_dir)
        if info:
            results.append(info)
            print(f" {info['n_spans']} Wortboxen, {info['n_labelled']} mit LLM-Text")
        else:
            print("")

    if not results:
        print("Keine Seite erzeugt.")
        return 1

    index_path = args.index or (args.dir / "clean_text.html")
    index_path.write_text(render_index(results), encoding="utf-8")
    print(f"\nEinstiegsseite: {index_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
