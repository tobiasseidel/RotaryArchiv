"""Volltextsuche ueber die Worttabelle -- mit Rueckfallebene auf ilike.

Der Suchschluessel ist `textnorm.normalize_word`, derselbe, mit dem
`word_backfill` die Tabelle gefuellt hat. Das ist die Bedingung dafuer, dass
Suche und Prueflauf dasselbe meinen: wenn die DB nach ``Club Dresden`` sucht
und der Prueflauf ``CLUB-DRESDEN`` prueft, faellt der Unterschied erst im
Betrieb auf, wo niemand mehr weiss, welche der beiden Stellen recht hat.

Zwei Faelle muessen unterscheidbar bleiben:

* **Worttabelle gefuellt** -- Index-Abfrage, ganze Woerter, Mehrwort-Queries
  als UND ueber ``INTERSECT``.
* **Worttabelle leer oder noch nicht aufgebaut** -- auf einer frischen
  Instanz waere ``words`` schlicht leer. Dann faellt die Suche auf das
  bisherige ``ilike`` zurueck, statt trefferlos zu sein.

Welcher Weg beschritten wurde, wird zurueckgegeben und nicht verschwiegen.
Die beiden Wege durchsuchen verschiedene Quellen (`bboxes.text` gegen
`ocr_results.text`), und eine Trefferliste, deren Herkunft niemand kennt,
laesst sich nicht beurteilen.
"""

from typing import NamedTuple

from sqlalchemy import select
from sqlalchemy.orm import Session

from src.rotary_archiv.core.models import DocumentPage, OCRResult, Word
from src.rotary_archiv.utils.textnorm import normalize_word, split_words

QUELLE_INDEX = "index"
QUELLE_ILIKE = "ilike"
QUELLE_LEER = "leer"


class SuchTreffer(NamedTuple):
    """Ergebnis einer Suche: wo gefunden, und wie."""

    page_ids: list[int]
    quelle: str
    schluessel: list[str]


def schluessel_aus(begriff: str) -> list[str]:
    """Suchbegriff in normalisierte Vergleichsschluessel zerlegen.

    ``"Club Dresden"`` -> ``["club", "dresden"]``. Wird kein Schluessel
    uebrig (z.B. nur Satzzeichen), ist die Liste leer -- eine Suche danach
    wuerde jeden Text treffen, deshalb ist sie hier statt beim Aufrufer
    verboten.
    """
    return [key for key in (normalize_word(w) for w in split_words(begriff)) if key]


def verbundener_schluessel(schluessel: list[str]) -> list[str]:
    """Zusaetzliche Suchalternative: alle Schluessel als ein Wort verbunden.

    Der LLM-Text schreibt ``ROTARY CLUB·DRESDEN`` als **ein** Token, dessen
    Schluessel ``clubdresden`` ist. Wer ``Club Dresden`` tippt, sucht genau
    diese Ueberschrift -- und eine reine UND-Suche ueber
    ``["club", "dresden"]`` findet sie nicht, weil die zwei Woerter im
    gespeicherten Text nicht getrennt stehen. In der Live-Kopie sind das
    194 Seiten, die sonst unter den Tisch faelen.

    Fuer ein einzelnes Wort gibt es nichts zu verbinden, deshalb leer.
    """
    if len(schluessel) < 2:
        return []
    return ["".join(schluessel)]


def hat_worttabelle(db: Session) -> bool:
    """Ob ueberhaupt Wort-Zeilen vorliegen.

    Eine einzelne Zeile genuegt als Probe: auf einer Instanz, die den
    Backfill noch nicht gelaufen hat, kostet das nichts, und der Aufrufer
    weiss, dass er zurueckfallen muss. Geprueft wird auf ``page_id``, weil
    darauf auch die eigentliche Suche indiziert -- was die Suche braucht,
    muss die Probe auch liefern koennen.
    """
    return (
        db.execute(
            select(Word.page_id).where(Word.page_id.isnot(None)).limit(1)
        ).first()
        is not None
    )


def seiten_mit_woertern(db: Session, schluessel: list[str]) -> list[int]:
    """Seiten, auf denen **alle** Schluessel als ganzes Wort vorkommen.

    Jeder Schluessel ist eine Index-Abfrage; das UND entsteht ueber
    ``INTERSECT``, damit SQLite die kleinere Treffermenge zuerst nimmt und
    den Rest per Index prueft.
    """
    if not schluessel:
        return []

    gemein: set[int] | None = None
    for schluesselwort in schluessel:
        gefunden = _seiten_fuer(db, schluesselwort)
        gemein = gefunden if gemein is None else (gemein & gefunden)
        if not gemein:
            return []

    return sorted(gemein)


def _seiten_fuer(db: Session, schluesselwort: str) -> set[int]:
    """Seiten mit diesem einen Schluessel, ohne Duplette, ohne Seitenlose-Boxen."""
    return {
        row[0]
        for row in db.execute(
            select(Word.page_id).where(
                Word.normalized == schluesselwort, Word.page_id.isnot(None)
            )
        )
    }


def seiten_per_ilike(db: Session, begriff: str) -> list[int]:
    """Rueckfallebene: bisheriges Verhalten, Teilstring in ``ocr_results``.

    Die Trefferfindung laeuft wie zuvor ueber ``DocumentPage.ocr_text`` und
    ``OCRResult.text`` -- die Quelle, die der Viewer auch anzeigt. Ganze
    Woerter findet dieser Weg nicht, sondern jeden Teilstring; das ist
    absichtlich unveraendert, solange der Index nicht zur Verfuegung steht.
    """
    muster = f"%{begriff.strip()}%"
    ocr_treffer = (
        select(OCRResult.id)
        .where(
            OCRResult.document_page_id == DocumentPage.id,
            OCRResult.text.ilike(muster),
        )
        .exists()
    )
    return [
        row[0]
        for row in db.execute(
            select(DocumentPage.id).where(
                DocumentPage.ocr_text.ilike(muster) | ocr_treffer
            )
        )
    ]


def suche(db: Session, begriff: str) -> SuchTreffer:
    """Seiten mit Treffer fuer ``begriff``, samt Angabe des beschrittenen Wegs.

    Liefert ``quelle='leer'`` fuer einen Suchbegriff, aus dem kein
    Vergleichsschluessel gewinnbar ist -- nie eine Ausnahme fuer etwas, das
    der Benutzer harmlos eintippen kann.
    """
    schluessel = schluessel_aus(begriff)
    if not schluessel:
        return SuchTreffer([], QUELLE_LEER, [])

    if hat_worttabelle(db):
        getrennt = set(seiten_mit_woertern(db, schluessel))
        # Verbundene Form als Zusatzalternative: 'CLUB·DRESDEN' steht im Text
        # als ein Token und waere von der reinen UND-Suche uebersehen worden.
        zusammen: set[int] = set()
        for verbunden in verbundener_schluessel(schluessel):
            zusammen |= _seiten_fuer(db, verbunden)
        return SuchTreffer(sorted(getrennt | zusammen), QUELLE_INDEX, schluessel)

    return SuchTreffer(seiten_per_ilike(db, begriff), QUELLE_ILIKE, schluessel)


__all__ = [
    "QUELLE_ILIKE",
    "QUELLE_INDEX",
    "QUELLE_LEER",
    "SuchTreffer",
    "hat_worttabelle",
    "schluessel_aus",
    "seiten_mit_woertern",
    "seiten_per_ilike",
    "suche",
    "verbundener_schluessel",
]
