"""Pruefscore je BBox, Fehler-Ranking und Kalibrierung (Phase 2).

Der Score beantwortet eine Frage: **Muss ein Mensch diese Box ansehen?**
Zugrunde liegen drei unabhaengige Signale

``discrepancy``
    1 - Wortalignment zwischen LLM-Text und Tesseract-Lesung. Kernsignal,
    weil es genau den Fall trifft, den ``agreement()`` uebersieht (ein
    fehlendes Wort steckt vollstaendig in der laengeren Referenz).

``trust``
    Mittlere Tesseract-Konfidenz im Ausschnitt. Ein Widerspruch gegen ein
    unsicheres Tesseract-Lesen ist kein Beleg fuer einen LLM-Fehler --
    deshalb wird die Diskrepanz hiermit gewichtet statt hart abgeschnitten.

``ink_signal``
    Dunkle Pixel pro Zeichen, bezogen auf den Seitenmedian. Misst, wie viel
    Tinte die Box tatsaechlich traegt, gegenuber wie viele Zeichen das LLM
    behauptet. Faelle die Discrepanz aus -- etwa weil Tesseract selbst
    danebenliegt -- ist das ein zweiter, bildbasierter Zeuge. Fuer
    Zeichenfehler gleicher Laenge ist es wirkungslos (Tinte und Zeichenzahl
    bleiben gleich), dort entscheidet das Alignment.

Alle drei werden auf 0..1 normiert und addiert; die Gewichte und die
Verdaechtigkeits-Schwelle sind Laufzeitparameter, damit
:mod:`scripts.poc_textverify.calibrate` sie gegen die Ground Truth
durchsuchen kann.

Warum die Tintemetrik **nicht** aus der Datenbank kommt:
``bboxes.black_pixels_per_char`` wird ueber ``quality_metrics.
compute_black_pixels_per_char()`` gebildet, das die X-Koordinate mit 0,7
skaliert. Das trifft nur bei einer Bildbreite von rund 694 Pixeln
zufaellig -- die Bilddokumente haben aber 674..707, und Dokument 15
teils 1000x734. Zudem ist der Zaehler ``len(text)`` und nicht die
Glyphenzahl. Hier wird die Metrik deshalb aus demselben Seitenbild
neu gerechnet, das auch die Wortboxen liefert.
"""

from __future__ import annotations

import math
import random
import re
import statistics
import string
from collections.abc import Sequence

from scripts.poc_textverify.align import align
from scripts.poc_textverify.textalign import agreement, normalize

# Bildmessung -- gleiche Werte wie quality_metrics, aber auf dem eigenen Crop
DARK_THRESHOLD = 200
CROP_PADDING = 5

# Ab wieviel Glyphen die Tintemetrik einer Einzelbox überhaupt Aussagekraft
# hat. Darunter dominiert die Rundung (ein Zeichen mehr oder weniger dreht
# das Verhaeltnis).
INK_MIN_CHARS = 8
# Ab wieviel Glyphen eine Box in den Seitenmedian eingeht.
INK_REF_MIN_CHARS = 20

# Volle Tinten-Abweichung, die als Signal 1.0 ergibt (Log-Abstand).
# 4.0 heisst: viermal so viel Tinte pro Zeichen wie der Seitenmedian.
INK_FULL_RANGE = 4.0

DEFAULT_INK_WEIGHT = 0.35
DEFAULT_TRUST_WEIGHT = 0.5
DEFAULT_THRESHOLD = 0.35

ERROR_KINDS = ("drop_word", "dup_word", "transpose", "substitute")

_WORD_SPLIT = re.compile(r"(\s+)")


# ---------------------------------------------------------------- Messung


