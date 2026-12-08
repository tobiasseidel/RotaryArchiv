"""Wort-Geometrie: Position und Schriftgroesse aus einem hOCR-Lauf.

Aufruf::

    python -m src.rotary_archiv.ocr.word_geometry             # alles offen
    python -m src.rotary_archiv.ocr.word_geometry --seiten 20 # Probe
    python -m src.rotary_archiv.ocr.word_geometry --trocken   # zaehlt nur
    python -m src.rotary_archiv.ocr.word_geometry --zuruecksetzen

**Reihenfolge: erst ``word_backfill``, dann dieser Lauf.** Die Zuordnung
braucht die Wort-Zeilen als Anker -- auf einer Instanz, auf der der
Backfill noch nicht lief, traegt dieser Lauf trotzdem Geometrie ein und
markiert die Boxen; die neu erzeugten Wortzeilen blieben dann ohne
Position. ``--zuruecksetzen`` setzt Marken und Geometrie zurueck, damit
der Lauf nach einem Backfill von vorn laeuft. Am Ende meldet der Lauf
ehrlich, wie viele Wortzeilen ohne Geometrie geblieben sind.

Warum ein einziger Lauf: Position **und** Schriftgroesse kommen
gemeinsam aus demselben hOCR-Dokument -- ``x_size`` steht pro Zeile im
``ocr_line``-title. Ein zweiter Lauf nur fuer die Groesse wuerde die
Laufzeit verdoppeln (gemessen: 2,4 s je Seite; ueber alle 3.769 Seiten
rund 2,5 Stunden mit einem Worker, rund 38 Minuten mit vier).

Koordinatenraum: ``bboxes.bbox_pixel`` liegt bei fast allen Seiten im
0-1000-Raster, bei 156 von 3.769 Seiten (4,1 %) aber im eigenen Bildraum
des Vision-Modells (Werte bis 7575, z.B. Seite 16). Welcher Raum dort
gilt, ist aus der Seite allein nicht ablesbar -- deshalb beide Kandidaten
mit demselben Alignment bewerten und den hoeheren behalten (gemessen:
90-97 % gegenueber 10-31 % auf Normalseiten, 87-96 % gegenueber 0-24 %
auf Ueberlauf-Seiten; kein Kippen). Bei Gleichstand gewinnt das
Normatraster.

Deskew: die Boxen liegen im gedrehten Raum, deshalb wird **vor** dem
hOCR-Lauf mit ``deskew_image(img, page.deskew_angle)`` gedreht --
Vorzeichen und ``expand=True`` wie in ``bbox_ocr.py``. Ohne Deskew faellt
die Deckung auf stark gedrehten Seiten auf rund 54 %.

Wiederholbar und unterbrechbar: es werden nur Seiten bearbeitet, deren
Boxen noch keine ``words_geometry_at`` tragen; nach jeder Seite wird
committet. Bei Abbruch (Strg+C, Container-Stop) macht der naechste Lauf
genau dort weiter. Die vier Worker rechnen (Bild, hOCR, Zuordnung),
geschrieben wird serialisiert im Hauptprozess -- SQLite hat genau einen
Schreiber.
"""

import argparse
from datetime import datetime
from difflib import SequenceMatcher
import json
import logging
import multiprocessing
import os
import re
import time

import sqlalchemy as sa
from sqlalchemy import func, select

from src.rotary_archiv.core.database import SessionLocal
from src.rotary_archiv.core.models import BBox, DocumentPage, Word
from src.rotary_archiv.ocr.tesseract_ocr import TESSERACT_AVAILABLE, TesseractOCR
from src.rotary_archiv.utils.image_utils import deskew_image
from src.rotary_archiv.utils.textnorm import normalize_word

logger = logging.getLogger(__name__)

