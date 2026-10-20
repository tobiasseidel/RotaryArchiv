"""Phase 3: bildlicher Zeichenabgleich (Varianten A, B, C).

Phase 2 sagt, *dass* eine Box auffaellig ist -- welches Wort darin falsch ist,
sieht das Wortalignment bei Einzelzeichenfehlern nicht: ein gepflanzter
Zeichenfehler verschiebt die Diskrepanz um 0,01-0,03, waehrend das
Tesseract-Rauschen auf bekannt korrektem Text bei p75 = 0,115 liegt. Signal
und Rauschen ueberlappen, keine Gewichtung trennt sie (Doku, Phase 2). Hier
kommt die Pixelebene dazu: das gedruckte Zeichen wird aus der Scanspalte
gelesen und gegen Lesarten geprueft, die in der Schrift der Seite liegen.

Modell: eine Schreibmaschine setzt feste Schriftkoepfe. Ein Wort ist also
eine Reihe gleicher Spalten, und die **Anzahl** der Spalten ist die
Zeichenzahl der jeweiligen Lesart. Jede Lesart legt deshalb ihre eigenen
Spalten ueber den gemessenen Strichbereich des Wortes und wird daran
gemessen, wie gut ihre Zeichen in die gedruckten Striche passen. Lesarten mit
falscher Laenge (`rn` gegen `m`) bekommen dadurch eine andere Spaltenbreite
und verlieren, wenn die Laenge nicht stimmt.

Drei Varianten, wie in der Doku vorgesehen:

===========  =========================================================
A            Raster: Courier-Glyphe als Vorlage, Schriftgrad aus der
             Strichhoehe des Wortes, Verwirr-Zeichen als Varianten
B            Dokument: Vorlagen aus den eigenen, sicher erkannten
             Zeichen derselben Schreibmaschinenseite, auf die
             Schriftbreite des Zielwortes skaliert
C            Referenz: zweite Tesseract-Lektuere (anderer PSM bzw.
             `deu_latf`) -- hier nur das Lesen, das Waehlen ueber die
             beiden Lesarten macht :mod:`scripts.poc_textverify.phase3`
===========  =========================================================

Aufruf steckt in ``phase3.py``; einzeln testbar sind die Funktionen hier.
"""

from __future__ import annotations

from collections.abc import Sequence
from functools import lru_cache
from pathlib import Path

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont

from scripts.poc_textverify.clean_text import ink_rect

#: Zugestandener Abstand zwischen Strich und Vorlage, in Pixeln.
TOLERANCE = 2

#: Versatzsuche um die Grundlinien- und Spaltenlage, in Pixeln.
OFFSET_RANGE = 2

#: Mindestrichtwert einer Vorlage, sonst ist die Seite zu unsicher.
TEMPLATE_MIN_CONF = 0.9

#: Mindestanzahl gleicher Zeichen, bevor aus Stichproben eine Vorlage wird.
TEMPLATE_MIN_SAMPLES = 3

#: Hoechstanzahl je Zeichen -- mehr vervollstaendigt die Vorlage nicht.
TEMPLATE_MAX_SAMPLES = 60

#: Aus diesen Staempeln wird pro Zielbreite gemittelt.
TEMPLATE_MATCH_SAMPLES = 8

#: Ab so vielen Tintenpixeln gilt eine Spalte als beschrieben.
MIN_CELL_INK = 6

#: Kontrastunterschied, ab dem ein Ausschnitt Striche enthaelt (wie `ink_rect`).
MIN_CONTRAST = 40

#: Kandidatenschrift: Monospace, auf Windows und Linux verfuegbar.
FONT_CANDIDATES = (
    "cour.ttf",
    "consola.ttf",
    "DejaVuSansMono.ttf",
    "FreeMono.ttf",
    "LiberationMono-Regular.ttf",
    "Courier New",
)

FONT_DIRS = (
    Path(r"C:\Windows\Fonts"),
    Path("/usr/share/fonts/truetype/dejavu"),
    Path("/usr/share/fonts/truetype/freefont"),
    Path("/usr/share/fonts/truetype/liberation"),
    Path("/usr/share/fonts/truetype/noto"),
    Path("/usr/share/fonts"),
)

#: Verwirr-Zeichen: was im Schriftbild leicht verwechselt wird.
CONFUSIONS: dict[str, tuple[str, ...]] = {
    "0": ("o", "d"),
    "1": ("l", "i"),
    "2": ("z", "7"),
    "5": ("s", "6"),
    "6": ("5", "b"),
    "7": ("1", "2"),
    "a": ("ä", "o"),
    "b": ("d", "h"),
    "c": ("e", "k"),
    "d": ("o", "b"),
    "e": ("c", "o"),
    "f": ("t", "p"),
    "g": ("q", "y"),
    "h": ("k", "n"),
    "i": ("l", "1"),
    "j": ("i", "l"),
    "k": ("h", "x"),
    "l": ("i", "1"),
    "m": ("n", "w"),
    "n": ("m", "u"),
    "o": ("0", "e"),
    "p": ("f", "r"),
    "q": ("g", "o"),
    "r": ("n", "k"),
    "s": ("z", "f"),
    "t": ("f", "l"),
    "u": ("n", "a"),
    "v": ("w", "y"),
    "w": ("m", "v"),
    "y": ("v", "x"),
    "z": ("s", "2"),
    "ä": ("a", "e"),
}

#: Laengenwechsel: ein Schriftbild, zwei Zellen -- und umgekehrt.
LENGTH_VARIANTS: tuple[tuple[str, str], ...] = (("rn", "m"), ("vv", "w"), ("cl", "d"))


@lru_cache(maxsize=1)
def font_candidates() -> tuple[str, ...]:
    """Kandidaten fuer die Kandidatenschrift; gefundene Pfade zuerst."""
    found: list[str] = []
    for directory in FONT_DIRS:
        for name in FONT_CANDIDATES:
            path = directory / name
            if path.is_file():
                found.append(str(path))
    # Ohne Pfad darf Pillow den Namen selbst suchen (Windows-Fortschreibung).
    found.extend(FONT_CANDIDATES)
    return tuple(found)


