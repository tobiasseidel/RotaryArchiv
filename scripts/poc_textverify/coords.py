"""Koordinatentransformationen fuer den PoC.

``bboxes.bbox_pixel`` traegt den Namen "Pixel", ist aber **kein**
Pixelkoordinaten: die Werte liegen auf einem 0-1000-Raster je Achse,
wie das OCR-LLM sie liefert.

Nachweis (siehe docs/poc_texterkennung_nachpruefung.md, Abschnitt
"Koordinaten"):

* Wertebereiche: ``x`` endet ueberall bei ~1000, unabhaengig von der
  tatsaechlichen Bildbreite (694, 697, 707, 715, 723 ...).
* Seite 8 von Dokument 15 (Bild 674x1000): Ueberlappung mit dem
  PDF-Textlayer 214:2 fuer die 0-1000-Deutung, Median-Uebereinstimmung
  0.999 statt 0.922.
* Ausschnittstest mit Tesseract: 10:0 (born-digital) bzw. 16:2 (Scans)
  zugunsten der 0-1000-Deutung. Bei der Pixel-Deutung fehlen jeweils
  die Zeilenanfaenge -- die Box ist nach rechts verrueckt.

Daher gilt::

    pixel = wert / 1000 * bildmass
"""

from __future__ import annotations

GRID = 1000.0


def bbox_to_pixels(
    bbox_raw: list[float] | tuple[float, ...],
    image_width: int | float,
    image_height: int | float,
    *,
    clamp: bool = True,
) -> list[float]:
    """Rechnet ``bbox_pixel`` in Pixelkoordinaten um.

    Args:
        bbox_raw: ``[x1, y1, x2, y2]`` auf dem 0-1000-Raster.
        image_width/height: Masse des OCR-Bildes (``ocr_results.image_width``),
            also der Raum, in dem die Pixelkoordinaten liegen sollen.
        clamp: Bei ``True`` auf das Bild begrenzen. Negative Werte werden
            immer auf 0 begrenzt, auch bei ``clamp=False``, weil sie
            entweder leer wuerden oder PIL-Fehler ausloesen.

    Returns:
        ``[x1, y1, x2, y2]`` in Pixeln, Reihenfolge der Eingabe erhalten
        (es wird **nicht** sortiert -- ``crop`` ordnet selbst).

    Raises:
        ValueError: Wenn das Format nicht 4 Werte hat oder eine
            Bildmasse fehlt/negativ ist.
    """
    if bbox_raw is None or len(bbox_raw) != 4:
        raise ValueError(f"bbox_raw muss genau 4 Werte haben: {bbox_raw!r}")
    if not image_width or not image_height:
        raise ValueError(f"Bildmasse fehlt/null: {image_width}x{image_height}")
    if image_width < 0 or image_height < 0:
        raise ValueError(f"Bildmasse negativ: {image_width}x{image_height}")

    x1, y1, x2, y2 = (float(v) for v in bbox_raw)
    out = [
        x1 / GRID * float(image_width),
        y1 / GRID * float(image_height),
        x2 / GRID * float(image_width),
        y2 / GRID * float(image_height),
    ]

    # Negative Werte immer begrenzen -- sie wuerden sonst einen leeren
    # Bereich oder einen PIL-Fehler liefern.
    out = [max(0.0, v) for v in out]

    if clamp:
        # Nur an die Bildgrenze, NICHT die Reihenfolge erzwingen:
        # crop_bbox_from_image() ordnet min/max selbst, und ein vertauschtes
        # Paar aus der Quelldaten waere ein Datenfehler, den wir verstecken
        # wuerden.
        out[0] = min(float(image_width), out[0])
        out[1] = min(float(image_height), out[1])
        out[2] = min(float(image_width), out[2])
        out[3] = min(float(image_height), out[3])
    return out


def pixels_to_bbox_pixel(
    box_px: list[float] | tuple[float, ...],
    image_width: int | float,
    image_height: int | float,
) -> list[float]:
    """Inverse von :func:`bbox_to_pixels`.

    Nuetzlich, um eine auf dem Pixelraum gefundene Region wieder in der
    Schreibweise der DB abzulegen (z. B. fuer spaetere Ueberlagerungen).

    Raises:
        ValueError: Wenn das Format oder die Bildmasse ungueltig sind.
    """
    if box_px is None or len(box_px) != 4:
        raise ValueError(f"box_px muss genau 4 Werte haben: {box_px!r}")
    if not image_width or not image_height:
        raise ValueError(f"Bildmasse fehlt/null: {image_width}x{image_height}")
    x1, y1, x2, y2 = (float(v) for v in box_px)
    return [
        x1 / float(image_width) * GRID,
        y1 / float(image_height) * GRID,
        x2 / float(image_width) * GRID,
        y2 / float(image_height) * GRID,
    ]