# Aufloesung des Laufs -- dieselbe wie in den Messungen, die diese Variante
# freigegeben haben. hOCR ``x_size`` ist in Pixeln dieser Aufloesung;
# gespeichert wird in Punkten (dpi-unabhaengig), 200 dpi = 0.36 px->pt.
SEITEN_DPI = 200
PT_VON_PX = 72 / SEITEN_DPI

# Kandidaten fuer den Koordinatenraum von bboxes.bbox_pixel.
RAUM_NORM = (1000, 1000)  # Normatraster, gilt auf 95,9 % der Seiten
# Der zweite Kandidat ist der quadratische Canvas der Seitenhoehe -- er
# faengt die Seiten, deren LLM-Koordinaten im eigenen Bildraum liegen.

SCHWELLE_DESKEW = 0.1  # Grad, ab denen gedreht wird (wie in api/pages.py)
SCHWELLE_SCORE = 0.5  # ab hier gilt die Zuordnung einer Seite als tragfaehig
FORTSCHRITT_JE = 25  # Seiten je Fortschrittszeile
FENSTER_BOXEN = 900  # Boxen je UPDATE (Bind-Parameter-Limit im Blick)

# hOCR-Elemente der Leserichtung. ``ocr_line`` ist bei Tesseract ein
# ``span``, ``title`` benutzt einfache Anfuehrungszeichen -- erlaubt sind
# beide, weil andere hOCR-Schreiber doppelt setzen. ``x_size`` steht mit
# Leerzeichen und ohne ``=`` im title der Zeile, ``x_wconf`` im Wort.
_TITEL_RE = re.compile(
    r"""class=["'](ocr_line|ocr_textfloat|ocrx_word)["']"""
    r"""[^>]*title=["']bbox\s+(-?\d+)\s+(-?\d+)\s+(-?\d+)\s+(-?\d+)([^"']*)["']"""
    r"""[^>]*>([^<]*)<"""
)
_X_SIZE_RE = re.compile(r"x_size\s+([0-9.]+)")
_X_WCONF_RE = re.compile(r"x_wconf\s+(\d+)")


def parse_hocr(hocr: str) -> list[dict]:
    """hOCR in eine Wortliste in Leserichtung umwandeln.

    Leserichtung wie in der Messung, die die Deckung freigegeben hat:
    Zeilen nach y (oben nach unten), Woerter in der Zeile nach x --
    nicht nach der Reihenfolge im Dokument und nicht nach der
    Boxmitte, beides zerstoert die Lesefolge. Silbentrennungen ueber
    Zeilenumbruch werden fusioniert (``Ze-`` + ``menteinspritzungen``
    -> ein Wort).

    Jedes Wort traegt die ``x_size`` seiner Zeile (Schriftgroesse in
    Pixeln der Eingabe) und die ``x_wconf``-Konfidenz mit; beides fehlt
    als ``None``, wenn Tesseract es nicht mitgeschrieben hat.
    """
    zeilen: list[list[dict]] = []
    aktuell: list[dict] | None = None
    groesse: float | None = None
    for klasse, x1, y1, x2, y2, titel, text in _TITEL_RE.findall(hocr):
        if klasse in ("ocr_line", "ocr_textfloat"):
            if aktuell:
                zeilen.append(aktuell)
            aktuell = []
            m = _X_SIZE_RE.search(titel)
            groesse = float(m.group(1)) if m else None
            continue
        roh = text.strip()
        if not roh:
            continue
        if aktuell is None:
            # Wort ohne vorgestellte Zeile -- selten, aber haltbar
            aktuell = []
        mc = _X_WCONF_RE.search(titel)
        aktuell.append(
            {
                "box": (int(x1), int(y1), int(x2), int(y2)),
                "text": roh,
                "conf": int(mc.group(1)) if mc else None,
                "size": groesse,
            }
        )
    if aktuell:
        zeilen.append(aktuell)

    geordnet = []
    for wortliste in zeilen:
        if not wortliste:
            continue
        wortliste.sort(key=lambda p: p["box"][0])
        geordnet.append((min(p["box"][1] for p in wortliste), wortliste))
    geordnet.sort(key=lambda p: p[0])
    flach = [p for _y, w in geordnet for p in w]

    # Silbentrennung fusionieren: Bindestrich am Zeilenende + Wort mit
    # Kleinbuchstaben am Anfang der naechsten Zeile.
    erg: list[dict] = []
    i = 0
    while i < len(flach):
        wort = flach[i]
        naechstes = flach[i + 1] if i + 1 < len(flach) else None
        if (
            wort["text"].endswith("-")
            and naechstes
            and naechstes["text"][:1].islower()
            and not naechstes["text"][:1].isdigit()
        ):
            b1, b2 = wort["box"], naechstes["box"]
            konfidenzen = [
                c for c in (wort["conf"], naechstes["conf"]) if c is not None
            ]
            erg.append(
                {
                    "box": (
                        min(b1[0], b2[0]),
                        min(b1[1], b2[1]),
                        max(b1[2], b2[2]),
                        max(b1[3], b2[3]),
                    ),
                    "text": wort["text"][:-1] + naechstes["text"],
                    "conf": min(konfidenzen) if konfidenzen else None,
                    "size": wort["size"],
                }
            )
            i += 2
            continue
        erg.append(wort)
        i += 1
    return erg


