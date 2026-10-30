"""Volltextsuche ueber die Worttabelle -- mit Rueckfallebene auf ilike.

Die Suchsyntax entspricht Google:

* ``club dresden`` -- **UND**: beide Woerter muessen auf der Seite
  vorkommen, aber nicht nebeneinander und nicht in derselben Box.
* ``"club dresden"`` -- **Wortgruppe**: die Woerter muessen benachbart
  stehen. Welches Trennzeichen der Text benutzt (Leerzeichen, ``·``,
  ``-``, ``.``), ist ohne Belang -- entscheidend ist, dass auf der
  Zerlegsebene kein anderes Wort dazwischensteht.
* ``club ODER dresden`` bzw. ``club | dresden`` -- **ODER**: eine der
  Alternativen muss zutreffen. ``ODER`` wird wie ``OR`` bei Google nur
  gross geschrieben erkannt, damit ein vorkommendes „oder" im Text nicht
  versehentlich zum Operator wird.

Auch die Wortzerlegung folgt Google: alles ausser Buchstaben und Ziffern
ist Wortgrenze (``textnorm.split_tokens``). ``ROTARY CLUB·DRESDEN`` ist
daraus ``rotary``, ``club``, ``dresden`` -- drei Woerter. Damit ist die
fruehere Sonderregel ``verbundener_schluessel`` ueberfluessig geworden:
die UND-Suche findet die Ueberschrift von selbst, und die Wortgruppe
``"club dresden"`` findet sie ueber die Nachbarschaft.

Zwei Faelle muessen unterscheidbar bleiben:

* **Worttabelle gefuellt** -- Index-Abfrage, ganze Woerter.
* **Worttabelle leer oder noch nicht aufgebaut** -- auf einer frischen
  Instanz waere ``words`` schlicht leer. Dann faellt die Suche auf das
  bisherige ``ilike`` zurueck, statt trefferlos zu sein. Die Operator-
  Syntax kann dieser Weg nicht abbilden; er sucht den ganzen Anfragetext
  als Teilstring.

Welcher Weg beschritten wurde, wird zurueckgegeben und nicht verschwiegen.
Die beiden Wege durchsuchen verschiedene Quellen (`bboxes.text` gegen
`ocr_results.text`), und eine Trefferliste, deren Herkunft niemand kennt,
laesst sich nicht beurteilen.
"""

import re
from typing import NamedTuple

from sqlalchemy import and_, select
from sqlalchemy.orm import Session, aliased

from src.rotary_archiv.core.models import DocumentPage, OCRResult, Word
from src.rotary_archiv.utils.textnorm import (
    normalize_word,
    split_tokens,
    split_tokens_mit_pos,
)

QUELLE_INDEX = "index"
QUELLE_ILIKE = "ilike"
QUELLE_LEER = "leer"

MODUS_WORT = "wort"
MODUS_GRUPPE = "gruppe"
MODUS_UND = "und"
MODUS_ODER = "oder"

_KLAMMER = re.compile(r'"([^"]*)"')
# `ODER` nur gross -- wie `OR` bei Google. Ein Kleinschriebenes ist ein Wort.
_ODER = re.compile(r"\s*(?:\||\bODER\b)\s*")


class Klausel(NamedTuple):
    """Eine Bedingung: ein Wort oder eine Wortgruppe aus Anfuehrungszeichen."""

    woerter: tuple[str, ...]  # normalisierte Schluessel, in Reihenfolge
    gruppe: bool  # True: muessen benachbart stehen


class Anfrage(NamedTuple):
    """Zerlegte Suchanfrage samt Angaben fuer die Anzeige."""

    alternativen: tuple[tuple[Klausel, ...], ...]  # ODER-verknuepft
    schluessel: list[str]  # alle Schluessel, ohne Verdopplung
    modus: str  # wort | gruppe | und | oder
    roh: str  # Text ohne Anfuehrungszeichen, fuer die Rueckfallebene


class SuchTreffer(NamedTuple):
    """Ergebnis einer Suche: wo gefunden, und wie."""

    page_ids: list[int]
    quelle: str
    schluessel: list[str]
    modus: str


def schluessel_aus(begriff: str) -> list[str]:
    """Text in normalisierte Vergleichsschluessel zerlegen.

    ``"Club Dresden"`` -> ``["club", "dresden"]``; ``"CLUB·DRESDEN"`` ->
    ``["club", "dresden"]``, weil das Mittelpunkt eine Wortgrenze ist.
    Wird kein Schluessel uebrig (z.B. nur Satzzeichen), ist die Liste leer
    -- eine Suche danach wuerde jeden Text treffen, deshalb ist sie hier
    statt beim Aufrufer verboten.
    """
    return [key for key in (normalize_word(w) for w in split_tokens(begriff)) if key]


