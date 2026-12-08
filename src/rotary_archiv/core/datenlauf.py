"""Automatische Daten-Laeufe ohne Konsole: Backfill und Wort-Geometrie.

Die Produktiv-Instanz wird mit Portainer aus git gezogen und hat keine
Konsole, auf der man ``python -m src.rotary_archiv.ocr.word_backfill``
tippen koennte. Diese Routine nimmt die Stelle ein -- nach demselben
Muster wie die Alembic-Migrationen in ``main.py``: beim App-Start pruefen,
was offen ist, nachziehen, danach im Intervall nachlegen.

Zustandsagnostisch, nach denselben Regeln wie die Laeufe selbst:

* **Reihenfolge:** erst ``word_backfill``, dann ``word_geometry`` -- die
  Geometrie haengt an den Wortzeilen.
* Beide Laeufe arbeiten ueber ihre Fortschrittsmarken
  (``words_extracted_at`` / ``words_geometry_at``), sind bei "nichts
  offen" ein Noop und beliebig oft ausfuehrbar. Ein Abbruch (Neustart des
  Containers) laesst Seiten offen, der naechste Durchlauf holt sie nach.
* **Kein ``--zuruecksetzen``:** ein Neuaufbau der Worttabelle bleibt eine
  bewusste Handentscheidung, nie ein Seiteneffekt des Startvorgangs.
* Fehler werden ehrlich geloggt und die Routine laeuft weiter -- sie
  blockiert weder den Startvorgang noch ``/health``, und ein einzelner
  fehlgeschlagener Durchlauf stoppt das Intervall nicht.

Der Lauf selbst kann auf der NAS Stunden dauern (Tesseract ueber alle
Seiten), deshalb laeuft er in einem eigenen Thread hinter der API, nie im
Startup-Handler.
"""

import asyncio
import logging
import os
import shutil
import threading
import time

from sqlalchemy import func, select

from src.rotary_archiv.config import settings
from src.rotary_archiv.core.models import BBox

logger = logging.getLogger(__name__)

# Nur ein Durchlauf gleichzeitig: Startpruefung und Intervallpruefung
# duerfen sich nicht ueberschneiden -- der Geometrie-Lauf laeuft
# stundenlang, waehrend das Intervall weiter weiterlaufen wuerde.
_sperre = threading.Lock()

# Referenz auf den laufenden Task: ohne sie raeumt der Garbage Collector
# ihn ab, sobald niemand mehr draufzeigt.
_task: asyncio.Task | None = None


def _offen(session_factory) -> tuple[int, int]:
    """(Boxen ohne Wortzeilen, Seiten ohne Geometrie) -- zwei Zaehl-Queries.

    Dasselbe Kriterium wie die Laeufe selbst, nur frueher gefragt: so
    kostet ein Durchlauf ohne offene Arbeit nur diese beiden Queries und
    erzeugt kein Fortschritts-Log, wenn nichts zu tun ist.
    """
    with session_factory() as session:
        boxen = (
            session.scalar(
                select(func.count())
                .select_from(BBox)
                .where(BBox.words_extracted_at.is_(None))
            )
            or 0
        )
        seiten = (
            session.scalar(
                select(func.count(func.distinct(BBox.page_id)))
                .select_from(BBox)
                .where(BBox.words_geometry_at.is_(None), BBox.page_id.is_not(None))
            )
            or 0
        )
    return boxen, seiten


def tesseract_da() -> bool:
    """Liegt das Tesseract-Binary im PATH?

    ``TESSERACT_AVAILABLE`` prueft nur den Python-Import (pytesseract,
    PIL); im Container-Image kann das Binary trotzdem fehlen -- dann
    wuerde der Geometrie-Lauf jede einzelne Seite als Fehler melden.
    Deshalb hier der Blick auf das Binary selbst.
    """
    from src.rotary_archiv.ocr.tesseract_ocr import TESSERACT_AVAILABLE

    if not TESSERACT_AVAILABLE:
        return False
    return shutil.which(settings.tesseract_cmd or "tesseract") is not None


def _worker_anzahl() -> int:
    """Konfigurierte Workerzahl, sonst min(4, CPU) -- derselbe Default wie bei der CLI."""
    if settings.auto_backfill_worker > 0:
        return settings.auto_backfill_worker
    return max(1, min(4, os.cpu_count() or 1))