def alignierung(
    db_schluessel: list[str], tess_schluessel: list[str]
) -> tuple[int, dict[int, int]]:
    """SequenceMatcher ueber zwei normalisierte Wortlisten.

    Richtung wie ``clean_text.map_llm_words``: die DB-Liste (Lesefolge der
    Box) gegen die Tesseract-Liste (Leserichtung der Seite). Geliefert wird
    die Zahl der gedeckten DB-Woerter und die Paarung
    ``{db_index: tess_index}`` -- nur aus ``equal`` und ``replace``, denn
    nur diese Paare tragen eine Position. ``insert``/``delete`` lassen das
    Wort ohne Geometrie (NULL), statt ihm eine fremde Box zu geben.

    Ausgegeben hat diese Richtung 94,9 % gedeckter DB-Woerter; die fruehere
    Sortierung nach Boxmitte kam nur auf 64,6 %, weil sie die
    Leserichtung zerstoerte.
    """
    zuordnung: dict[int, int] = {}
    if not db_schluessel or not tess_schluessel:
        return 0, zuordnung
    treffer = 0
    sm = SequenceMatcher(None, db_schluessel, tess_schluessel, autojunk=False)
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag in ("equal", "replace"):
            n = min(i2 - i1, j2 - j1)
            treffer += n
            for k in range(n):
                zuordnung[i1 + k] = j1 + k
    return treffer, zuordnung


def _auf_bild(
    rect, raum_b: int, raum_h: int, pw: int, ph: int
) -> tuple[float, float, float, float]:
    """Rechteck aus dem Koordinatenraum (raum_b, raum_h) in Pixel des Seitenbildes."""
    return (
        rect[0] / raum_b * pw,
        rect[1] / raum_h * ph,
        rect[2] / raum_b * pw,
        rect[3] / raum_h * ph,
    )