def anfrage_aus(begriff: str) -> Anfrage | None:
    """Suchanfrage in Klauseln zerlegen; ``None``, wenn nichts uebrig bleibt.

    Zerlegt wird in genau dieser Reihenfolge: **erst** die Anfuehrungszeichen,
    **dann** ``ODER``/``|`` im Rest. Das ist keine Feinheit, sondern die
    Regel, die Google auch hat: was in Anfuehrungszeichen steht, ist eine
    Wortgruppe und kein Operator -- ``"club ODER dresden"`` ist eine Gruppe
    aus drei Woertern, ``club ODER dresden`` eine Verknuepfung zweier
    Alternativen. Wer zuerst auf ODER splittet, zerlegt die Gruppe mit.
    """
    roh = (begriff or "").strip()
    if not roh:
        return None

    segmente = _segmente_aus(roh)

    # ODER-Split nur in den Rohtext-Segmenten; Gruppen bleiben unberuehrt.
    alternativen: list[tuple[Klausel, ...]] = []
    aktuell: list[Klausel] = []
    for ist_gruppe, text in segmente:
        if ist_gruppe:
            gruppe = tuple(schluessel_aus(text))
            if gruppe:
                aktuell.append(Klausel(gruppe, True))
            continue
        for i, teil in enumerate(_ODER.split(text)):
            if i > 0:
                # ODER-Grenze: die bisher gesammelte Alternative ist vollstaendig.
                # Eine leere Seite (z.B. "club ODER") wird verworfen -- eine
                # leere Alternative macht die Verknuepfung bedeutungslos.
                if aktuell:
                    alternativen.append(tuple(aktuell))
                aktuell = []
            aktuell.extend(_woerter_klauseln(teil))
    if aktuell:
        alternativen.append(tuple(aktuell))

    if not alternativen:
        return None

    schluessel: list[str] = []
    for alternative in alternativen:
        for klausel in alternative:
            for wort in klausel.woerter:
                if wort not in schluessel:
                    schluessel.append(wort)
    if not schluessel:
        return None

    if len(alternativen) > 1:
        modus = MODUS_ODER
    elif any(k.gruppe for k in alternativen[0]):
        modus = MODUS_GRUPPE
    elif len(alternativen[0]) > 1:
        modus = MODUS_UND
    else:
        modus = MODUS_WORT

    # `roh` ohne die Anfuehrungszeichen: die Rueckfallebene sucht den Text als
    # Teilstring, und mit Anfuehrungszeichen waere das ein Muster, das im
    # OCR-Text so nie vorkommt.
    return Anfrage(
        tuple(alternativen), schluessel, modus, " ".join(t for _, t in segmente)
    )


def _segmente_aus(roh: str) -> list[tuple[bool, str]]:
    """Text in Segmente zerlegen: ``(True, Gruppentext)`` oder ``(False, Rohtext)``.

    Anfuehrungszeichen selbst werden nicht mitgeliefert -- sie kennzeichnen
    nur die Grenze. Ein unpaariges Anfuehrungszeichen schadet nicht: der Rest
    gilt als Rohtext.
    """
    segmente: list[tuple[bool, str]] = []
    rest = roh
    while True:
        m = _KLAMMER.search(rest)
        if not m:
            if rest:
                segmente.append((False, rest))
            break
        if m.start() > 0:
            segmente.append((False, rest[: m.start()]))
        segmente.append((True, m.group(1)))
        rest = rest[m.end() :]
    return segmente


def _woerter_klauseln(text: str) -> list[Klausel]:
    """Einzelne Woerter als je eigene UND-Klausel -- wie bei Google."""
    return [Klausel((key,), False) for key in schluessel_aus(text)]


def treffer_pos(flat: str, klausel: Klausel) -> int | None:
    """Position des Treffers einer Klausel im geglaetteten Text, sonst None.

    Die Zerlegung ist dieselbe wie im Backfill (``split_tokens``), nur mit
    Position, weil der Ausschnitt im Originaltext sitzen muss. Ohne diese
    Gleichheit waehlt die Suche eine Seite aus, deren Box die Trefferfindung
    dann nicht findet -- Seite in der Liste, aber keine markierte Stelle.

    Fuer eine **Gruppe** muessen die Woerter benachbart sein, Reihenfolge
    included. Fuer ein **Einzelwort** muss der Schluessel als eigenes Wort
    vorkommen; ``klee`` trifft ``Kleemann`` nicht, obwohl es dort
    als Teilstring steht, weil die Worttabelle ``Kleemann`` als eigenes
    Wort speichert.
    """
    if not flat or not klausel.woerter:
        return None

    # Normalisieren, weil `split_tokens_mit_pos` den Rohtext liefert:
    # „Klee" gegen „klee" zu vergleichen, fand auf der echten Datenkopie
    # nichts -- die Seite stand in der Liste, aber keine Box war markiert.
    token: list[tuple[int, str]] = []
    for pos, rohwort in split_tokens_mit_pos(flat):
        schluessel = normalize_word(rohwort)
        if schluessel:
            token.append((pos, schluessel))

    laenge = len(klausel.woerter)
    for i in range(len(token) - laenge + 1):
        if [key for _, key in token[i : i + laenge]] == list(klausel.woerter):
            return token[i][0]
    return None


