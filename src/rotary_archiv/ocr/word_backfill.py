"""Wort-Tabelle fuellen: ``bboxes.text`` -> ``words``.

Aufruf::

    python -m src.rotary_archiv.ocr.word_backfill            # alles offen
    python -m src.rotary_archiv.ocr.word_backfill --boxes 50  # Probe
    python -m src.rotary_archiv.ocr.word_backfill --dry-run   # zaehlt nur
    python -m src.rotary_archiv.ocr.word_backfill --reset     # alles neu

Warum ein eigenes Kommando und keine Start-Migration: der Aufbau schreibt
rund 2,64 Mio Zeilen (164 MB mit drei Indizes, gemessen auf einer 1:1-Kopie
der Live-DB: 44 s). Das ist begrenzt, aber linear mit der Zahl der Boxen --
auf einem groesseren Bestand wird daraus Minuten, und die gehoeren nicht in
den App-Start. Der Lauf ist deshalb selbstbeschrankend statt vorsortiert: er
arbeitet nur ``words_extracted_at IS NULL`` ab und markiert nach jedem Fenster.

Gebaut wird aus ``bboxes.text`` (LLM-Boxtext), **nicht** aus
``ocr_results.bbox_data``. Die 331 MB JSON bleiben unberuehrt; der LLM-Text
ist derselbe Inhalt, nur ohne den Umweg.

Nach jedem Fenster wird committet -- Abbruch (Strg+C, Container-Stop) laesst
die DB in einem gueltigen Zustand, und der naechste Lauf macht weiter, statt
von vorn zu beginnen.
"""

import argparse
from datetime import datetime
import logging
import time

import sqlalchemy as sa
from sqlalchemy import func, select

from src.rotary_archiv.core.database import SessionLocal
from src.rotary_archiv.core.models import BBox, Word
from src.rotary_archiv.utils.textnorm import normalize_word, split_tokens

logger = logging.getLogger(__name__)

# Boxen je Transaktion. 1000 Boxen sind rund 27.600 Wort-Zeilen -- genug fuer
# einen effizienten Stapel, klein genug, um bei Abbruch nichts zu verlieren.
STANDARD_FENSTER = 1000


def extract_word_rows(
    text: str | None, *, bbox_id: int, page_id: int | None
) -> tuple[list[dict], int]:
    """Eine Box in Wort-Zeilen zerlegen: (Zeilen, verworfene Tokens).

    ``ord`` ist die Position im Zerlegungs-Ergebnis und bleibt auch dann
    erhalten, wenn ein Token verworfen wird -- sonst verschiebt sich die
    Lesereihenfolge und der Prueflauf, der sie braucht, sieht eine andere
    Reihenfolge als der Scan.

    Zerlegt wird nach ``split_tokens``, also wie Google: ``CLUB·DRESDEN``
    ergibt zwei Zeilen mit ``ord`` und ``ord+1``. Genau diese Nachbarschaft
    in ``ord`` prueft die Suche nach einer Wortgruppe -- mit der frueheren
    Zerlegung waere ``CLUB·DRESDEN`` eine Zeile gewesen und die Gruppe
    ``club dresden`` haette sie nicht gefunden.

    ``text`` traegt das Token, ``normalized`` den Vergleichsschluessel.
    ``split_tokens`` liefert nur Buchstaben- und Ziffernfolgen, deshalb ist
    der Schluessel hier nie leer und ``verworfene_tokens`` strukturell 0.
    Der Zaehler bleibt als Pruefung stehen: sollte die Zerlegung einmal
    wieder Satzzeichen mitliefern, weist der Lauf das aus, statt es zu
    verschweigen.
    """
    zeilen: list[dict] = []
    roh = split_tokens(text)
    for position, wort in enumerate(roh):
        schluessel = normalize_word(wort)
        if not schluessel:
            continue
        zeilen.append(
            {
                "bbox_id": bbox_id,
                "page_id": page_id,
                "ord": position,
                "text": wort,
                "normalized": schluessel,
            }
        )
    return zeilen, len(roh) - len(zeilen)