def zuordne_seite(
    kasten: list, woerter: list[dict], pw: int, ph: int, raum: tuple[int, int]
) -> tuple[int, int, list[dict]]:
    """Alle Kasten einer Seite in einem Koordinatenraum zuordnen.

    ``kasten`` ist eine Liste ``(bbox_id, rect, [(wort_id, schluessel), ...])``
    in Reihenfolge der Box, ``woerter`` das Ergebnis von :func:`parse_hocr`
    in Leserichtung. Geliefert wird ``(treffer, db_gesamt, updates)`` -- die
    Updates tragen bereits die Zielwerte in 0-1000-Raster (dasselbe Raster
    wie ``bboxes.bbox_pixel``, damit Frontend und Suche dieselben
    Koordinaten lesen) und die Schriftgroesse in Punkten.
    """
    raum_b, raum_h = raum
    treffer_ges = 0
    db_ges = 0
    updates: list[dict] = []
    for _bbox_id, rect, zeilen in kasten:
        if not zeilen:
            continue
        x1, y1, x2, y2 = _auf_bild(rect, raum_b, raum_h, pw, ph)
        drin: list[tuple[str, dict]] = []
        for wort in woerter:
            wx1, wy1, wx2, wy2 = wort["box"]
            if wx2 < x1 or wx1 > x2 or wy2 < y1 or wy1 > y2:
                continue
            schluessel = normalize_word(wort["text"])
            if not schluessel:
                # reine Satzzeichen tragen keinen Suchschluessel und
                # gehoeren keinem DB-Wort zu
                continue
            drin.append((schluessel, wort))
        treffer, paarung = alignierung([z[1] for z in zeilen], [s for s, _ in drin])
        treffer_ges += treffer
        db_ges += len(zeilen)
        for db_i, tess_i in paarung.items():
            wort_id = zeilen[db_i][0]
            tw = drin[tess_i][1]
            bx1, by1, bx2, by2 = tw["box"]
            updates.append(
                {
                    "vid": wort_id,
                    "x1": round(bx1 / pw * 1000),
                    "y1": round(by1 / ph * 1000),
                    "x2": round(bx2 / pw * 1000),
                    "y2": round(by2 / ph * 1000),
                    "font_size": (
                        round(tw["size"] * PT_VON_PX, 2) if tw["size"] else None
                    ),
                    "tess_conf": tw["conf"],
                }
            )
    return treffer_ges, db_ges, updates


def waehle_raum(
    kasten: list, woerter: list[dict], pw: int, ph: int
) -> tuple[tuple[int, int], int, int, list[dict]]:
    """Beide Koordinatenraeume bewerten, den hoeheren behalten.

    Bei Gleichstand (und bei Seiten ohne DB-Woerter) gewinnt das
    Normatraster -- der Normalfall soll nie vom Canvas-Verdacht leben.
    """
    raeume = (RAUM_NORM, (max(pw, ph), max(pw, ph)))
    best = None
    for raum in raeume:
        treffer, db_ges, updates = zuordne_seite(kasten, woerter, pw, ph, raum)
        if best is None or treffer > best[1]:
            best = (raum, treffer, db_ges, updates)
    return best


def _lade_bild(session, page):
    """Seitenbild wie in den Messungen: 200 dpi, dann Deskew.

    Konvention: die Boxen liegen im gedrehten Raum, deshalb wird **vor**
    dem hOCR-Lauf gedreht -- Vorzeichen ``+a`` und ``expand=True`` wie in
    ``bbox_ocr.py``. Ohne Deskew faellt die Deckung auf stark gedrehten
    Seiten auf rund 54 %. Der Lader selbst ist derselbe wie in der
    Bild-API, damit Renderdpi und Seitenlogik identisch bleiben -- der
    Import steht deshalb hier statt oben: die Messungen liefen genau
    damit, und der CLI-Import bleibt leicht.
    """
    from src.rotary_archiv.api.pages import _load_page_as_pil

    bild = _load_page_as_pil(page, session, dpi=SEITEN_DPI)
    winkel = page.deskew_angle
    if winkel is not None and abs(winkel) > SCHWELLE_DESKEW:
        bild = deskew_image(bild, winkel)
    return bild


def _hocr_lauf(bild) -> dict:
    """Ein hOCR-Lauf ueber das Bild (Tesseract per subprocess)."""
    return TesseractOCR().extract_hocr(bild)