@lru_cache(maxsize=64)
def load_font(size: int) -> ImageFont.FreeTypeFont | None:
    """Monospace-Schrift in `size` Pixeln oder ``None``, falls keine existiert."""
    for candidate in font_candidates():
        try:
            return ImageFont.truetype(candidate, size)
        except OSError:
            continue
    return None


def ink_height_of(text: str, size: int = 120) -> int | None:
    """Hoehe der Striche dieses Textes bei gegebener Schriftgroesse."""
    font = load_font(size)
    if font is None or not text:
        return None
    img = Image.new("L", (size * (len(text) + 3), size * 3), 0)
    ImageDraw.Draw(img).text((size, size), text, font=font, fill=255)
    box = img.getbbox()
    return None if box is None else box[3] - box[1]


def estimate_size(text: str, ink_height: int) -> int | None:
    """Schriftgrad, der auf der Seite genau diese Strichhoehe erzeugt."""
    ref = ink_height_of(text)
    if not ref or ink_height <= 0:
        return None
    return max(6, round(ink_height / ref * 120))


@lru_cache(maxsize=4096)
def render_glyph(ch: str, size: int) -> Image.Image | None:
    """Einzelnes Zeichen als Strichmaske (Tinte = 255), auf den Strich beschnitten."""
    font = load_font(size)
    if font is None or not ch:
        return None
    pad = max(2, size // 4)
    img = Image.new("L", (size * 3 + pad * 2, size * 4), 0)
    ImageDraw.Draw(img).text((pad, size), ch, font=font, fill=255)
    box = img.getbbox()
    return None if box is None else img.crop(box)


def binarize(image: Image.Image, rect: Sequence[float]) -> Image.Image | None:
    """Strichmaske eines Ausschnitts (Tinte = 255, Hintergrund = 0)."""
    x, y, w, h = (round(v) for v in rect)
    if w < 2 or h < 2:
        return None
    crop = image.crop((x, y, x + w, y + h))
    lo, hi = crop.getextrema()
    if hi - lo < MIN_CONTRAST:
        return None
    return crop.point([255 if v < (lo + hi) // 2 else 0 for v in range(256)])


def cells(mask: Image.Image, n: int) -> list[Image.Image]:
    """Zerlegt die Maske in `n` Spalten gleicher Breite (Schriftkoepf)."""
    if n <= 0 or mask.width <= 0:
        return []
    pitch = mask.width / n
    return [
        mask.crop((round(i * pitch), 0, round((i + 1) * pitch), mask.height))
        for i in range(n)
    ]


#: Laeufe schmaler als das sind Staub, keine Schrift.
DUST_WIDTH = 3


def column_runs(mask: Image.Image) -> list[tuple[int, int]]:
    """Zusammenhaengende Tintenbereiche ueber die Spaltenbreite."""
    w, h = mask.size
    spans: list[tuple[int, int]] = []
    start: int | None = None
    for x in range(w):
        ink = mask.crop((x, 0, x + 1, h)).getbbox() is not None
        if ink and start is None:
            start = x
        elif not ink and start is not None:
            spans.append((start, x))
            start = None
    if start is not None:
        spans.append((start, w))
    return [(a, b) for a, b in spans if b - a >= DUST_WIDTH]


def _best_window(
    spans: Sequence[tuple[int, int]], n: int
) -> tuple[tuple[int, int], ...] | None:
    """Fenster aus `n` aufeinanderfolgenden Laeufen mit dem gleichmaessigsten Satz.

    Gesucht wird die Teilfolge, deren Breiten am gleichmaessigsten sind und
    deren Anfaenge auf einer Geraden liegen -- beides ist bei einer
    Schreibmaschine gegeben. Ein angeschnittener Nachbarbreiter bricht beide
    Bedingungen und faellt damit raus.
    """
    best: tuple[tuple[int, int], ...] | None = None
    best_score: float | None = None
    for i in range(0, len(spans) - n + 1):
        window = spans[i : i + n]
        widths = [b - a for a, b in window]
        mean = sum(widths) / n
        if mean <= 0:
            continue
        spread = (sum((x - mean) ** 2 for x in widths) / n) ** 0.5 / mean
        starts = [a for a, _ in window]
        pitch = (starts[-1] - starts[0]) / max(1, n - 1)
        drift = 0.0
        if pitch > 0:
            drift = (
                sum(abs(s - (starts[0] + k * pitch)) for k, s in enumerate(starts))
                / n
                / pitch
            )
        score = spread + drift
        if best_score is None or score < best_score:
            best, best_score = window, score
    return best


def _padded(spans: Sequence[tuple[int, int]], width: int) -> list[tuple[int, int]]:
    """Laeufe um die halbe Luecke nach aussen -- die Vorlage braucht Luft."""
    if len(spans) == 1:
        return [(max(0, spans[0][0]), min(width, spans[0][1]))]
    gaps = [spans[i + 1][0] - spans[i][1] for i in range(len(spans) - 1)]
    half = max(1, sorted(gaps)[len(gaps) // 2] // 2)
    return [(max(0, a - half), min(width, b + half)) for a, b in spans]


def glyph_cells(mask: Image.Image, printed: str) -> list[tuple[int, int]] | None:
    """Eine Zelle je Zeichen des gedruckten Wortes, in Maskenkoordinaten.

    Warum nicht einfach ``Strichbreite / Zeichen``? Weil die Strichbreite nur
    von der ersten zur letzten Tinte reicht, nicht ueber die vollen
    Schriftkoepfe: der Ansatz links und der Ausschnitt rechts fehlen. Die
    Teilung daraus ist um ``Anschnitt / n`` zu schmal, und der Fehler
    waechert ueber das Wort -- beim siebten Buchstaben liegen die Zellen
    einen ganzen Buchstaben daneben. Die **Startpositionen** der Laeufe
    tragen dagegen keine information ueber den Ansatz, und genau deshalb
    wird hier aus ihnen gearbeitet.

    Zwei Faelle, die die Zellen sonst verschieben:

    1. **Die Wortbox nimmt Nachbarn mit.** Dann gibt es mehr Laeufe als
       Zeichen; das Fenster mit den gleichmaessigsten `n` Laeufen trennt sie.
    2. **Ein Strich laeuft durch alle Spalten** (Tischlinie im Ausschnitt).
       Ein einziger Lauf ueber vier oder mehr Zeichen ist kein Wort -- statt
       Buchstaben gegen eine Linie zu messen, wird abgebrochen.

    Args:
        mask: Strichmaske des Wortes.
        printed: der gedruckte Text samt Zeichenzahl.

    Returns:
        ``[(x0, x1), ...]`` in der Laenge von `printed`, oder ``None``,
        wenn im Ausschnitt kein Wort steht.
    """
    n = len(printed)
    spans = column_runs(mask)
    if not spans or n <= 0:
        return None
    if n >= 4 and len(spans) == 1:
        return None
    if len(spans) > n:
        window = _best_window(spans, n)
        if window is None:
            return None
        spans = list(window)
    if len(spans) == n:
        return _padded(spans, mask.width)

    # Weniger Laeufe als Zeichen: Buchstaben haengen zusammen. Dann traegt
    # die Teilung ueber die Startpositionen, denn die liegen bei einer
    # Schreibmaschine um genau einen Schriftkopf auseinander.
    first = spans[0][0]
    pitch = (spans[-1][0] - first) / max(1, n - 1)
    if pitch <= 0:
        pitch = (spans[-1][1] - first) / n
    if pitch <= 0:
        return None
    return [
        (round(first + i * pitch), round(first + (i + 1) * pitch)) for i in range(n)
    ]


def _dilate(mask: Image.Image, radius: int) -> Image.Image:
    """Strich nach aussen verbreitern -- Toleranz statt exakter Kante."""
    out = mask
    for _ in range(max(0, radius)):
        out = out.filter(ImageFilter.MaxFilter(3))
    return out


def _count(mask: Image.Image) -> int:
    """Anzahl Tintenpixel, ueber das Histogramm statt einer Python-Schleife."""
    return sum(mask.histogram()[1:])


def overlap_f1(a: Image.Image, b: Image.Image) -> float:
    """Symmetrisch tolerante Ueberlappung zweier Strichmasken (0..1)."""
    na, nb = _count(a), _count(b)
    if not na or not nb:
        return 0.0
    cover_a = _count(ImageChops.multiply(_dilate(a, TOLERANCE), b)) / na
    cover_b = _count(ImageChops.multiply(_dilate(b, TOLERANCE), a)) / nb
    if cover_a + cover_b == 0.0:
        return 0.0
    return 2 * cover_a * cover_b / (cover_a + cover_b)


def _fits(cell: Image.Image, ref: Image.Image) -> bool:
    """Passt die Vorlage überhaupt in die Spalte? Sonst ist sie unbrauchbar.

    Eine zu grosse Vorlage ist kein schlechtes Schriftbild, sondern gar keins
    fuer diese Stelle. Als 0.0 gewertet würde sie gegen die andere Lesart
    entscheiden, obwohl dort gar nichts verglichen wurde -- deshalb trennt
    diese Funktion, was fehlt, von dem, was schlecht ist.
    """
    if ref.width == 0 or ref.height == 0:
        return False
    return ref.width <= cell.width + TOLERANCE and ref.height <= cell.height + TOLERANCE


def glyph_sim(
    cell: Image.Image, ref: Image.Image, *, dilated: Image.Image | None = None
) -> float:
    """Wie gut eine Vorlage in die gedruckte Spalte passt (0..1).

    Die Vorlage wird auf der Grundlinie und in der Mitte des gedruckten
    Zeichens ausgerichtet und um bis zu :data:`OFFSET_RANGE` Pixel verschoben,
    bis die Ueberlappung am groessten ist. Ausgerichtet wird am **gedruckten**
    Zeichen, nicht an der vollen Wort hoehe: ``e`` steht auf der Grundlinie,
    auch wenn dasselbe Wort daneben einen Aufsteiger hat.

    Args:
        cell: eine Spalte des gedruckten Wortes.
        ref: Vorlage eines Zeichens.
        dilated: vorberechnete Toleranzmaske der Spalte (spart Zeit, wenn
            dieselbe Spalte mehrere Vorlagen bekommt).
    """
    ink = cell.getbbox()
    if ink is None or ref.width == 0 or ref.height == 0:
        return 0.0
    if _count(cell) < MIN_CELL_INK:
        # Nur Staub in der Spalte: dort steht nichts, also keine Aussage.
        return 0.0
    if not _fits(cell, ref):
        return 0.0

    cx0, _, cx1, cy1 = ink
    base_x = cx0 + (cx1 - cx0 - ref.width) / 2
    base_y = cy1 - ref.height
    soft_cell = dilated if dilated is not None else _dilate(cell, TOLERANCE)
    best = 0.0
    for dx in range(-OFFSET_RANGE, OFFSET_RANGE + 1):
        for dy in range(-OFFSET_RANGE, OFFSET_RANGE + 1):
            canvas = Image.new("L", cell.size, 0)
            x, y = round(base_x) + dx, round(base_y) + dy
            left, top = max(0, x), max(0, y)
            right = min(cell.width, x + ref.width)
            bottom = min(cell.height, y + ref.height)
            if right > left and bottom > top:
                canvas.paste(
                    ref.crop((left - x, top - y, right - x, bottom - y)), (left, top)
                )
                best = max(best, _f1_pair(soft_cell, cell, canvas))
            if best >= 0.995:
                return best
    return best


def _f1_pair(soft_cell: Image.Image, cell: Image.Image, canvas: Image.Image) -> float:
    """F1 zweier Masken, wenn die Toleranzmaske der Spalte schon existiert."""
    na, nb = _count(cell), _count(canvas)
    if not na or not nb:
        return 0.0
    cover_a = _count(ImageChops.multiply(soft_cell, canvas)) / na
    cover_b = _count(ImageChops.multiply(_dilate(canvas, TOLERANCE), cell)) / nb
    if cover_a + cover_b == 0.0:
        return 0.0
    return 2 * cover_a * cover_b / (cover_a + cover_b)


def core_span(text: str) -> tuple[int, int] | None:
    """Bereich ``[erste, letzte)`` der Zeichen, die tatsaechlich drucken.

    ``Mitgliedern,`` besteht aus elf Buchstaben und einem Komma; das Komma
    hat eine eigene Zelle, die zu keinem Token gehoert -- ein Token enthaelt
    es nie. Ohne diesen Schnitt läge die Spaltenbreite um eine Zelle daneben
    und der Rest des Wortes würde wandern.
    """
    idx = [i for i, ch in enumerate(text) if ch.isalnum()]
    if not idx:
        return None
    return idx[0], idx[-1] + 1


def token_span(printed: str, token: str) -> tuple[int, int] | None:
    """Zeichenbereich ``[erste, letzte)``, den dieses Token im Druck einnimmt.

    Eine Wortbox kann mehrere Tokens tragen (``E.JAHRGANG``,
    ``RC.St.Moritz``, ``Rot.tüste:``): der Streit sitzt dann nur in einem
    Teil davon. Wer das ganze Wort in Zellen legt, misst Teil gegen Ganzes
    und wächst ueber die Satzzeichen daneben -- deshalb wird hier der
    Bereich des Tokens herausgeschnitten und nur er verglichen.
    """
    if not token:
        return None
    needle = token.lower()
    start: int | None = None
    for index in range(len(printed) + 1):
        ch = printed[index] if index < len(printed) else ""
        if ch and ch.isalnum():
            if start is None:
                start = index
            continue
        if start is not None:
            if printed[start:index].lower() == needle:
                return start, index
            start = None
    return None


def match_case(text: str, pattern: str) -> str:
    """Gross-/Kleinschreibung der Vorlage auf den Kandidaten uebertragen.

    Tokens sind immer kleingeschrieben, der Druck nicht: ``mitgliedern`` auf
    ``MITGLIEDERN`` gesetzt paßte auf keine Glyphe mehr. Also bekommt der
    Kandidat die Schreibweise des Drucks zurück, und zwar zeichenweise, wenn
    die Laengen stimmen, sonst als Ganzes.
    """
    if len(text) == len(pattern):
        return "".join(
            ch.upper() if tpl.isupper() and ch.isalpha() else ch
            for ch, tpl in zip(text, pattern, strict=True)
        )
    return text.upper() if pattern.isupper() else text


def disagreement_positions(a: str, b: str) -> list[int]:
    """Stellen, an denen sich zwei Lesarten widersprechen."""
    if len(a) == len(b):
        return [i for i in range(len(a)) if a[i] != b[i]]
    limit = min(len(a), len(b))
    start = 0
    while start < limit and a[start] == b[start]:
        start += 1
    return [start] if max(len(a), len(b)) else []


def confusion_variants(text: str, positions: Sequence[int]) -> list[str]:
    """Verwirr-Zeichen an den Streitstellen als weitere Kandidatinnen.

    Einschliesslich der Laengenwechsel (``rn`` gegen ``m``): die bekommen
    eigene Spalten und duerfen deshalb laenger oder kuerzer sein.
    """
    out: list[str] = []
    seen = {text}
    for i in positions:
        if i >= len(text):
            continue
        ch = text[i]
        for alt in CONFUSIONS.get(ch.lower(), ()):
            variant = alt.upper() if ch.isupper() else alt
            cand = text[:i] + variant + text[i + 1 :]
            if cand not in seen:
                seen.add(cand)
                out.append(cand)
        for long, short in LENGTH_VARIANTS:
            if text.startswith(long, i):
                cand = text[:i] + short + text[i + len(long) :]
                if cand not in seen:
                    seen.add(cand)
                    out.append(cand)
            elif text.startswith(short, i):
                cand = text[:i] + long + text[i + len(short) :]
                if cand not in seen:
                    seen.add(cand)
                    out.append(cand)
    return out


def page_templates(
    image: Image.Image, words: Sequence[dict], *, min_conf: float = TEMPLATE_MIN_CONF
) -> dict[str, list[tuple[Image.Image, int]]]:
    """Stempel aus den sicheren Woertern einer Seite.

    Args:
        image: Seitenbild in Graustufen (``L``).
        words: Tesseract-Woerter in Seitenpixeln.
        min_conf: ab welcher Tesseract-Konfidenz ein Wort als Quelle taugt.

    Returns:
        Zeichen (mit Gross-/Kleinschreibung) -> Liste aus Stempel und der
        Schriftbreite der Quellseite. Dass die Breite dabei steht, ist kein
        Zierat: die Seite mischt Vierzeiler mit Überschriften, und ein
        gemischter Median würde am Ende auf keine der beiden passen. Die
        Auswahl und Umrechnung auf die Zielbreite macht
        :func:`template_glyph`.
    """
    samples: dict[str, list[tuple[Image.Image, int]]] = {}
    for word in words:
        text = (word.get("text") or "").strip()
        if len(text) < 3 or (word.get("conf") or 0.0) < min_conf:
            continue
        rect = ink_rect(image, word.get("box"))
        if rect is None:
            continue
        mask = binarize(image, rect)
        if mask is None:
            continue
        rects = glyph_cells(mask, text)
        if rects is None:
            continue
        pitch = (rects[-1][1] - rects[0][0]) / len(text)
        anchor = max(2, round(pitch))
        for ch, (x0, x1) in zip(text, rects, strict=True):
            column = mask.crop((x0, 0, x1, mask.height))
            box = column.getbbox()
            if box is None:
                continue
            glyph = column.crop(box)
            if glyph.width < 2 or glyph.height < 2:
                continue
            # Ein Zeichen ist nie breiter als sein Schriftkopf, und nie hoeher
            # als Aufsteiger plus Absteiger. Was das reißt, sitzt in der
            # Zelle nicht allein -- zwei haengende Buchstaben, eine
            # Tischlinie, ein verschobener Nachbar -- und würde spaeter den
            # Stempel verderben.
            if glyph.width > pitch + 1 or glyph.height > pitch * 1.6 + 1:
                continue
            bucket = samples.setdefault(ch, [])
            if len(bucket) < TEMPLATE_MAX_SAMPLES:
                bucket.append((glyph, anchor))
    return samples


def template_glyph(
    samples: Sequence[tuple[Image.Image, int]], anchor: int
) -> Image.Image | None:
    """Vorlage eines Zeichens in der Schriftbreite `anchor`.

    Args:
        samples: Stempel mit der Breite ihrer Quelle.
        anchor: Schriftbreite des Zielwortes in Pixeln.

    Returns:
        Gemittelter Stempel, auf die Zielbreite umgerechnet, oder ``None``,
        wenn die Seite zu wenige Belege fuer das Zeichen hat.
    """
    if len(samples) < TEMPLATE_MIN_SAMPLES or anchor <= 0:
        return None
    nearest = sorted(samples, key=lambda s: abs(s[1] - anchor))[:TEMPLATE_MATCH_SAMPLES]
    scaled: list[Image.Image] = []
    for glyph, source in nearest:
        factor = anchor / source if source else 1.0
        if abs(factor - 1.0) > 0.05:
            width = max(1, round(glyph.width * factor))
            height = max(1, round(glyph.height * factor))
            glyph = glyph.resize((width, height), Image.LANCZOS)
        scaled.append(glyph)
    return _median_glyph(scaled)


def _median_glyph(samples: Sequence[Image.Image]) -> Image.Image | None:
    """Pixelweise Median ueber die Stichprobe, unten links ausgerichtet."""
    width = max(s.width for s in samples)
    height = max(s.height for s in samples)
    stacked: list[Image.Image] = []
    for sample in samples:
        canvas = Image.new("L", (width, height), 0)
        canvas.paste(sample, (0, height - sample.height))
        stacked.append(canvas)
    pixels = zip(*[list(c.getdata()) for c in stacked], strict=False)
    median = [sorted(values)[len(values) // 2] for values in pixels]
    out = Image.new("L", (width, height), 0)
    out.putdata([255 if v >= 128 else 0 for v in median])
    box = out.getbbox()
    return None if box is None else out.crop(box)


class GlyphSource:
    """Liefert die Vorlage fuer ein Zeichen -- Courier (A) oder Seite (B).

    Ein Objekt, eine Seite, ein Zielwort: Groesse, Stempel und Schriftbreite
    stecken hier drin, damit die Bewertungsfunktionen sie nicht einzeln
    mitschleppen muessen. Ergebnisse werden pro Zeichen gecacht, weil
    dieselben Buchstaben in einem Wort mehrfach vorkommen.

    Args:
        size: Schriftgrad fuer Variante A.
        templates: Stempel der Seite fuer Variante B.
        anchor: Schriftbreite des Zielwortes in Pixeln.
    """

    def __init__(
        self,
        *,
        size: int | None = None,
        templates: dict[str, list[tuple[Image.Image, int]]] | None = None,
        anchor: int = 0,
    ) -> None:
        self.size = size
        self.templates = templates
        self.anchor = anchor
        self.method = "B" if templates is not None else "A"
        self._cache: dict[str, Image.Image | None] = {}

    def get(self, ch: str) -> Image.Image | None:
        """Vorlage fuer ein Zeichen, oder ``None`` wenn keine existiert."""
        if not ch:
            return None
        if self.templates is not None:
            if ch not in self._cache:
                self._cache[ch] = template_glyph(
                    self.templates.get(ch) or [], self.anchor
                )
            return self._cache[ch]
        if self.size is None:
            return None
        return render_glyph(ch, self.size)


def _score_cells(
    columns: Sequence[Image.Image], text: str, source: GlyphSource
) -> list[float]:
    """Score aller Spalten einer Lesart (0.0, wenn keine Vorlage existiert)."""
    values: list[float] = []
    for ch, column in zip(text, columns, strict=True):
        ref = source.get(ch)
        if ref is None:
            values.append(0.0)
            continue
        values.append(glyph_sim(column, ref, dilated=_dilate(column, TOLERANCE)))
    return values


def _fits_mask(
    columns: Sequence[Image.Image], text: str, source: GlyphSource
) -> list[bool]:
    """Welche Spalten ueberhaupt mit ihrer Vorlage vergleichbar sind.

    Dieselben Bedingungen wie :func:`glyph_sim`: Vorlage vorhanden, in die
    Spalte passend, und genug Tinte darin. Nur mit dieser Maske laesst sich
    spaeter zwischen *"schlecht gelesen"* und *"gar nicht vergleichbar"*
    unterscheiden -- aus einer Spalte, in die die Vorlage gar nicht paßt,
    darf 0.0 nichts entscheiden (s. :func:`_lead`).
    """
    mask: list[bool] = []
    for ch, column in zip(text, columns, strict=True):
        ref = source.get(ch)
        mask.append(
            ref is not None
            and _fits(column, ref)
            and _count(column) >= MIN_CELL_INK
            and column.getbbox() is not None
        )
    return mask


def match_word(
    image: Image.Image,
    word: dict,
    *,
    candidates: Sequence[str],
    token: str | None = None,
    size: int | None = None,
    templates: dict[str, list[tuple[Image.Image, int]]] | None = None,
    margin: float = 0.0,
) -> dict:
    """Prueft Lesarten eines gedruckten Wortes gegen dessen Striche.

    Args:
        image: Seitenbild in Graustufen (``L``).
        word: Tesseract-Wort mit ``text`` und ``box`` in Seitenpixeln.
        candidates: zu bewertende Lesarten; die erste ist die zu pruefende
            (LLM), die zweite in der Regel die Tesseract-Lesung.
        token: das streitige Token innerhalb des Wortes. Gesetzt, wenn die
            Wortbox mehr als ein Token traegt -- verglichen wird dann nur
            dessen Zeichenbereich (``E.JAHRGANG`` -> ``jahrgang``).
        size: Schriftgrad fuer Variante A; ``None`` = aus der Strichhoehe
            schaetzen. Gesetzt wird er nur, wenn Seitenvorlagen fehlen.
        templates: Stempel derselben Seite -> Variante B.
        margin: ab welchem Vorsprung eine Lesart die erste schlaegt.

    Returns:
        Dict mit ``decidable`` (und ggf. ``reason``), ``scores`` je Lesart,
        ``best``, ``flag`` (die erste Lesart ist falsch), ``delta``, die
        ``positions`` des Streits und den verwendeten Schriftgrad ``size``.
    """
    candidate = candidates[0] if candidates else ""
    result: dict = {
        "decidable": False,
        "reason": "",
        "scores": {},
        "best": None,
        "candidate": candidate,
        "flag": False,
        "delta": None,
        "positions": [],
        "size": None,
        "anchor": None,
        "rect": None,
        "method": "B" if templates is not None else "A",
    }
    if not candidate:
        result["reason"] = "leerer Kandidat"
        return result

    box = word.get("box")
    if not box or len(box) != 4:
        result["reason"] = "keine Wortbox"
        return result
    rect = ink_rect(image, box)
    if rect is None:
        result["reason"] = "kein Strich"
        return result
    mask = binarize(image, rect)
    printed = (word.get("text") or "").strip()
    span = core_span(printed) if printed else None
    if mask is None or span is None:
        result["reason"] = "kein Wortbuchstabe"
        return result

    # Eine Zelle je gedrucktem Zeichen, aus den Tintenlaeufen gelesen --
    # nicht aus Strichbreite geteilt, denn dort fehlen die Ansatze links
    # und rechts und der Fehler waechst ueber das Wort (s. glyph_cells).
    rects = glyph_cells(mask, printed)
    if rects is None:
        result["reason"] = "kein Wort"
        return result

    # Kernbereich: nur die Zeichen, die das streitige Token traegt. Bei
    # einer Wortbox mit mehreren Tokens ist das ein Stueck des Wortes,
    # und nur dieses Stueck wird in Zellen gelegt.
    start, stop = span
    if token:
        sub = token_span(printed, token)
        if sub is None:
            result["reason"] = "Token nicht im Wort"
            return result
        start, stop = sub
    core_rects = rects[start:stop]
    if not core_rects:
        result["reason"] = "kein Kernbereich"
        return result
    result["rect"] = [
        rect[0] + core_rects[0][0],
        rect[1],
        core_rects[-1][1] - core_rects[0][0],
        rect[3],
    ]

    x0, x1 = core_rects[0][0], core_rects[-1][1]
    if x1 - x0 < 4:
        result["reason"] = "Wort zu schmal"
        return result
    core = mask.crop((x0, 0, x1, mask.height))
    pattern = printed[start:stop]
    pitch = (x1 - x0) / len(pattern)

    if templates is None:
        if size is None:
            size = estimate_size(pattern, core.height)
        if size is None:
            result["reason"] = "keine Kandidatenschrift"
            return result
    source = GlyphSource(size=size, templates=templates, anchor=max(1, round(pitch)))

    usable = [c for c in candidates if c]
    if candidate not in usable:
        result["reason"] = "keine Lesart"
        return result

    # Spalten der Lesarten: bei passender Laenge die echten Laufzellen,
    # sonst die gleiche Teilung des Kernbereichs -- eine Laengenvariante
    # erklaert denselben Ausschnitt eben mit anderer Zellenzahl.
    cache: dict[int, list[Image.Image]] = {}

    def columns_for(n: int) -> list[Image.Image]:
        if n not in cache:
            if n == len(core_rects):
                cache[n] = [mask.crop((a, 0, b, mask.height)) for a, b in core_rects]
            else:
                cache[n] = cells(core, n)
        return cache[n]

    vectors: dict[str, list[float]] = {}
    fits: dict[str, list[bool]] = {}
    base = columns_for(len(candidate))
    if len(base) != len(candidate):
        result["reason"] = "Spalten unaufloesbar"
        return result
    soft = [_dilate(column, TOLERANCE) for column in base]
    shown = match_case(candidate, pattern)
    vectors[candidate] = _scored(base, shown, source, soft=soft)
    fits[candidate] = _fits_mask(base, shown, source)

    for text in usable:
        if text == candidate:
            continue
        if len(text) == len(candidate):
            # Gleiche Laenge: nur die Streitstellen neu messen, der Rest
            # waere bei beiden Lesarten identisch und nur Zeitverschwendung.
            shown = match_case(text, pattern)
            vec = list(vectors[candidate])
            for i, (ch_a, ch_b) in enumerate(zip(text, candidate, strict=True)):
                if ch_a == ch_b:
                    continue
                ref = source.get(shown[i])
                vec[i] = (
                    0.0 if ref is None else glyph_sim(base[i], ref, dilated=soft[i])
                )
            vectors[text] = vec
            fits[text] = _fits_mask(base, shown, source)
            continue
        columns = columns_for(len(text))
        if len(columns) != len(text):
            continue
        shown = match_case(text, pattern)
        vectors[text] = _score_cells(columns, shown, source)
        fits[text] = _fits_mask(columns, shown, source)

    scores = {t: round(sum(v) / len(v), 4) if v else 0.0 for t, v in vectors.items()}
    # Gewaehlt wird nicht der hoechste Gesamtscore, sondern der groesste
    # Vorsprung an den Streitstellen -- nur der entscheidet ueber das Flag.
    leads = {
        t: _lead(
            vectors, t, candidate, pattern=pattern, source=source, cells=base, fits=fits
        )
        for t in vectors
        if t != candidate
    }
    decided = {t: v for t, v in leads.items() if v is not None}
    if decided:
        competitor = max(decided, key=lambda t: decided[t])
        delta: float | None = decided[competitor]
        best = competitor if delta > 0 else candidate
    else:
        delta, best = None, candidate
        result["reason"] = "keine vergleichbare Streitstelle"

    result.update(
        {
            "decidable": True,
            "scores": scores,
            "best": best,
            "flag": delta is not None and delta > margin,
            "delta": None if delta is None else round(delta, 4),
            "positions": disagreement_positions(candidate, best),
            "size": size,
            "anchor": max(1, round(pitch)),
        }
    )
    return result


def _scored(
    columns: Sequence[Image.Image],
    text: str,
    source: GlyphSource,
    *,
    soft: Sequence[Image.Image],
) -> list[float]:
    """Wie :func:`_score_cells`, aber mit vorberechneten Toleranzmasken."""
    values: list[float] = []
    for i, ch in enumerate(text):
        ref = source.get(ch)
        if ref is None:
            values.append(0.0)
            continue
        values.append(glyph_sim(columns[i], ref, dilated=soft[i]))
    return values


def _comparable(
    values: Sequence[float], mask: Sequence[bool] | None
) -> list[float] | None:
    """Werte der Spalten, die man vergleichen darf; ``None`` wenn zu wenige.

    Ohne Maske zaehlt jede Spalte (alter Pfad). Mit Maske nur die, in deren
    Zelle die Vorlage ueberhaupt paßt -- und wenn das weniger als die
    Haelfte sind, erklaert diese Lesart den Ausschnitt schlicht nicht.
    """
    if mask is None:
        return list(values)
    usable = [v for v, ok in zip(values, mask, strict=True) if ok]
    if len(usable) * 2 < len(values):
        return None
    return usable


def _lead(
    vectors: dict[str, list[float]],
    challenger: str,
    candidate: str,
    *,
    pattern: str,
    source: GlyphSource,
    cells: Sequence[Image.Image] | None = None,
    fits: dict[str, list[bool]] | None = None,
) -> float | None:
    """Vorsprung der Herausforderin gegen die zu pruefende Lesart (mit Vorzeichen).

    Positiv = die Herausforderin erklaert die Striche besser, also ist der
    Kandidat falsch. Bewertet wird **nur**, wo sich die Lesarten streiten:
    der Rest des Wortes wäre bei beiden identisch und würde das Ergebnis mit
    der Wortlaenge verwässern. Und bewertet wird nur, wo beide Lesarten
    ueberhaupt eine Vorlage haben, die in die Spalte paßt -- eine fehlende
    darf nicht mit 0.0 gegen die andere entscheiden.

    Bei ungleicher Zeichenzahl stehen den Lesarten **andere Spalten** zur
    Verfuegung (s. ``columns_for``), es gibt also keine gemeinsamen
    Streitstellen. Dort wird ueber die eigenen passenden Spalten gemittelt,
    und eine Lesart, deren Vorlagen zum ueberwiegenden Teil nicht passen,
    erklaert diesen Ausschnitt eben nicht -- sie verliert nicht, sie wird
    nicht gefragt.

    Returns:
        Der Vorsprung, oder ``None`` wenn an keiner Streitstelle verglichen
        werden konnte. ``None`` waere sonst nicht von einem Ergebnis zu
        unterscheiden, das die Streitstellen sauber entschieden hat -- und
        eine solche Schweigekandidatin würde jede echte Entscheidung
        überschreiben.
    """
    if challenger == candidate:
        return None
    a, b = vectors[challenger], vectors[candidate]
    if len(a) == len(b):
        shown_a = match_case(challenger, pattern)
        shown_b = match_case(candidate, pattern)
        positions = []
        for i in disagreement_positions(challenger, candidate):
            if i >= len(a):
                continue
            if cells is None or i >= len(cells):
                continue
            ref_a = source.get(shown_a[i])
            ref_b = source.get(shown_b[i])
            if ref_a is None or ref_b is None:
                continue
            if not (_fits(cells[i], ref_a) and _fits(cells[i], ref_b)):
                continue
            positions.append(i)
        if not positions:
            return None
        return sum(a[i] - b[i] for i in positions) / len(positions)
    if not a or not b:
        return None
    own_a = _comparable(a, fits.get(challenger) if fits else None)
    own_b = _comparable(b, fits.get(candidate) if fits else None)
    if own_a is None or own_b is None:
        return None
    return sum(own_a) / len(own_a) - sum(own_b) / len(own_b)


def layout_text(
    text: str,
    *,
    rect: Sequence[float],
    span: tuple[int, int],
    n_print: int,
    source: GlyphSource | None = None,
    size: int | None = None,
    templates: dict | None = None,
) -> Image.Image:
    """Setzt eine Lesart auf die Druckgeometrie des Wortes (fuer's Vergleichsbild)."""
    out = Image.new("L", (max(1, round(rect[2])), max(1, round(rect[3]))), 0)
    if not text or n_print <= 0:
        return out
    if source is None:
        source = GlyphSource(size=size, templates=templates)
    core_width = rect[2] * (span[1] - span[0]) / n_print
    core_x = rect[2] * span[0] / n_print
    pitch = core_width / len(text)
    for i, ch in enumerate(text):
        ref = source.get(ch)
        if ref is None:
            continue
        x = round(core_x + (i + 0.5) * pitch - ref.width / 2)
        y = round(rect[3] - ref.height)
        out.paste(ref, (max(0, x), max(0, y)))
    return out


#: Anteil der Umgebung, den das Vergleichsbild um das gemessene Wort mitzeigt.
CONTEXT_SHARE = 0.4


def missing_glyphs(text: str, source: GlyphSource) -> str:
    """Zeichen ohne Vorlage, in erster Nennung.

    Solche Zeichen werden in :func:`layout_text` weggelassen -- im Bild
    entsteht also eine Lucke, die wie ein Lesefehler aussieht. Damit sie
    nicht falsch gelesen wird, steht sie als Hinweis unter dem Panel.
    """
    return "".join(
        dict.fromkeys(ch for ch in text if ch.strip() and source.get(ch) is None)
    )


def comparison_image(
    image: Image.Image,
    word: dict,
    *,
    texts: Sequence[str],
    scores: dict[str, float | None],
    source: GlyphSource,
    rect: Sequence[float] | None = None,
    best: str | None = None,
    flag: bool = False,
    title: str = "",
) -> Image.Image:
    """Vergleichsbild: Ausschnitt mit Umgebung, Druck links, daneben die Lesarten.

    Zwei Dinge haengen an der Darstellung, die sonst missverstanden werden:

    1. **Umgebung.** Wortboxen schneiden Schrift oft ab (der erste Buchstabe
       fehlt, weil die Box mittendrin beginnt). Ohne die Nachbarschaft laesst
       sich so eine Stelle nicht beurteilen -- deshalb ist links und rechts
       Kontext zu sehen, das gemessene Wort ist als Rahmen markiert.
    2. **Heller Grund.** :func:`layout_text` liefert eine Strichmaske
       (Tinte = 255 auf Schwarz). Unveraendert waere sie ein Negativ --
       weiße Buchstaben auf schwarz. Hier wird sie als Strich auf die
       abgehellte Seite gelegt, also genau so gelesen wie das Original.

    Args:
        image: Seitenbild in Graustufen.
        word: Tesseract-Wort (``text``, ``box``).
        texts: dargestellte Lesarten, die zu pruefende zuerst.
        scores: Ergebnisse aus :func:`match_word`.
        source: Vorlagen derselben Seite und Zielbreite.
        rect: Bereich, den die Bewertung gemessen hat (``match_word`` nennt
            ihn ``rect``); ``None`` = selbst aus der Wortbox ableiten.
        best: Lesart mit dem hoechsten Score.
        flag: ``True`` = die erste Lesart gilt als falsch.
        title: Ueberschrift, in der Regel die Fundstelle.

    Returns:
        RGB-Bild: grüner Rahmen um die beste Lesart, roter um die zu
        pruefende, wenn sie als falsch bewertet wurde.
    """
    box = word.get("box") or [0, 0, 1, 1]
    rect = list(rect) if rect else (ink_rect(image, box) or [0, 0, 1, 1])
    printed = (word.get("text") or "").strip()
    span = core_span(printed) or (0, max(1, len(printed)))
    gap, label_h = 6, 44

    # Ausschnitt mit Umgebung: das gemessene Wort sitzt mittig, ringsherum
    # bleibt genug Nachbarschaft, um die Stelle im Zusammenhang zu lesen.
    pad_x = max(6, round(rect[2] * CONTEXT_SHARE))
    pad_y = max(4, round(rect[3] * CONTEXT_SHARE))
    x0 = max(0, round(rect[0]) - pad_x)
    y0 = max(0, round(rect[1]) - pad_y)
    x1 = min(image.width, round(rect[0] + rect[2]) + pad_x)
    y1 = min(image.height, round(rect[1] + rect[3]) + pad_y)
    if x1 - x0 < 4 or y1 - y0 < 4:
        x0, y0 = 0, 0
        x1, y1 = max(4, image.width), max(4, image.height)
    offset = (round(rect[0]) - x0, round(rect[1]) - y0)
    crop = image.crop((x0, y0, x1, y1))

    def framed(panel: Image.Image, color: tuple[int, int, int]) -> Image.Image:
        """Gemessener Wortbereich als dünner Rahmen auf dem Ausschnitt."""
        rgb = panel.convert("RGB")
        ImageDraw.Draw(rgb).rectangle(
            [
                offset[0] - 1,
                offset[1] - 1,
                offset[0] + round(rect[2]),
                offset[1] + round(rect[3]),
            ],
            outline=color,
            width=1,
        )
        return rgb

    panels: list[tuple[str, Image.Image, str]] = [
        ("Druck", framed(crop, (140, 140, 140)), "")
    ]
    white = Image.new("L", crop.size, 255)
    for text in texts:
        laid = layout_text(
            text, rect=rect, span=span, n_print=len(printed), source=source
        )
        # Abgehelltes Original, darauf die Lesart als Strich -- dieselbe
        # Leserichtung wie links, die Nachbarschaft bleibt sichtbar.
        panel = Image.blend(crop.convert("L"), white, 0.55)
        panel.paste(0, box=(offset[0], offset[1]), mask=laid)
        ohne = missing_glyphs(text, source)
        panels.append((text, framed(panel, (0, 0, 0)), ohne))

    width = sum(p.width for _, p, _ in panels) + gap * (len(panels) - 1)
    height = crop.height + label_h + 14
    out = Image.new("RGB", (max(width, 160), height), (252, 252, 252))
    draw = ImageDraw.Draw(out)
    font = ImageFont.load_default()

    x = 0
    for label, panel, ohne in panels:
        out.paste(panel, (x, 0))
        color = (200, 200, 200)
        if best is not None and label == best:
            color = (40, 160, 60)
        elif flag and label == texts[0]:
            color = (200, 50, 50)
        draw.rectangle(
            [x - 1, -1, x + panel.width, panel.height], outline=color, width=2
        )
        score = scores.get(label)
        draw.text((x + 2, panel.height + 4), label[:26], font=font, fill=(20, 20, 20))
        draw.text(
            (x + 2, panel.height + 16),
            f"{score:.3f}" if isinstance(score, (int, float)) else "-",
            font=font,
            fill=(90, 90, 90),
        )
        if ohne:
            draw.text(
                (x + 2, panel.height + 28),
                f"ohne Vorlage: {ohne}",
                font=font,
                fill=(170, 60, 40),
            )
        x += panel.width + gap
    draw.text((2, crop.height + label_h), title[:140], font=font, fill=(20, 20, 20))
    return out


def second_reading(
    image: Image.Image,
    *,
    psm: int = 6,
    languages: Sequence[str] = ("deu_latf+eng", "deu+eng"),
) -> tuple[list[dict], str] | None:
    """Zweite Tesseract-Lektuere (Variante C).

    Versucht die Schriftinstanz ``deu_latf`` zuerst -- auf Druckschriften
    liest die Latein-Fraktur oft anders als die Standardausstattung, und
    genau davonhoeren wollen wir. Fehlt das Sprachpaket, faellt sie
    rueckwaerts auf die Sprache des Hauptlaufs.

    Args:
        image: Seitenbild, wie es auch der Hauptlauf sah.
        psm: Segmentierungsmodus; 6 = fester Block statt automatisch.
        languages: durchzuprobierende Tesseract-Sprachen.

    Returns:
        ``(woerter, sprache)`` oder ``None``, wenn gar keine Sprache da ist.
    """
    from scripts.poc_textverify.wordloc import page_words

    for language in languages:
        try:
            words = page_words(image, language=language, psm=psm).get("words") or []
        except Exception:
            continue
        if words:
            return words, language
    return None
