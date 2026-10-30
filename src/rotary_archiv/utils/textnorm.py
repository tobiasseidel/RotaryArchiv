"""Wortzerlegung und Vergleichsschluessel.

Aus dem PoC ``scripts/poc_textverify/clean_text.py`` uebernommen, weil zwei
Stellen jetzt denselben Schluessel benoetigen: der PoC-Auswerteweg, der den
LLM-Boxtext Wort fuer Wort auf die Tesseract-Wortboxen legt, und die
Wort-Tabelle ``words``, die die Boxen durchsuchbar macht. Nur wenn beide
dieselbe Normalisierung benutzen, ist ein Suchtreffer deckungsgleich mit dem,
was der Prueflauf als "gleich" bewertet.

Kernregel: **nur Buchstaben und Ziffern, klein.** ``CLUB·DRESDEN``,
``CLUB-DRESDEN`` und ``club dresden`` ergeben denselben Schluessel -- genau das
ist der Unterschied, den das Alignment zwischen LLM und Tesseract aufloesen
soll, ohne dass Satzzeichen stoeren.
"""

import re

__all__ = ["normalize_word", "split_tokens", "split_tokens_mit_pos", "split_words"]

_WS = re.compile(r"\s+")

# Alles ausser Buchstaben und Ziffern ist Wortgrenze -- so zerlegt auch Google.
# Der Unterstrich zaehlt als Grenze, nicht als Wortteil: er kommt im Bestand
# praktisch nicht vor, und als Grenze faellt er unter dieselbe Regel wie alles
# andere.
_GOOGLE = re.compile(r"[^\W_]+")


def normalize_word(text: str | None) -> str:
    """Vergleichsschluessel eines Wortes: nur Buchstaben und Ziffern, klein.

    ``CLUB·DRESDEN``, ``CLUB-DRESDEN`` und ``club dresden`` ergeben denselben
    Schluessel -- genau das ist der Unterschied, den das Alignment zwischen
    LLM und Tesseract aufloesen soll, ohne dass Satzzeichen stoeren.

    Ein leerer Rueckgabewert bedeutet: im Wort stand nichts Vergleichbares
    (nur Satzzeichen, nur Leerzeichen). Solche Tokens landen **nicht** in der
    Tabelle ``words`` -- 7,6 % der Tokens sind so, und ein leerer Schluessel
    waere kein Suchwert.
    """
    return "".join(ch.lower() for ch in (text or "") if ch.isalnum())


def split_words(text: str | None) -> list[str]:
    """Lerntext in Woerter zerlegt -- Rohtext bleibt, nur getrennt.

    Zeilenumbrueche sind Wortgrenzen, und fuehrende ``#`` der Markdown-
    Ueberschrift werden abgezogen: die stehen im Scan nirgends und wuerden
    als eigenes Wort eine Box wegfangen.

    Die Reihenfolge bleibt erhalten -- sie ist die ``ord``-Spalte der
    Wort-Tabelle und damit die Lesereihenfolge innerhalb einer Box.

    **Nur fuer das Alignment mit Tesseract-Boxen.** ``CLUB·DRESDEN`` bleibt
    hier ein Token, weil Tesseract daraus **eine** Wortbox macht -- wer es
    in ``club`` und ``dresden`` zerlegt, steht mit zwei Schluesseln gegen
    eine Box und erhaelt statt ``equal`` ein ``replace``. Fuer die Suche
    gilt das Gegenteil, deshalb ``split_tokens``.
    """
    if not text:
        return []
    words: list[str] = []
    for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        line = line.lstrip()
        while line.startswith("#"):
            line = line[1:]
        words.extend(w for w in _WS.split(line.strip()) if w)
    return words


def split_tokens(text: str | None) -> list[str]:
    """Lerntext in Such-Token zerlegt -- Rohtext bleibt, nur getrennt.

    Jedes Nicht-Buchstaben-Nicht-Ziffer-Zeichen ist eine Wortgrenze, so wie
    Google zerlegt: ``CLUB·DRESDEN``, ``CLUB-DRESDEN`` und ``CLUB, DRESDEN``
    ergeben alle ``["CLUB", "DRESDEN"]``. Das ist der Unterschied zu
    ``split_words``, das ``CLUB·DRESDEN`` als ein Wort stehen laesst.

    Fuer die Suche ist das die ehrlichere Zerlegung: im Scan steht der
    Clubname haeufig mit einem Trennzeichen, und ``club`` wie ``dresden``
    sind dort tatsaechlich zwei Woerter. Eine Suche, die das als eins
    behandelt, braucht eine Sonderregel, um die Stelle trotzdem zu
    finden -- genau die ``verbundener_schluessel``-Regel, die hiermit
    ueberfluessig wird.

    Die Reihenfolge bleibt erhalten, und jedes Token ist bereits ein
    Vergleichsschluessel-Kandidat -- ``normalize_word`` zieht dann nur noch
    klein und entfernt, was uebrig ist.
    """
    return _GOOGLE.findall(text or "")


def split_tokens_mit_pos(text: str | None) -> list[tuple[int, str]]:
    """Wie ``split_tokens``, aber mit der Startposition im Rohtext.

    Die Trefferfindung braucht die Position, um den Ausschnitt an die
    Fundstelle zu legen statt an den Textanfang -- und sie braucht
    **dieselbe** Zerlegung wie der Backfill, sonst waehlt die Suche eine
    Seite aus, deren Treffer die Markierung dann nicht findet.
    """
    return [(m.start(), m.group()) for m in _GOOGLE.finditer(text or "")]