def seite_berechnen(page_id: int, session_factory=None) -> dict:
    """Eine Seite rechnen: Bild laden, hOCR laufen, Zuordnung bestimmen.

    Schreibt nichts -- das Ergebnis geht als dict an den Hauptprozess, der
    pro Seite committet. Ein Fehler in einer Seite landet in
    ``erg["fehler"]`` und laeuft den Lauf nicht mit: die Seite bleibt
    unmarkiert und wird beim naechsten Versuch abgeholt.
    """
    factory = session_factory or SessionLocal
    erg = {
        "page_id": page_id,
        "fehler": None,
        "box_ids": [],
        "offen_ohne_woerter": False,
        "updates": [],
        "raum": None,
        "score": None,
        "treffer": 0,
        "db_woerter": 0,
    }
    try:
        with factory() as session:
            page = session.get(DocumentPage, page_id)
            if page is None:
                erg["fehler"] = "Seite nicht in der Datenbank"
                return erg

            boxen_rows = session.execute(
                select(BBox.id, BBox.bbox_pixel, BBox.words_extracted_at)
                .where(BBox.page_id == page_id)
                .order_by(BBox.id)
            ).all()
            # Alle Boxen der Seite werden markiert, auch die ohne
            # verwertbare Geometrie -- sonst waere die Seite bei jedem
            # Lauf wieder offen. Nur solange nicht, bis keine Box mehr auf
            # Wortzeilen wartet (siehe _schreibe).
            erg["box_ids"] = [r.id for r in boxen_rows]
            erg["offen_ohne_woerter"] = any(r[2] is None for r in boxen_rows)

            wort_rows = session.execute(
                select(Word.id, Word.bbox_id, Word.normalized)
                .where(Word.page_id == page_id)
                .order_by(Word.bbox_id, Word.ord)
            ).all()

            bild = _lade_bild(session, page)
            pw, ph = bild.size
            hocr_erg = _hocr_lauf(bild)
            if hocr_erg.get("error"):
                erg["fehler"] = hocr_erg["error"]
                return erg
            woerter = parse_hocr(hocr_erg["hocr"])

            pro_box: dict[int, list[tuple[int, str]]] = {}
            for wort_id, bbox_id, norm in wort_rows:
                pro_box.setdefault(bbox_id, []).append((wort_id, norm))

            kasten = []
            for bbox_id, bp, _words_at in boxen_rows:
                rect = json.loads(bp) if isinstance(bp, str) else bp
                if not isinstance(rect, (list, tuple)) or len(rect) != 4:
                    continue
                kasten.append((bbox_id, rect, pro_box.get(bbox_id, [])))

            raum, treffer, db_ges, updates = waehle_raum(kasten, woerter, pw, ph)
            erg.update(
                raum=raum,
                treffer=treffer,
                db_woerter=db_ges,
                updates=updates,
                score=treffer / db_ges if db_ges else None,
            )
    except Exception as e:  # -- eine kaputte Seite stoppt den Lauf nicht
        erg["fehler"] = f"{type(e).__name__}: {e}"
        logger.exception("Seite %s konnte nicht bearbeitet werden", page_id)
    return erg


def _schreibe(session, erg: dict) -> None:
    """Ein Seiten-Ergebnis schreiben: Wort-Geometrie, dann Marken, Commit."""
    if erg["updates"]:
        # Core-Verbindung statt session.execute: bei einer Parameterliste
        # wuerde der ORM das als "bulk update by primary key" behandeln und
        # die Bind-Parameter meiner where-Klausel verweigern. Die
        # Bind-Namen entsprechen den Spaltennamen, damit die Parameter-
        # dicts der Anweisung direkt zugeordnet werden koennen.
        stmt = (
            sa.update(Word)
            .where(Word.id == sa.bindparam("vid"))
            .values(
                x1=sa.bindparam("x1"),
                y1=sa.bindparam("y1"),
                x2=sa.bindparam("x2"),
                y2=sa.bindparam("y2"),
                font_size=sa.bindparam("font_size"),
                tess_conf=sa.bindparam("tess_conf"),
            )
        )
        session.connection().execute(stmt, erg["updates"])

    jetzt = datetime.now()
    box_ids = erg["box_ids"]
    if erg.get("offen_ohne_woerter"):
        # Solange eine Box der Seite noch auf den Backfill wartet, bleibt
        # die Seite unmarkiert: die Marke heisst "alle Boxen dieser Seite
        # haben ihre Geometrie", und die spaeter eintreffenden Wortzeilen
        # der offenen Box wuerden sonst nie berechnet. Die vorhandenen
        # Wortzeilen bekommen ihre Position trotzdem -- der naechste Lauf
        # setzt sie ohnehin neu.
        logger.debug(
            "Seite %s nicht markiert -- offene Boxen warten auf den Backfill",
            erg["page_id"],
        )
    else:
        for i in range(0, len(box_ids), FENSTER_BOXEN):
            chunk = box_ids[i : i + FENSTER_BOXEN]
            session.execute(
                sa.update(BBox)
                .where(BBox.id.in_(chunk))
                .values(words_geometry_at=jetzt)
            )
    session.commit()


