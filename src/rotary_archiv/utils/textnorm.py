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

__all__ = ["normalize_word", "split_words"]

_WS = re.compile(r"\s+")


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
