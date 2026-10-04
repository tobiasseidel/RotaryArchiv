"""Überlagerung: erkannte Wortboxen sichtbar auf der Originalseite (Phase 1+2).

Zweck ist ausschließlich das **Sichtprüfen**: Liegen die Wortboxen auf dem
richtigen Wort? Dafür ist die Zeichnung so gewählt, dass ein Fehler sofort
auffällt, statt nur hübsch auszusehen.

Ab Phase 2 kommt der Prüfscore dazu: Boxen, die er als auffällig markiert,
werden in Magenta und mit Score beschriftet. Das ist die Einstiegsfläche
für die Sichtprüfung -- erst die magentafarbenen Boxen ansehen, dann die
übrigen.

Legende:

======  ==========================================================
blau    BBox aus der Datenbank, umgerechnet auf das Seitenbild
magenta BBox, die der Prüfscore als auffällig markiert (Phase 2)
grauu.  Wortbox, Konfidenz >= 0,80
orange  Wortbox, Konfidenz 0,60..0,80
rot     Wortbox, Konfidenz < 0,60
======  ==========================================================
"""

from __future__ import annotations

from PIL import Image, ImageDraw, ImageFont

# BBox aus der DB
BBOX_COLOR = (0, 90, 255)
BBOX_WIDTH = 3

# Vom Prüfscore markierte Box: kräftiger als die normale BBox, damit die
# Sichtprüfung ohne Lesen der Zahlen beginnt.
SUSPECT_COLOR = (255, 0, 140)
SUSPECT_WIDTH = 5

# Wortboxen nach Konfidenz
CONF_HIGH = (0, 150, 0)
CONF_MID = (230, 140, 0)
CONF_LOW = (220, 0, 0)
WORD_WIDTH = 1

LEGEND_HEIGHT = 30
LEGEND_BG = (32, 32, 32)
LEGEND_FG = (240, 240, 240)


def conf_color(conf: float | None) -> tuple[int, int, int]:
    """Farbe einer Wortbox nach Tesseract-Konfidenz (0-1)."""
    if conf is None:
        return CONF_LOW
    if conf >= 0.80:
        return CONF_HIGH
    if conf >= 0.60:
        return CONF_MID
    return CONF_LOW


def _legend_font():
    try:
        return ImageFont.load_default()
    except Exception:  # pragma: no cover - Font-Laden schlaegt nie fehl
        return None


def render_overlay(
    image: Image.Image,
    bboxes: list[dict],
    *,
    show_legend: bool = True,
    draw_labels: bool = False,
    threshold: float | None = None,
) -> Image.Image:
    """Zeichnet BBoxen und Wortboxen auf das Seitenbild.

    Args:
        image: Seitenbild, unverändert (wird kopiert).
        bboxes: Liste von ``{"box": [x1,y1,x2,y2], "words": [word, ...],
            "label": str, "suspect": bool, "score": float}``. Alle
            Koordinaten in Pixeln **dieses** Bildes.
        show_legend: Streifen am oberen Rand mit Farbedeutung anfügen.
        draw_labels: Boxtext als Beschriftung an die BBox schreiben.
            Standard aus, weil der Text das zu prüfende Bild verdeckt.
            Auffällige Boxen werden **immer** beschriftet -- dort ist die
            Beschriftung die einzige, also kein Rauschen.
        threshold: Schwelle, die in der Legende genannt wird.

    Returns:
        Neues PIL-Image (Eingabe bleibt unangetastet).
    """
    canvas = image.convert("RGB").copy()
    draw = ImageDraw.Draw(canvas)

    for entry in bboxes:
        box = entry.get("box")
        if box and len(box) == 4:
            suspect = bool(entry.get("suspect"))
            color = SUSPECT_COLOR if suspect else BBOX_COLOR
            draw.rectangle(
                [round(v) for v in box],
                outline=color,
                width=SUSPECT_WIDTH if suspect else BBOX_WIDTH,
            )
            label = None
            if suspect:
                label = str(entry.get("label") or "")
                score = entry.get("score")
                if score is not None:
                    label = f"{label} {score:.2f}".strip()
            elif draw_labels and entry.get("label"):
                label = str(entry["label"])[:60]
            if label:
                x1, y1 = round(box[0]), round(box[1])
                draw.text(
                    (x1 + 2, max(0, y1 - 14)),
                    label[:60],
                    fill=color,
                    font=_legend_font(),
                )

        for word in entry.get("words") or []:
            wbox = word.get("box")
            if not wbox or len(wbox) != 4:
                continue
            draw.rectangle(
                [round(v) for v in wbox],
                outline=conf_color(word.get("conf")),
                width=WORD_WIDTH,
            )

    if show_legend:
        canvas = _add_legend(canvas, threshold=threshold)
    return canvas


def _add_legend(image: Image.Image, *, threshold: float | None = None) -> Image.Image:
    """Hängt einen Streifen mit Farbedeutung an den oberen Bildrand."""
    out = Image.new("RGB", (image.width, image.height + LEGEND_HEIGHT), LEGEND_BG)
    out.paste(image, (0, LEGEND_HEIGHT))

    draw = ImageDraw.Draw(out)
    font = _legend_font()
    y = 10

    suspect_text = "Box auffaellig"
    if threshold is not None:
        suspect_text = f"Box auffaellig (>={threshold:g})"

    swatches = [
        (BBOX_COLOR, "BBox (Datenbank)"),
        (SUSPECT_COLOR, suspect_text),
        (CONF_HIGH, "Wort >= 0.80"),
        (CONF_MID, "Wort 0.60-0.80"),
        (CONF_LOW, "Wort < 0.60 / fehlt"),
    ]
    x = 8
    for color, text in swatches:
        draw.rectangle([x, y, x + 16, y + 12], fill=color)
        draw.text((x + 22, y - 1), text, fill=LEGEND_FG, font=font)
        x += 26 + 7 * len(text)
    return out


def crop_box(image: Image.Image, box, padding: int = 4) -> Image.Image | None:
    """Schneidet eine Box aus dem Seitenbild aus (für Detailansichten).

    Rückgabe ``None``, wenn der Ausschnitt leer oder außerhalb des Bildes liegt.
    """
    if not box or len(box) != 4:
        return None
    w, h = image.size
    x1, y1, x2, y2 = (float(v) for v in box)
    x1, x2 = sorted((x1, x2))
    y1, y2 = sorted((y1, y2))
    left = max(0, min(w, int(x1) - padding))
    top = max(0, min(h, int(y1) - padding))
    right = max(0, min(w, int(x2) + padding))
    bottom = max(0, min(h, int(y2) + padding))
    if right - left < 2 or bottom - top < 2:
        return None
    return image.crop((left, top, right, bottom))