def _fortschritt_verarbeiten(
    session, erg: dict, zaehl: dict, ziel: int, start: float
) -> None:
    """Ein Worker-Ergebnis uebernehmen und bei Bedarf protokollieren."""
    if erg["fehler"]:
        zaehl["fehler"] += 1
        logger.error("Seite %s uebersprungen: %s", erg["page_id"], erg["fehler"])
    else:
        _schreibe(session, erg)
        zaehl["seiten"] += 1
        if erg.get("offen_ohne_woerter"):
            zaehl["seiten_offen_geblieben"] += 1
        zaehl["woerter_zugeordnet"] += len(erg["updates"])
        zaehl["db_woerter"] += erg["db_woerter"]
        zaehl["treffer"] += erg["treffer"]
        if erg["raum"] == RAUM_NORM:
            zaehl["raum_norm"] += 1
        elif erg["raum"] is not None:
            zaehl["raum_canvas"] += 1
        if erg["score"] is not None and erg["score"] < SCHWELLE_SCORE:
            zaehl["niedrig"] += 1
            logger.warning(
                "Seite %s: Zuordnung nur %.0f%%",
                erg["page_id"],
                erg["score"] * 100,
            )

    bearbeitet = zaehl["seiten"] + zaehl["fehler"]
    if bearbeitet and bearbeitet % FORTSCHRITT_JE == 0:
        _fortschritt(zaehl, ziel, start)


def _fortschritt(zaehl: dict, ziel: int, start: float) -> None:
    dauer = time.perf_counter() - start
    bearbeitet = zaehl["seiten"] + zaehl["fehler"]
    rate = bearbeitet / dauer if dauer > 0 else 0.0
    rest = max(ziel - bearbeitet, 0)
    eta_min = rest / rate / 60 if rate > 0 else 0.0
    deckung = zaehl["treffer"] / zaehl["db_woerter"] if zaehl["db_woerter"] else 0.0
    logger.info(
        "%s / %s Seiten, %s Woerter zugeordnet, Deckung %.1f%%, ETA %.0f min",
        f"{bearbeitet:,}",
        f"{ziel:,}" if ziel else "?",
        f"{zaehl['woerter_zugeordnet']:,}",
        deckung * 100,
        eta_min,
    )


def _neues_zaehl() -> dict:
    return {
        "offen": 0,
        "seiten": 0,
        "seiten_offen_geblieben": 0,
        "fehler": 0,
        "woerter_zugeordnet": 0,
        "db_woerter": 0,
        "treffer": 0,
        "raum_norm": 0,
        "raum_canvas": 0,
        "niedrig": 0,
        "woerter_gesamt": None,
        "ohne_zuordnung": None,
        "offen_nachher": None,
        "dauer_s": 0.0,
    }