def dark_pixels(
    image,
    box: Sequence[float],
    *,
    dark_threshold: int = DARK_THRESHOLD,
    padding: int = CROP_PADDING,
) -> int | None:
    """Zaehlt dunkle Pixel im Ausschnitt einer BBox.

    Args:
        image: PIL-Image des Seitenbildes.
        box: ``[x1,y1,x2,y2]`` in Pixeln **dieses** Bildes.
        dark_threshold: Grauwert darunter gilt als Tinte (0-255).
        padding: Rand in Pixeln, den der Ausschnitt mitnimmt.

    Returns:
        Anzahl dunkler Pixel oder ``None`` bei leerem/ausserhalb liegendem
        Ausschnitt.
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

    gray = image.crop((left, top, right, bottom)).convert("L")
    return sum(gray.histogram()[:dark_threshold])


def glyph_count(text: str) -> int:
    """Glyphenzahl ohne Leerraum -- ``normalize()`` entfernt auch Sperrung."""
    return len(normalize(text))


def ink_per_char(dark: int | None, text: str) -> float | None:
    """Dunkle Pixel pro Zeichen einer Box, ``None`` ohne Zaehler oder Text."""
    if dark is None:
        return None
    n = glyph_count(text)
    if n < INK_MIN_CHARS:
        return None
    return dark / n


def page_ink_reference(boxes: Sequence[dict]) -> float | None:
    """Median der Tintemetrik ueber alle tragfaehigen Boxen einer Seite.

    Der Median statt des Mittelwerts, weil einzelne Ausreisser (Fussnoten,
    Kleingedrucktes, eine Box mit Nachbarstinten) den Bezug sonst
    verschieben. Relativ zum Median heisst: 1.0 = so viel Tinte pro Zeichen
    wie der typische Text dieser Seite.
    """
    vals = [
        b["ink_per_char"]
        for b in boxes
        if b.get("ink_per_char") is not None and b.get("glyphs", 0) >= INK_REF_MIN_CHARS
    ]
    if len(vals) < 3:
        return None
    return float(statistics.median(vals))


def ink_relative(ink: float | None, reference: float | None) -> float | None:
    """Tintemetrik bezogen auf den Seitenbezug, ``None`` ohne Bezug."""
    if ink is None or reference is None or reference <= 0:
        return None
    return ink / reference


def ink_signal(
    ink_rel: float | None, *, full_range: float = INK_FULL_RANGE
) -> float | None:
    """Zweiseitige Abweichung vom Seitenbezug auf 0..1 normiert.

    1.0 bedeutet: viermal so viel oder ein Viertel so viel Tinte pro Zeichen
    wie der Seitenmedian. Beide Richtungen sind Fehler -- zu viel Tinte heisst
    das LLM hat Zeichen ausgelassen, zu wenig heisst es hat welche erfunden.
    """
    if ink_rel is None or ink_rel <= 0:
        return None
    dev = math.log(ink_rel) / math.log(full_range)
    return max(0.0, min(1.0, abs(dev)))


# ------------------------------------------------------------------ Score


def combine_score(
    discrepancy: float | None,
    mean_conf: float | None,
    ink_sig: float | None,
    *,
    ink_weight: float,
    trust_weight: float,
) -> tuple[float | None, float | None]:
    """Fuegt die Einzelsignale zum Gesamtscore zusammen.

    Getrennt von :func:`score_box`, damit die Kalibrierung die Formel nicht
    nachbauen muss -- sonst muesste man auf Glauben pruefen, dass beide
    dieselbe Rechnung ausfuehren.

    Args:
        discrepancy: ``1 - Wortalignment``, ``None`` wenn nicht vergleichbar.
        mean_conf: Mittlere Tesseract-Konfidenz, ``None`` wenn keine Woerter
            (dann wird Neutralitaet, 0.5, angesetzt).
        ink_sig: Tintenabweichung 0..1, ``None`` wenn nicht messbar.
        ink_weight: Anteil der Tintenabweichung.
        trust_weight: Wie stark die Konfidenz die Diskrepanz daempft
            (0 = gar nicht, 1 = vollstaendig).

    Returns:
        ``(signal, score)`` -- reines Diskrepanzsignal und endgueltiger
        Score (auf 1.0 begrenzt).
    """
    if discrepancy is None:
        return None, None
    trust = mean_conf if mean_conf is not None else 0.5
    signal = discrepancy * ((1.0 - trust_weight) + trust_weight * trust)
    extra = 0.0 if ink_sig is None else ink_weight * ink_sig
    return signal, min(1.0, signal + extra)


def score_box(
    llm_text: str,
    tess_text: str,
    confs: Sequence[float],
    *,
    dark: int | None = None,
    ink_ref: float | None = None,
    ink_weight: float = DEFAULT_INK_WEIGHT,
    trust_weight: float = DEFAULT_TRUST_WEIGHT,
) -> dict:
    """Berechnet den Pruefscore einer BBox.

    Args:
        llm_text: Zu pruefender Boxtext.
        tess_text: Tesseract-Lesung derselben BBox.
        confs: Tesseract-Konfidenzen der zugeordneten Wörter (0..1).
        dark: Anzahl dunkler Pixel im Box-Ausschnitt (siehe :func:`dark_pixels`).
        ink_ref: Seitenmedian der Tintemetrik (siehe :func:`page_ink_reference`).
        ink_weight: Anteil der Tintenabweichung am Gesamtscore.
        trust_weight: Wie stark die Tesseract-Konfidenz die Diskrepanz dämpft
            (0 = gar nicht, 1 = vollstaendig).

    Returns:
        Dict mit Einzelkomponenten und ``score``. ``decidable`` ist False,
        wenn im Ausschnitt kein einziges Tesseract-Wort liegt -- dann gibt
        es keine unabhaengige Messung und der Score ist ``None``. Das ist
        Absicht: "Tesseract sieht hier nichts" ist keine Aussage darueber,
        ob der LLM-Text stimmt.
    """
    al = align(llm_text, tess_text)
    mean_conf = float(statistics.fmean(confs)) if confs else None

    ink = ink_per_char(dark, llm_text)
    ink_rel = ink_relative(ink, ink_ref)
    ink_sig = ink_signal(ink_rel)

    char_raw = agreement(llm_text, tess_text, spaced=True)
    counts = al.counts
    discrepancy = None if al.similarity is None else 1.0 - al.similarity

    decidable = bool(confs)
    signal: float | None = None
    score: float | None = None
    if decidable:
        signal, score = combine_score(
            discrepancy,
            mean_conf,
            ink_sig,
            ink_weight=ink_weight,
            trust_weight=trust_weight,
        )

    return {
        "decidable": decidable,
        "score": round(score, 4) if score is not None else None,
        "signal": round(signal, 4) if signal is not None else None,
        "discrepancy": round(discrepancy, 4) if discrepancy is not None else None,
        "word_sim": (round(al.similarity, 4) if al.similarity is not None else None),
        "counts": counts,
        "n_units": al.n_units,
        "errors": al.errors(),
        "mean_conf": round(mean_conf, 4) if mean_conf is not None else None,
        "char_sim": round(char_raw, 4) if char_raw is not None else None,
        "ink_per_char": round(ink, 3) if ink is not None else None,
        "ink_rel": round(ink_rel, 4) if ink_rel is not None else None,
        "ink_signal": round(ink_sig, 4) if ink_sig is not None else None,
    }


def is_suspect(verify: dict, threshold: float = DEFAULT_THRESHOLD) -> bool:
    """True wenn der Score die Schwelle erreicht (und ueberhaupt entscheidbar)."""
    score = verify.get("score")
    return bool(verify.get("decidable") and score is not None and score >= threshold)


# ---------------------------------------------------------------- Ranking


def rank_boxes(
    page_results: Sequence[dict],
    *,
    threshold: float = DEFAULT_THRESHOLD,
    limit: int | None = None,
) -> list[dict]:
    """Flacht Seitenresultate auf eine nach Score sortierte Boxenliste ab.

    Args:
        page_results: Resultate aus ``run.process_page``.
        threshold: Schwelle, ab der eine Box als ``suspect`` markiert wird.
        limit: Nur die ``limit`` schlechtesten Boxen.

    Returns:
        Liste mit Seite, Box-ID, Score, Einzelkomponenten und Ausschnitten
        beider Texte -- genau die Felder, die die Sichtpruefung braucht.
    """
    rows: list[dict] = []
    for r in page_results:
        for b in r["bboxes"]:
            v = b.get("verify") or {}
            if not v.get("decidable"):
                continue
            rows.append(
                {
                    "document_page_id": r["document_page_id"],
                    "document_id": r["document_id"],
                    "bbox_id": b["bbox_id"],
                    "category": b["category"],
                    "score": v.get("score"),
                    "suspect": is_suspect(v, threshold),
                    "word_sim": v.get("word_sim"),
                    "counts": v.get("counts"),
                    "mean_conf": v.get("mean_conf"),
                    "ink_rel": v.get("ink_rel"),
                    "char_sim": v.get("char_sim"),
                    "errors": (v.get("errors") or [])[:4],
                    "llm_text": (b.get("llm_text") or "").replace("\n", " ")[:120],
                    "tess_text": (b.get("joined_text") or "")[:120],
                }
            )
    rows.sort(
        key=lambda x: x["score"] if x["score"] is not None else -1.0, reverse=True
    )
    if limit is not None:
        rows = rows[:limit]
    return rows


# ------------------------------------------------------- Fehler pflanzen


def _rebuild(units: list[list[str]]) -> str:
    out = []
    for word, sep in units:
        out.append(word)
        out.append(sep)
    return "".join(out)


def _split_units(text: str) -> list[list[str]]:
    """``[wort, trennzeichen_danach]``-Paare, Trennzeichen bleiben erhalten."""
    parts = _WORD_SPLIT.split(text)
    words = parts[0::2]
    seps = parts[1::2]
    return [[w, seps[i] if i < len(seps) else ""] for i, w in enumerate(words) if w]


def _swap_candidates(word: str) -> list[int]:
    return [
        i for i in range(len(word) - 1) if word[i].isalnum() and word[i + 1].isalnum()
    ]


def plant_error(text: str, kind: str, rng: random.Random) -> str | None:
    """Verfaelscht einen korrekten Boxtext um einen typischen OCR-Fehler.

    Args:
        text: Ausgangstext (muss stimmen, sonst ist es kein Fehler).
        kind: ``drop_word``, ``dup_word``, ``transpose`` oder ``substitute``.
        rng: Zufallsquelle -- vom Aufrufer zu steuern, damit Läufe
            reproduzierbar sind.

    Returns:
        Den verfaelschten Text oder ``None``, wenn die Textform den
        gewaehlten Fehler nicht zulaesst (zu kurz, kein passendes Wort).
        Der Aufrufer darf dann einen anderen ``kind`` probieren.
    """
    if not text or not text.strip():
        return None
    units = _split_units(text)
    if not units:
        return None

    if kind == "drop_word":
        if len(units) < 2:
            return None
        i = rng.randrange(len(units))
        units.pop(i)
        if i >= len(units):
            units[-1][1] = ""
        return _rebuild(units).rstrip()

    if kind == "dup_word":
        i = rng.randrange(len(units))
        original_sep = units[i][1]
        units[i][1] = original_sep or " "
        units.insert(i + 1, [units[i][0], original_sep])
        return _rebuild(units)

    alnum_units = [
        (i, j) for i, u in enumerate(units) for j, c in enumerate(u[0]) if c.isalnum()
    ]
    if not alnum_units:
        return None

    if kind == "transpose":
        cands = [i for i, u in enumerate(units) if _swap_candidates(u[0])]
        if not cands:
            return None
        i = rng.choice(cands)
        word = units[i][0]
        j = rng.choice(_swap_candidates(word))
        chars = list(word)
        chars[j], chars[j + 1] = chars[j + 1], chars[j]
        units[i][0] = "".join(chars)
        return _rebuild(units)

    if kind == "substitute":
        # Nur Woerter mit mindestens zwei Zeichen: ein Tausch im
        # Einfachbuchstaben waere ohnehin ein Austausch des ganzen Tokens
        # und liefe als missing/extra statt als Tippfehler durch.
        cands = [
            (i, j)
            for i, u in enumerate(units)
            for j, c in enumerate(u[0])
            if c.isalnum() and len(u[0]) >= 2
        ]
        if not cands:
            return None
        i, j = rng.choice(cands)
        word = units[i][0]
        ch = word[j]
        pool = string.ascii_lowercase if ch.islower() else string.ascii_uppercase
        repl = rng.choice([c for c in pool if c != ch])
        units[i][0] = word[:j] + repl + word[j + 1 :]
        return _rebuild(units)

    raise ValueError(f"Unbekannter Fehlerkind: {kind}")


def plant_with_fallback(
    text: str, kind: str, rng: random.Random, kinds: Sequence[str] = ERROR_KINDS
) -> tuple[str, str] | None:
    """Probiert ``kind``, bei Nichtanwendbarkeit die uebrigen der ``kinds``.

    Returns:
        ``(verfaelschter_text, tatsaechlich_verwendeter_kind)`` oder
        ``None``, wenn gar kein Fehler anwendbar ist (Text ohne Buchstaben).
    """
    order = [kind, *[k for k in kinds if k != kind]]
    for k in order:
        out = plant_error(text, k, rng)
        if out is not None and out != text:
            return out, k
    return None


def format_counts(counts: dict[str, int]) -> str:
    """``"12 Treffer, 1 abweichend, 0 fehlt, 2 zusaetzlich"`` fuer die Ausgabe."""
    return (
        f"{counts.get('match', 0)} Treffer, {counts.get('mismatch', 0)} abweichend, "
        f"{counts.get('missing', 0)} fehlt, {counts.get('extra', 0)} zusaetzlich"
    )


def format_errors(errors: Sequence[dict], *, limit: int = 4) -> str:
    """Nicht-treffer-Felder als ``"status llm|tess"``-Kurzform fuer die Ausgabe."""
    parts = [
        f"{e['status']} {e['llm'] or '-'}|{e['tess'] or '-'}" for e in errors[:limit]
    ]
    return "; ".join(parts)
