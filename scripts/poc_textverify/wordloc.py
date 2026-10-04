"""Wortlokalisierung: Tesseract-Wortboxen in Seitenkoordinaten (Phase 1).

Kernfrage, die dieses Modul beantwortet: **Wo auf der Seite liegt welches
Wort?** - bezogen auf das Seitenbild, das wir für die Überlagerung rendern,
und damit direkt vergleichbar mit den BBoxen aus der Datenbank.

Bezugssysteme, die im Projekt vorkommen (und wofür man sie braucht):

``bboxes.bbox_pixel``
    0-1000-Raster, wie das OCR-LLM es liefert. Zugriff **immer** über
    :func:`scripts.poc_textverify.coords.bbox_to_pixels`.

``ocr_results.image_width/height``
    Masse des Bildes, das das LLM tatsächlich sah (nach dessen
    interner Skalierung, z. B. 674x1000). ``bbox_px`` liegt hierin.

Seitenbild (dieses Modul)
    Aus dem PDF mit ``settings.pdf_extraction_dpi`` extrahiert, anschließend
    **genauso** begradigt wie beim OCR-Lauf. Erst danach sind die Pixel
    der Überlagerung und die der Erkennung derselbe Raum.

Wichtig zum Deskew: maßgeblich ist ``bboxes.deskew_angle``, **nicht**
``DocumentPage.deskew_angle``. Letzterer wurde in 523 von 618 Seiten der
Scans nachträglich per Messlauf gefüllt, während das OCR ohne Deskew lief
(geprüft über ``bbox_data[*].deskew_angle``, das den tatsächlich
angewandten Winkel trägt). Begrigt man trotzdem, liegen die Boxen um den
Seitenwinkel daneben.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass


logger = logging.getLogger(__name__)

# Seitenbilder dürfen höchstens so stark vom LLM-Bild abweichen, sonst stimmt
# die Skalierung zwischen den beiden Räumen nicht mehr (typ. <= 1 % Rundung).
ASPECT_TOLERANCE = 0.02

# Anteil der Fläche, den ein Wort und die BBox teilen müssen, damit es
# dazugehört. Gleiches Kriterium wie in dataset.overlap_words().
MIN_OVERLAP_RATIO = 0.35


@dataclass(frozen=True)
class PageGeometry:
    """Zusammenhang zwischen Seitenbild und dem Bildraum des OCR-LLM."""

    page_width: int
    page_height: int
    ocr_width: int
    ocr_height: int
    deskew_angle: float | None = None

    @property
    def scale_x(self) -> float:
        """Faktor, mit dem Koordinaten aus dem LLM-Raum ins Seitenbild skalieren."""
        return self.page_width / self.ocr_width

    @property
    def scale_y(self) -> float:
        return self.page_height / self.ocr_height

    @property
    def aspect_deviation(self) -> float:
        """Abweichung des Seitenverhältnisses (0 = identisch, 0.01 = 1 %)."""
        if (
            not self.ocr_height
            or not self.ocr_width
            or not self.page_height
            or not self.page_width
        ):
            return 1.0
        page = self.page_width / self.page_height
        ocr = self.ocr_width / self.ocr_height
        return abs(page / ocr - 1.0)

    @property
    def is_reliable(self) -> bool:
        """True wenn die Skalierung plausibel ist."""
        return (
            self.aspect_deviation <= ASPECT_TOLERANCE
            and self.page_width > 0
            and self.page_height > 0
        )


def overlap_ratio(a: list[float], b: list[float]) -> float:
    """Flächenanteil, den zwei Boxen gemeinsam haben.

    Bezugswert ist die **kleinere** der beiden Flächen, damit ein großes
    Wort in einer großen Box nicht überbewertet wird (Verhältnis
    „wie voll ist das kleinere Rechteck“). Rückgabe 0.0..1.0.
    """
    if not a or not b or len(a) != 4 or len(b) != 4:
        return 0.0
    ax1, ay1, ax2, ay2 = (float(v) for v in a)
    bx1, by1, bx2, by2 = (float(v) for v in b)
    aw, ah = abs(ax2 - ax1), abs(ay2 - ay1)
    bw, bh = abs(bx2 - bx1), abs(by2 - by1)

    # Schnittmenge über die geordneten Kanten (Boxen können vertauscht sein)
    x1, x2 = max(min(ax1, ax2), min(bx1, bx2)), min(max(ax1, ax2), max(bx1, bx2))
    y1, y2 = max(min(ay1, ay2), min(by1, by2)), min(max(ay1, ay2), max(by1, by2))
    inter = max(0.0, x2 - x1) * max(0.0, y2 - y1)
    if inter <= 0:
        return 0.0
    small = min(aw * ah, bw * bh)
    if small <= 0:
        return 0.0
    return inter / small


def bbox_on_page(sample_bbox_px, geometry: PageGeometry) -> list[float] | None:
    """BBox aus dem LLM-Raum in Pixelkoordinaten des Seitenbildes umrechnet.

    Args:
        sample_bbox_px: ``[x1,y1,x2,y2]`` in Pixeln des OCR-Bildes
            (``Sample.bbox_px``), nicht ``bbox_pixel``!
        geometry: Zusammenhang beider Räume.

    Returns:
        Box in Pixeln des Seitenbildes oder ``None``, wenn keine
        Geometrieangaben vorliegen.
    """
    if not sample_bbox_px or len(sample_bbox_px) != 4:
        return None
    if not geometry.is_reliable:
        logger.warning(
            "Seitenverhältnis weicht um %.1f%% ab (%dx%d vs %dx%d) - "
            "Koordinatenübersetzung nicht verlässlich",
            geometry.aspect_deviation * 100,
            geometry.page_width,
            geometry.page_height,
            geometry.ocr_width,
            geometry.ocr_height,
        )
        return None

    sx, sy = geometry.scale_x, geometry.scale_y
    x1, y1, x2, y2 = (float(v) for v in sample_bbox_px)
    box = [x1 * sx, y1 * sy, x2 * sx, y2 * sy]
    return [
        max(0.0, min(geometry.page_width, box[0])),
        max(0.0, min(geometry.page_height, box[1])),
        max(0.0, min(geometry.page_width, box[2])),
        max(0.0, min(geometry.page_height, box[3])),
    ]


def _vert_overlap(a: list[float], b: list[float]) -> float:
    """Senkrechte Überlappung zweier Boxen bezogen auf die geringere Höhe."""
    ah, bh = abs(a[3] - a[1]), abs(b[3] - b[1])
    if ah <= 0 or bh <= 0:
        return 0.0
    overlap = min(a[3], b[3]) - max(a[1], b[1])
    return max(0.0, overlap) / min(ah, bh)


def _visual_lines(hits: list[dict]) -> list[dict]:
    """Gruppiert Wörter zu Zeilen, wenn Tesseract keine Zeilenangaben liefert.

    Kriterium: Ein Wort gehört zur aktuellen Zeile, wenn es sich mit dem
    **zunächst links davon** stehenden Wort der Zeile zu mindestens 50 %
    senkrecht überlappt. Immer nur der unmittelbare Nachbar in x wird
    verglichen - dadurch bleibt auch eine um bis zu ein Grad geneigte Zeile
    eine Zeile, während das nächste Wort der Zeile darunter keine 50 %
    mehr erreicht.

    Returns:
        Wörter in Leserichtung (Zeile für Zeile, links nach rechts).
    """
    remaining = sorted(hits, key=lambda w: w["box"][0])
    lines: list[list[dict]] = []

    while remaining:
        line = [remaining.pop(0)]
        while True:
            nxt = None
            for i, w in enumerate(
                remaining
            ):  # in x sortiert -> erster Treffer ist der Nachbar
                if _vert_overlap(line[-1]["box"], w["box"]) >= 0.5:
                    nxt = remaining.pop(i)
                    break
            if nxt is None:
                break
            line.append(nxt)
        lines.append(line)

    lines.sort(
        key=lambda ln: ((ln[0]["box"][1] + ln[0]["box"][3]) / 2, ln[0]["box"][0])
    )
    return [w for line in lines for w in line]


def words_in_box(
    words: list[dict],
    box: list[float],
    min_ratio: float = MIN_OVERLAP_RATIO,
) -> list[dict]:
    """Wörter, die sich ausreichend mit der BBox überlappen.

    Args:
        words: ``[{text, conf, box, ...}]`` in Seitenpixeln
            (Rückgabe von ``TesseractOCR.extract_words``).
        box: BBox in Seitenpixeln.
        min_ratio: Mindestanteil der kleineren Fläche.

    Returns:
        Wörter in **Leserichtung**, als unveränderte Teilmenge der Eingabe.

    Reihenfolge: nach Zeilen, in der Zeile nach x.

    Das ist nicht gleichbedeutend mit Sortieren nach ``(y, x)``: Auf
    geneigten Seiten (die Scans sind durchweg ±1° geneigt - die Winkel
    wurden nur nicht in die Boxen zurückgeschrieben) verschiebt sich ``y``
    über die Zeilenlänge systematisch. Die Sortierung dreht die Zeile dann
    um, und aus ``ROTARY CLUB DRESDEN`` wird ``DRESDEN CLUB ROTARY``.

    Tesseract kennt die echte Zeilenzugehörigkeit über
    ``block``/``par``/``line``; die hat deshalb Vorrang. Fehlen diese
    Angaben, wird die Zeile wie in :func:`_visual_lines` erkannt.
    """
    if not box or len(box) != 4:
        return []
    hits = [w for w in words if overlap_ratio(w.get("box"), box) >= min_ratio]
    if not hits:
        return []

    if all(
        w.get("block") is not None
        and w.get("line") is not None
        and w.get("par") is not None
        for w in hits
    ):
        hits.sort(key=lambda w: (w["block"], w["par"], w["line"], w["box"][0]))
        return hits

    return _visual_lines(hits)


def join_words(words: list[dict]) -> str:
    """Verkettet Wortboxen zu einem Text zum Abgleich mit dem Boxtext."""
    return " ".join(w["text"] for w in words if w.get("text"))


def load_page_image(
    pdf_path,
    page_number: int,
    *,
    dpi: int | None = None,
    deskew_angle: float | None = None,
):
    """Liefert das Seitenbild im Zustand, den das OCR-Lauf auch sah.

    Reihenfolge wie in ``ocr/pipeline.py``: erst extrahieren, dann
    begradigen (Drehpunkt 0,0, Canvas wird vergrößert).

    Args:
        pdf_path: Pfad zur PDF-Datei.
        page_number: Seitenzahl, 1-basiert.
        dpi: Auflösung; Standard ist ``settings.pdf_extraction_dpi``.
        deskew_angle: Winkel aus ``bboxes.deskew_angle``; ``None`` = nicht
            begradigen.

    Returns:
        PIL-Image im RGB-Modus.

    Raises:
        FileNotFoundError: Wenn die PDF-Datei fehlt.
    """
    from pathlib import Path

    from src.rotary_archiv.config import settings
    from src.rotary_archiv.utils.pdf_utils import extract_page_as_image

    pdf_path = Path(pdf_path)
    if not pdf_path.exists():
        raise FileNotFoundError(f"PDF nicht gefunden: {pdf_path}")

    if dpi is None:
        dpi = settings.pdf_extraction_dpi

    image = extract_page_as_image(str(pdf_path), page_number, dpi=dpi).convert("RGB")

    if deskew_angle is not None and abs(deskew_angle) >= 0.01:
        from src.rotary_archiv.utils.image_utils import deskew_image

        image = deskew_image(image, float(deskew_angle))

    # Anzeige-Pipeline und OCR-Pipeline sollen identische Graustufen haben;
    # die PDF-Extraktion kann RGBA liefern.
    if image.mode != "RGB":
        image = image.convert("RGB")
    return image


def page_words(
    image,
    *,
    language: str = "deu+eng",
    psm: int = 3,
) -> dict:
    """Erkennt alle Wörter einer ganzen Seite samt Pixelboxen.

    Ganze Seite statt Ausschnitt, weil wir Wortpositionen für die
    Überlagerung brauchen und einen Tesseract-Lauf pro Seite statt pro
    BBox ausreicht.

    Args:
        image: PIL-Image des Seitenbildes.
        language: Tesseract-Sprachen.
        psm: Seitensegmentierung; 3 (automatisch) passt besser zu ganzen
            Seiten als 6 (einheitlicher Block), das die Bestandsfunktionen
            für Ausschnitte verwenden.

    Returns:
        ``{words, confidence, n_words, processing_time_ms, error}``.
    """
    from src.rotary_archiv.ocr.tesseract_ocr import TesseractOCR

    return TesseractOCR().extract_words(image, language=language, psm=psm)