def geometrie(
    session_factory=None,
    *,
    seiten: int | None = None,
    trocken: bool = False,
    worker: int = 1,
) -> dict:
    """Alle offenen Seiten mit Position und Schriftgroesse versehen.

    ``seiten`` begrenzt den Lauf auf die ersten N offenen Seiten -- fuer
    eine Probe, ohne die ganze DB zu schreiben. ``trocken`` zaehlt nur.
    ``worker>1`` laesst mehrere Prozesse rechnen; geschrieben wird
    trotzdem serial im Hauptprozess (ein SQLite-Schreiber).
    """
    factory = session_factory or SessionLocal
    start = time.perf_counter()
    zaehl = _neues_zaehl()

    with factory() as session:
        offen = session.scalar(
            select(func.count(func.distinct(BBox.page_id))).where(
                BBox.words_geometry_at.is_(None), BBox.page_id.is_not(None)
            )
        )
        stmt = (
            select(func.distinct(BBox.page_id))
            .where(BBox.words_geometry_at.is_(None), BBox.page_id.is_not(None))
            .order_by(BBox.page_id)
        )
        if seiten:
            stmt = stmt.limit(seiten)
        ids = [r[0] for r in session.execute(stmt).all()]

    zaehl["offen"] = offen or 0
    ziel = len(ids)
    logger.info(
        "%s Seiten offen%s",
        f"{zaehl['offen']:,}",
        f", bearbeite die ersten {ziel}" if seiten and ziel < zaehl["offen"] else "",
    )

    if not trocken and ids:
        with factory() as session:
            if worker > 1 and len(ids) > 1:
                kontext = multiprocessing.get_context("spawn")
                with kontext.Pool(min(worker, len(ids))) as pool:
                    for erg in pool.imap_unordered(seite_berechnen, ids):
                        _fortschritt_verarbeiten(session, erg, zaehl, ziel, start)
            else:
                for page_id in ids:
                    erg = seite_berechnen(page_id, factory)
                    _fortschritt_verarbeiten(session, erg, zaehl, ziel, start)

    # Ehrliche Endkontrolle: nicht jede Wortzeile muss eine Position haben.
    with factory() as session:
        zaehl["woerter_gesamt"] = session.scalar(select(func.count()).select_from(Word))
        zaehl["ohne_zuordnung"] = session.scalar(
            select(func.count())
            .select_from(Word)
            .join(BBox, Word.bbox_id == BBox.id)
            .where(Word.x1.is_(None), BBox.words_geometry_at.is_not(None))
        )
        zaehl["offen_nachher"] = session.scalar(
            select(func.count())
            .select_from(Word)
            .join(BBox, Word.bbox_id == BBox.id)
            .where(Word.x1.is_(None), BBox.words_geometry_at.is_(None))
        )

    zaehl["dauer_s"] = round(time.perf_counter() - start, 2)
    return zaehl


def reset(session_factory=None) -> dict:
    """Geometrie und Fortschrittsmarken loeschen -- fuer einen Neuaufbau.

    Die Wort-Zeilen selbst bleiben stehen (anders als beim Backfill): der
    Text war schon da, nur Position und Schriftgroesse werden neu
    bestimmt.
    """
    factory = session_factory or SessionLocal
    with factory() as session:
        woerter = session.execute(
            sa.update(Word).values(
                x1=None, y1=None, x2=None, y2=None, font_size=None, tess_conf=None
            )
        ).rowcount
        boxen = session.execute(sa.update(BBox).values(words_geometry_at=None)).rowcount
        session.commit()
    logger.info(
        "zurueckgesetzt: %s Woerter ohne Geometrie, %s Boxen offen", woerter, boxen
    )
    return {"woerter": woerter, "boxen": boxen}