def datenlauf(session_factory=None, *, worker: int | None = None) -> dict:
    """Ein Durchlauf: pruefen, was offen ist, in Reihenfolge nachziehen.

    Liefert die Zaehler fuer Log und Tests. Wirft keine Exception -- ein
    Fehlschlag ist ein Log-Eintrag, kein Grund, die Routine zu beenden
    (sonst bliebe sie fuer immer stehen oder stuerbe still ab).
    """
    from src.rotary_archiv.core.database import SessionLocal
    from src.rotary_archiv.ocr import word_backfill, word_geometry

    factory = session_factory or SessionLocal
    start = time.perf_counter()
    boxen, seiten = _offen(factory)
    erg: dict = {
        "boxen_offen": boxen,
        "seiten_offen": seiten,
        "backfill": None,
        "geometrie": None,
        "geometrie_uebersprungen": None,
        "dauer_s": 0.0,
    }
    if not boxen and not seiten:
        logger.debug("Daten-Lauf: Backfill und Geometrie vollstaendig -- nichts offen")
        return erg

    logger.info(
        "Daten-Lauf: %s Boxen und %s Seiten offen",
        f"{boxen:,}" if boxen else 0,
        f"{seiten:,}" if seiten else 0,
    )

    if boxen:
        try:
            zaehl = word_backfill.backfill(factory)
            erg["backfill"] = zaehl
            logger.info(
                "Daten-Lauf/Backfill fertig: %s Boxen, %s Wortzeilen in %.1f s",
                f"{zaehl['boxen']:,}",
                f"{zaehl['woerter']:,}",
                zaehl["dauer_s"],
            )
        except Exception:
            logger.error(
                "Daten-Lauf/Backfill FEHLGESCHLAGEN -- neue Boxen bleiben ohne "
                "Wortzeilen, der naechste Durchlauf holt sie nach:",
                exc_info=True,
            )

    if seiten:
        if not tesseract_da():
            # Kein Durchlauf mit Fehler pro Seite: ohne das Binary waere
            # jeder Versuch derselbe Mitzelton in derselben Groesse.
            erg["geometrie_uebersprungen"] = "tesseract"
            logger.warning(
                "Daten-Lauf/Geometrie uebersprungen -- Tesseract nicht gefunden "
                "(Befehl: %s). Die Wortzeilen behalten ihre Position offen, der "
                "naechste Durchlauf versucht es erneut.",
                settings.tesseract_cmd,
            )
        else:
            try:
                zaehl = word_geometry.geometrie(
                    factory,
                    worker=worker if worker is not None else _worker_anzahl(),
                )
                erg["geometrie"] = zaehl
                logger.info(
                    "Daten-Lauf/Geometrie fertig: %s von %s Seiten, %s Wortzeilen "
                    "mit Position, %s Fehler in %.1f s",
                    f"{zaehl['seiten']:,}",
                    f"{zaehl['offen']:,}",
                    f"{zaehl['woerter_gesamt'] - zaehl['ohne_zuordnung']:,}"
                    if zaehl["woerter_gesamt"] is not None
                    else "?",
                    zaehl["fehler"],
                    zaehl["dauer_s"],
                )
            except Exception:
                logger.error(
                    "Daten-Lauf/Geometrie FEHLGESCHLAGEN -- die naechste "
                    "Berechnung holt die Seiten nach:",
                    exc_info=True,
                )

    erg["dauer_s"] = round(time.perf_counter() - start, 2)
    return erg


def _durchlauf_mit_sperre() -> None:
    """Ein Durchlauf, wenn kein anderer laeuft -- sonst ueberspringen."""
    if not _sperre.acquire(blocking=False):
        logger.debug("Daten-Lauf: laeuft bereits, Pruefung uebersprungen")
        return
    try:
        datenlauf()
    except Exception:
        # Zweite Auffangebene: auch ein Fehler beim Zaehlen oder in der
        # Konfiguration darf die Intervall-Schleife nicht beenden.
        logger.error("Daten-Lauf FEHLGESCHLAGEN:", exc_info=True)
    finally:
        _sperre.release()


async def schleife() -> None:
    """Erst beim Start, dann im Intervall -- bis die App beendet wird."""
    while True:
        await asyncio.to_thread(_durchlauf_mit_sperre)
        if settings.auto_backfill_interval_min <= 0:
            logger.info(
                "Daten-Lauf: nur beim Start geprueft " "(AUTO_BACKFILL_INTERVAL_MIN=0)"
            )
            return
        await asyncio.sleep(settings.auto_backfill_interval_min * 60)


def starten() -> None:
    """Die Routine im Hintergrund anstoßen (vom Startup-Handler aufgerufen).

    Der Task laeuft neben der API: /health und der erste Request
    warten nicht auf die Laeufe.
    """
    global _task
    if _task is not None and not _task.done():
        logger.debug("Daten-Lauf: laeuft bereits, erneutes Starten uebersprungen")
        return
    _task = asyncio.create_task(schleife())  # - Modul-Referenz haelt
    logger.info(
        "Daten-Lauf gestartet (Intervall %s min, %s Worker)",
        settings.auto_backfill_interval_min or "keins",
        _worker_anzahl(),
    )
