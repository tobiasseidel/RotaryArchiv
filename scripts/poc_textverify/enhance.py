"""Phase 4: kontrastverstaerkte Originalseite (``enhanced.png``).

Der Abnahme-Test der Phase 4 will eine bewusst eingebaute Fehlstelle in
wenigen Sekunden über **Overlay + Enhance** finden: das Overlay (``overlay.png``)
zeigt, welche Boxen der Prüfscore als auffaellig markiert, dieses Bild macht
den Originaltext so lesbar, dass man die Fundstelle am Papier wiedererkennt.

Drei Panels nebeneinander, ohne die Geometrie zu veraendern (sonst passt das
Overlay nicht mehr dazu):

===========  ==========================================================
Original     das Seitenbild unveraendert, zum Gegenpruefen
CLAHE        lokale Kontrastverstaerkung -- Anblechung und Papierfleck
             ziehen sich, der Strich steht
Otsu         Hart-Schwarzweiss ueber die Otsu-Schwelle des Histogramms
===========  ==========================================================

Ohne OpenCV (im Docker-Bild vorhanden, lokal nicht zwingend) faellt CLAHE
auf ``ImageOps.autocontrast`` zurueck und das Panel sagt das auch; die
Otsu-Schwelle wird unabhängig davon aus dem Histogramm gerechnet, damit das
Ergebnis reproduzierbar ist.

Aufruf::

    venv/Scripts/python -m scripts.poc_textverify.enhance --pages 14,119
    venv/Scripts/python -m scripts.poc_textverify.enhance --all

Liest ``<seite>/page.jpg`` (beschafft es bei Bedarf aus ``words.json`` wie
``clean_text.py``) und schreibt ``<seite>/enhanced.png``.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from scripts.poc_textverify.clean_text import OUT_DIR, PAGE_IMAGE, ensure_page_image

ENHANCED_IMAGE = "enhanced.png"

# Trennstreifen und Beschriftungsleiste: fest, damit die drei Panels exakt
# nebeneinander liegen und ein Zusaendenfahren nichts verschiebt.
SEP = 4
LABEL_H = 26
LABEL_BG = (32, 32, 32)
LABEL_FG = (240, 240, 240)
SEP_COLOR = (200, 200, 200)


def _font():
    try:
        return ImageFont.load_default()
    except Exception:  # pragma: no cover - Font-Laden schlaegt nie fehl
        return None


def otsu_threshold(gray: Image.Image) -> int:
    """Otsu-Schwelle (0..255) aus dem Histogramm des Bildes.

    Reine Python-Version mit 256 Schritten -- die Zahl ist klein, und so
    haengt das Ergebnis nicht davon ab, ob OpenCV installiert ist.
    """
    hist = gray.histogram()
    total = sum(hist)
    if total <= 0:
        return 128
    sum_all = sum(i * h for i, h in enumerate(hist))
    sum_back = 0.0
    weight_back = 0
    best_var = -1.0
    best = 128
    for thr in range(256):
        weight_back += hist[thr]
        if weight_back == 0:
            continue
        weight_fore = total - weight_back
        if weight_fore == 0:
            break
        sum_back += thr * hist[thr]
        mean_back = sum_back / weight_back
        mean_fore = (sum_all - sum_back) / weight_fore
        var_between = weight_back * weight_fore * (mean_back - mean_fore) ** 2
        if var_between > best_var:
            best_var = var_between
            best = thr
    return best


def clahe_panel(gray: Image.Image) -> tuple[Image.Image, str]:
    """Lokale Kontrastverstaerkung; Rueckgabe (Bild, Panel-Bezeichnung)."""
    try:
        import cv2
        import numpy as np
    except ImportError:  # pragma: no cover - nur ohne opencv-python
        from PIL import ImageOps

        return ImageOps.autocontrast(gray), "Autocontrast (cv2 fehlt)"
    enhancer = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8))
    return Image.fromarray(enhancer.apply(np.array(gray))), "CLAHE"


def otsu_panel(gray: Image.Image) -> Image.Image:
    """Hart-Schwarzweiss ueber die Otsu-Schwelle."""
    thr = otsu_threshold(gray)
    return gray.point([0 if v <= thr else 255 for v in range(256)])


def render_enhanced(image: Image.Image) -> Image.Image:
    """Drei Panels nebeneinander: Original | CLAHE | Otsu, mit Beschriftung.

    Eingabe bleibt unangetastet; die Geometrie der Panels ist identisch, damit
    eine Fundstelle im Overlay hier an derselben Stelle liegt.
    """
    original = image.convert("RGB")
    gray = original.convert("L")
    clahe, clahe_label = clahe_panel(gray)

    panels = [
        (original, "Original"),
        (clahe.convert("RGB"), clahe_label),
        (otsu_panel(gray).convert("RGB"), "Otsu"),
    ]

    width, height = original.size
    out = Image.new(
        "RGB",
        (3 * width + 2 * SEP, height + LABEL_H),
        SEP_COLOR,
    )
    font = _font()
    draw = ImageDraw.Draw(out)
    for index, (panel, label) in enumerate(panels):
        x = index * (width + SEP)
        draw.rectangle([x, 0, x + width, LABEL_H], fill=LABEL_BG)
        draw.text((x + 6, 7), label, fill=LABEL_FG, font=font)
        out.paste(panel.convert("RGB"), (x, LABEL_H))
    return out


def process_page(page_dir: Path) -> bool:
    """Schreibt ``enhanced.png`` einer Seite; ``False`` wenn nichts ging."""
    page_path = page_dir / PAGE_IMAGE
    if not page_path.exists():
        words_path = page_dir / "words.json"
        if not words_path.exists():
            print(f"  uebersprungen: weder {PAGE_IMAGE} noch words.json")
            return False
        meta = json.loads(words_path.read_text(encoding="utf-8"))
        if not ensure_page_image(meta, page_dir):
            print("  uebersprungen: Seitenbild nicht beschaffbar")
            return False
    try:
        with Image.open(page_path) as im:
            enhanced = render_enhanced(im)
    except OSError as exc:
        print(f"  uebersprungen: {page_path.name} nicht lesbar: {exc}")
        return False
    page_dir.mkdir(parents=True, exist_ok=True)
    enhanced.save(page_dir / ENHANCED_IMAGE)
    return True


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m scripts.poc_textverify.enhance",
        description="Originalseite kontrastverstaerken (Phase 4, PP5).",
    )
    parser.add_argument("--dir", type=Path, default=OUT_DIR)
    parser.add_argument(
        "--pages", type=str, default=None, help="document_page_id, kommagetrennt"
    )
    parser.add_argument(
        "--all", action="store_true", help="alle Seiten mit page.jpg oder words.json"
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
                if d.is_dir()
                and ((d / PAGE_IMAGE).exists() or (d / "words.json").exists())
            ),
            key=lambda d: int(d.name) if d.name.isdigit() else 0,
        )
    else:
        parser.error("Seiten angeben: --pages 14,119 oder --all")
        return 2

    done = 0
    for page_dir in page_dirs:
        if not page_dir.is_dir():
            print(f"  uebersprungen: {page_dir} fehlt")
            continue
        print(f"  {page_dir.name} ...", end="", flush=True)
        if process_page(page_dir):
            done += 1
            print(f" -> {page_dir / ENHANCED_IMAGE}")
        else:
            print()
    print(f"\n{done} Seite(n) mit {ENHANCED_IMAGE} geschrieben.")
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