def treffer_in_kasten(flat: str, anfrage: Anfrage) -> int | None:
    """Position des ersten Treffers einer **ganzen** Anfrage in einer Box.

    Eine Box ist dann markierbar, wenn sie eine der ODER-Alternativen
    vollstaendig traegt. Reicht das nicht -- etwa weil die Woerter auf
    verschiedenen Boxen verteilt stehen --, wird diese Box nicht markiert.
    Das ist kein Fehler, sondern die Auszeichnung: dort steht die Gruppe
    nicht an einer Stelle, auf die man zeigen koennte.
    """
    if not flat:
        return None
    beste: int | None = None
    for alternative in anfrage.alternativen:
        positionen: list[int] = []
        for klausel in alternative:
            pos = treffer_pos(flat, klausel)
            if pos is None:
                break
            positionen.append(pos)
        else:
            if positionen:
                kandidat = min(positionen)
                if beste is None or kandidat < beste:
                    beste = kandidat
    return beste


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
    den Rest per Index prueft. Die Woerter muessen nicht benachbart und
    nicht in derselben Box stehen -- das waere die Wortgruppe.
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


def seiten_mit_gruppe(db: Session, woerter: list[str]) -> list[int]:
    """Seiten, auf denen die Woerter als **Wortgruppe** benachbart stehen.

    Benachbart heisst: aufsteigende ``ord``-Werte in **derselben** Box.
    Das traegt die Zerlegung selbst -- ``CLUB·DRESDEN`` liegt als ``club``
    mit ``ord=n`` und ``dresden`` mit ``ord=n+1`` vor, und ein dazwischen-
    stehendes Wort wuerde den Abstand auf 2 erhoehen.

    Fuer eine zweigliedrige Gruppe ist das eine Verknuepfung, fuer laengere
    eine Kette; ``INTERSECT`` mit einem ``page_id``-Index traegt die Frage
    auch bei einer groesseren Treffermenge.
    """
    if not woerter:
        return []

    erste = aliased(Word)
    stmt = select(erste.page_id).where(
        erste.normalized == woerter[0], erste.page_id.isnot(None)
    )
    for versatz, wort in enumerate(woerter[1:], start=1):
        naechste = aliased(Word)
        stmt = stmt.join(
            naechste,
            and_(
                naechste.bbox_id == erste.bbox_id, naechste.ord == erste.ord + versatz
            ),
        ).where(naechste.normalized == wort)

    return sorted({row[0] for row in db.execute(stmt)})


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


def _seiten_fuer_alternative(db: Session, alternative: tuple[Klausel, ...]) -> set[int]:
    """Seiten, auf denen **alle** Klauseln einer Alternative zutreffen."""
    gemein: set[int] | None = None
    for klausel in alternative:
        gefunden = (
            set(seiten_mit_gruppe(db, list(klausel.woerter)))
            if klausel.gruppe
            else _seiten_fuer(db, klausel.woerter[0])
        )
        gemein = gefunden if gemein is None else (gemein & gefunden)
        if not gemein:
            return set()
    return gemein


def suche(db: Session, begriff: str) -> SuchTreffer:
    """Seiten mit Treffer fuer ``begriff``, samt Angabe des beschrittenen Wegs.

    Liefert ``quelle='leer'`` fuer einen Suchbegriff, aus dem kein
    Vergleichsschluessel gewinnbar ist -- nie eine Ausnahme fuer etwas, das
    der Benutzer harmlos eintippen kann.
    """
    anfrage = anfrage_aus(begriff)
    if not anfrage:
        return SuchTreffer([], QUELLE_LEER, [], MODUS_WORT)

    if not hat_worttabelle(db):
        return SuchTreffer(
            seiten_per_ilike(db, anfrage.roh),
            QUELLE_ILIKE,
            anfrage.schluessel,
            anfrage.modus,
        )

    seiten: set[int] = set()
    for alternative in anfrage.alternativen:
        seiten |= _seiten_fuer_alternative(db, alternative)

    return SuchTreffer(sorted(seiten), QUELLE_INDEX, anfrage.schluessel, anfrage.modus)


__all__ = [
    "MODUS_GRUPPE",
    "MODUS_ODER",
    "MODUS_UND",
    "MODUS_WORT",
    "QUELLE_ILIKE",
    "QUELLE_INDEX",
    "QUELLE_LEER",
    "Anfrage",
    "Klausel",
    "SuchTreffer",
    "anfrage_aus",
    "hat_worttabelle",
    "schluessel_aus",
    "seiten_mit_gruppe",
    "seiten_mit_woertern",
    "seiten_per_ilike",
    "suche",
    "treffer_in_kasten",
    "treffer_pos",
]