def backfill(
    session_factory,
    *,
    fenster: int = STANDARD_FENSTER,
    boxen: int | None = None,
    trocken: bool = False,
) -> dict:
    """Alle noch offenen Boxen in Wort-Zeilen ueberfuehren.

    ``boxen`` begrenzt den Lauf auf die ersten N offenen Boxen -- fuer eine
    Probe auf der Produktions-Instanz, ohne die ganze DB zu schreiben.
    ``trocken`` zaehlt nur und schreibt nichts.
    """
    start = time.perf_counter()
    zaehl = {
        "boxen": 0,
        "woerter": 0,
        "verworfene_tokens": 0,
        "leere_boxen": 0,
        "fenster": 0,
    }

    with session_factory() as session:
        offen = session.scalar(
            select(func.count())
            .select_from(BBox)
            .where(BBox.words_extracted_at.is_(None))
        )
        logger.info("%s Boxen ohne Wort-Zeilen", f"{offen:,}" if offen else 0)
        ziel = min(boxen, offen) if boxen else offen

        letzte_id = 0
        while True:
            fenster_rows = session.execute(
                select(BBox.id, BBox.text, BBox.page_id)
                .where(BBox.words_extracted_at.is_(None), BBox.id > letzte_id)
                .order_by(BBox.id)
                .limit(fenster)
            ).all()
            if not fenster_rows:
                break
            letzte_id = fenster_rows[-1].id

            ids = [r.id for r in fenster_rows]
            zeilen: list[dict] = []
            verworfen = 0
            for row in fenster_rows:
                zeile, weggelassen = extract_word_rows(
                    row.text, bbox_id=row.id, page_id=row.page_id
                )
                zeilen.extend(zeile)
                verworfen += weggelassen

            if not trocken:
                # Fenster wiederholen darf nicht doppelt schreiben: erst
                # raeumen, dann neu fuellen -- deshalb ist der Lauf beliebig
                # oft ausfuehrbar.
                session.execute(sa.delete(Word).where(Word.bbox_id.in_(ids)))
                if zeilen:
                    session.execute(sa.insert(Word), zeilen)
                session.execute(
                    sa.update(BBox)
                    .where(BBox.id.in_(ids))
                    .values(words_extracted_at=datetime.now())
                )
                session.commit()

            zaehl["boxen"] += len(fenster_rows)
            zaehl["woerter"] += len(zeilen)
            zaehl["verworfene_tokens"] += verworfen
            zaehl["leere_boxen"] += sum(1 for row in fenster_rows if not row.text)
            zaehl["fenster"] += 1

            if boxen and zaehl["boxen"] >= ziel:
                break

            _fortschritt(zaehl, ziel, start)

        if not trocken and not boxen and zaehl["boxen"]:
            # Ohne Statistik faellt SQLite auf Volltabellen-Scans zurueck,
            # sobald die Tabelle gross ist -- zwei Sekunden, die sich
            # bei jeder Suche bezahlt machen.
            session.execute(sa.text("ANALYZE"))
            session.commit()

        zaehl["eindeutige_schluessel"] = (
            session.scalar(sa.select(func.count(func.distinct(Word.normalized))))
            if not trocken
            else None
        )

    zaehl["dauer_s"] = round(time.perf_counter() - start, 2)
    return zaehl


def _fortschritt(zaehl: dict, ziel: int | None, start: float) -> None:
    dauer = time.perf_counter() - start
    rate = zaehl["boxen"] / dauer if dauer > 0 else 0.0
    rest = (ziel or zaehl["boxen"]) - zaehl["boxen"]
    eta = rest / rate if rate > 0 else 0.0
    logger.info(
        "%s / %s Boxen, %s Woerter, %.1f Boxen/s, ETA %.0f s",
        f"{zaehl['boxen']:,}",
        f"{ziel:,}" if ziel else "?",
        f"{zaehl['woerter']:,}",
        rate,
        eta,
    )


def reset(session_factory) -> dict:
    """Wort-Zeilen und Fortschrittsmarken loeschen -- fuer einen Neuaufbau."""
    with session_factory() as session:
        woerter = session.execute(sa.delete(Word)).rowcount
        boxen = session.execute(
            sa.update(BBox).values(words_extracted_at=None)
        ).rowcount
        session.commit()
    logger.info(
        "zurueckgesetzt: %s Wort-Zeilen geloescht, %s Boxen offen", woerter, boxen
    )
    return {"woerter": woerter, "boxen": boxen}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Wort-Tabelle words aus bboxes.text aufbauen.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Wiederholbar und unterbrechbar: es werden nur Boxen ohne\n"
            "words_extracted_at bearbeitet, nach jedem Fenster wird committet.\n"
            "Ein erneuter Aufruf setzt genau dort fort, wo der letzte endete."
        ),
    )
    parser.add_argument(
        "--fenster",
        type=int,
        default=STANDARD_FENSTER,
        help="Boxen je Transaktion (default: %(default)s)",
    )
    parser.add_argument(
        "--boxen",
        type=int,
        default=None,
        help="nur die ersten N offenen Boxen bearbeiten",
    )
    parser.add_argument(
        "--trocken", action="store_true", help="nur zaehlen, nichts schreiben"
    )
    parser.add_argument(
        "--zuruecksetzen",
        action="store_true",
        help="alle Wort-Zeilen und Marken loeschen",
    )
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")

    if args.zuruecksetzen:
        reset(SessionLocal)
        return 0

    zaehl = backfill(
        SessionLocal, fenster=args.fenster, boxen=args.boxen, trocken=args.trocken
    )
    logger.info(
        "%s: %s Boxen, %s Woerter%s, %s s",
        "gezaehlt (trocken)" if args.trocken else "fertig",
        f"{zaehl['boxen']:,}",
        f"{zaehl['woerter']:,}",
        f", {zaehl['eindeutige_schluessel']:,} eindeutige Schluessel"
        if zaehl["eindeutige_schluessel"]
        else "",
        zaehl["dauer_s"],
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