def _zusammenfassung(zaehl: dict, *, trocken: bool) -> None:
    if trocken:
        mit_geo = (zaehl["woerter_gesamt"] or 0) - (
            (zaehl["ohne_zuordnung"] or 0) + (zaehl["offen_nachher"] or 0)
        )
        logger.info(
            "gezaehlt (trocken): %s Seiten offen, %s Wortzeilen, davon %s schon mit Geometrie",
            f"{zaehl['offen']:,}",
            f"{zaehl['woerter_gesamt']:,}",
            f"{mit_geo:,}",
        )
        return

    deckung = zaehl["treffer"] / zaehl["db_woerter"] if zaehl["db_woerter"] else 0.0
    anteil = (
        zaehl["woerter_zugeordnet"] / zaehl["woerter_gesamt"]
        if zaehl["woerter_gesamt"]
        else 0.0
    )
    logger.info(
        "fertig: %s von %s Seiten, %s Fehler, %.1f min",
        f"{zaehl['seiten']:,}",
        f"{zaehl['offen']:,}",
        zaehl["fehler"],
        zaehl["dauer_s"] / 60,
    )
    logger.info(
        "Geometrie: %s von %s Wortzeilen (%.1f%%), Deckung je Kasten %.1f%%",
        f"{zaehl['woerter_zugeordnet']:,}",
        f"{zaehl['woerter_gesamt']:,}",
        anteil * 100,
        deckung * 100,
    )
    logger.info(
        "Koordinatenraum: %s x 0-1000, %s x quadratischer Canvas; %s Seiten unter %.0f%% Deckung",
        f"{zaehl['raum_norm']:,}",
        f"{zaehl['raum_canvas']:,}",
        zaehl["niedrig"],
        SCHWELLE_SCORE * 100,
    )
    if zaehl["ohne_zuordnung"]:
        logger.warning(
            "%s Wortzeilen ohne Geometrie trotz bearbeiteter Box "
            "-- Tesseract fand sie nicht am Kasten",
            f"{zaehl['ohne_zuordnung']:,}",
        )
    if zaehl["offen_nachher"]:
        logger.warning(
            "%s Wortzeilen auf noch offenen Seiten -- Lauf unvollstaendig "
            "oder word_backfill lief nach diesem Lauf",
            f"{zaehl['offen_nachher']:,}",
        )
    if zaehl["seiten_offen_geblieben"]:
        logger.warning(
            "%s Seiten blieben wegen noch offener Boxen ohne Marke -- "
            "word_backfill zuerst, der naechste Lauf holt sie nach",
            f"{zaehl['seiten_offen_geblieben']:,}",
        )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Position und Schriftgroesse je Wort aus Tesseract-hOCR in words eintragen."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Reihenfolge: erst word_backfill, dann dieser Lauf.\n"
            "Wiederholbar und unterbrechbar: es werden nur Seiten ohne\n"
            "words_geometry_at bearbeitet, nach jeder Seite wird committet.\n"
            "Ein erneuter Aufruf setzt genau dort fort, wo der letzte endete."
        ),
    )
    parser.add_argument(
        "--seiten",
        type=int,
        default=None,
        help="nur die ersten N offenen Seiten bearbeiten",
    )
    parser.add_argument(
        "--worker",
        type=int,
        default=None,
        help=(
            "parallel rechnende Prozesse " f"(default: {min(4, os.cpu_count() or 1)})"
        ),
    )
    parser.add_argument(
        "--trocken", action="store_true", help="nur zaehlen, nichts schreiben"
    )
    parser.add_argument(
        "--zuruecksetzen",
        action="store_true",
        help="Geometrie und Fortschrittsmarken loeschen",
    )
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")

    if args.zuruecksetzen:
        reset(SessionLocal)
        return 0

    if not TESSERACT_AVAILABLE:
        logger.error(
            "pytesseract/Pillow nicht verfügbar -- Geometrie-Lauf abgebrochen."
        )
        return 1

    worker = args.worker if args.worker else min(4, os.cpu_count() or 1)
    zaehl = geometrie(
        SessionLocal, seiten=args.seiten, trocken=args.trocken, worker=worker
    )
    _zusammenfassung(zaehl, trocken=args.trocken)
    return 1 if zaehl["fehler"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
