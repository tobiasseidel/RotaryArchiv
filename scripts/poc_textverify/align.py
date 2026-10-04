"""Wortbasiertes Alignment zwischen Boxtext und Tesseract-Lesung (Phase 2).

``textalign.agreement()`` misst "enthalten in" -- symmetrisch und damit
bewusst nachsichtig gegen unvollaendige Referenzen. Fuer die **Fehler-
erkennung** ist das der falsche Blickpunkt: Fehlt im LLM-Text ein Wort,
das auf der Seite steht, steckt die Referenz (Tesseract) vollstaendig im
Kandidaten, und ``agreement()`` liefert 1,0. Genau dieser Fall soll aber
als Auslassung auffallen.

Deshalb hier ein echtes Alignment auf **Wortebene** mit Status je Token:

======  =========================================================
match   beide Seiten lesen dasselbe Wort
mismatch   beide haben ein Wort, die Zeichen weichen ab
missing    Tesseract liest es, das LLM nicht -> Auslassung des LLM
extra      das LLM behauptet es, Tesseract liest es nicht -> Erfindung
======  =========================================================

Reihenfolge der Seiten: ``a`` ist immer Tesseract, ``b`` immer der
LLM-Boxtext. Dadurch heisst ``missing`` genau "im LLM fehlend" und
``extra`` genau "vom LLM zugegeben" -- die Lesart, die wir brauchen.

Ein Problem der Scans: Ueberschriften sind gesperrt gesetzt (``R O T A R
Y``). Tesseract erkennt das als Einzelbuchstaben, das LLM liefert oft ein
Wort. :func:`tokenize` fasst Lauflen-Runs von drei Einzelzeichen wieder
zusammen, damit beide Lesarten dieselben Tokens ergeben.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from difflib import SequenceMatcher

from scripts.poc_textverify.textalign import unify_typography

# Statuswerte
MATCH = "match"
MISMATCH = "mismatch"
MISSING = "missing"
EXTRA = "extra"

# Ab wieviel aufeinanderfolgenden Einzelzeichen ein Lauflen-Run ein
# einziges Token ist. 3 ist die Untergrenze, weil "Nr" oder "z B" keine
# Sperrung sind, "R O T A R Y" aber sehr wohl.
MIN_SPACED_RUN = 3

# Woerter werden an **jedem** nicht-wortbildenden Zeichen getrennt, nicht nur
# am Leerraum. Grund: die Wortgrenzen der beiden Lesarten stimmen nicht
# ueberein. Das LLM liefert eine Ueberschrift als
# ``SEKRETARIAT:WAISENHAUSSTR.20``, Tesseract als ``SEKRETARIAT:
# WAISENHAUSSTR. 20`` -- mit reiner Leerraumtrennung entsteht auf der einen
# Seite ein Einzeltoken und auf der anderen vier, und das Alignment meldet
# dann einen Wanderteff von drei Fehlern, obwohl beide Lesarten identisch
# sind. Dasselbe gilt fuer ``wochen-bericht`` gegen ``wochen- bericht``.
#
# Gemessen (427 Kalibrierfaelle): Rauschquantil p75 der Diskrepanz faellt von
# 0,355 auf 0,115, der Anteil abweichender Token von 18,9 % auf 12,8 %,
# die Trennschaerfe (AUC) steigt von 0,653 auf 0,712.
_SPLIT_PUNCT = re.compile(r"[^\w]+", re.UNICODE)

# ``join_words()`` hat die Zeilenumbrueche der Tesseract-Lesung verworfen:
# aus ``Golfspielan-\\nlage`` wurde ``Golfspielan- lage``. Ein Bindestrich mit
# darauffolgendem Kleinbuchstaben ist in diesem Stadium fast immer ein
# Zeilenenden-Bindestrich, kein echtes Kompositum-Trennzeichen.
_LINE_HYPHEN = re.compile(r"-(?:[ \t]+)(?=[a-zäöüß])")

# Ausgabe pro Box begrenzen, sonst wird words.json unlesbar.
MAX_ERROR_TOKENS = 40


def _join_spaced(keys: list[str]) -> list[str]:
    """Fuehrt Lauflen-Runs (``R O T A R Y``) zu einem Token zusammen."""
    out: list[str] = []
    i = 0
    while i < len(keys):
        if len(keys[i]) != 1:
            # Kein Einzelzeichen -> kein Run, sofort weiter. Ohne diesen
            # Zweig bliebe ``i`` stehen und die Schleife lief nie zu Ende.
            out.append(keys[i])
            i += 1
            continue
        j = i
        while j < len(keys) and len(keys[j]) == 1:
            j += 1
        if j - i >= MIN_SPACED_RUN:
            out.append("".join(keys[i:j]))
        else:
            out.extend(keys[i:j])
        i = j
    return out


def tokenize(text: str, *, restore_hyphens: bool = False) -> list[str]:
    """Zerlegt Text in die Tokens, auf denen das Alignment arbeitet.

    Gleiche Normalisierung wie
    :func:`scripts.poc_textverify.textalign.normalize` (Markdown-Praefixe,
    Typografie, Zeilenenden-Bindestrich), nur dass der Leerraum **als
    Wortgrenze erhalten** bleibt statt entfernt zu werden. Wortgrenzen sind
    hier aber nicht nur Leerraum, sondern jedes Zeichen, das kein Buchstabe
    oder Ziffer ist -- siehe :data:`_SPLIT_PUNCT`.

    Args:
        text: Rohtext einer der beiden Seiten.
        restore_hyphens: Nur für die Tesseract-Seite. Stellt das Zeilenende-
            Bindestrich wieder her, das ``join_words()`` zu einem
            Leerraum-Zeichen gemacht hat (``Golfspielan- lage`` war
            ``Golfspielan-\\nlage``). Auf dem LLM-Text darf das nicht
            passieren: dort ist ein Bindestrich vor Kleinbuchstaben ein
            echtes Trennzeichen.

    Returns:
        Liste der Vergleichstoken, klein geschrieben.
    """
    if not text:
        return []
    s = text.replace("\r\n", "\n").replace("\r", "\n")

    if restore_hyphens:
        s = _LINE_HYPHEN.sub("-\n", s)

    lines = []
    for line in s.split("\n"):
        stripped = line.lstrip()
        while stripped.startswith("#"):
            stripped = stripped[1:]
        lines.append(stripped)
    s = "\n".join(lines)

    s = unify_typography(s)
    s = s.replace("-\n", "")

    keys = [
        k.lower() for k in _SPLIT_PUNCT.split(s) if k and any(ch.isalnum() for ch in k)
    ]
    return _join_spaced(keys)


@dataclass(frozen=True)
class AlignedToken:
    """Ein Alignment-Feld: die Tokens beider Seiten und ihr Status.

    Attributes:
        status: ``match``/``mismatch``/``missing``/``extra``.
        tess: Token der Tesseract-Seite, ``None`` wenn keines.
        llm: Token der LLM-Seite, ``None`` wenn keines.
        sim: Zeichenaehnlichkeit bei ``mismatch``, sonst 0.0.
    """

    status: str
    tess: str | None = None
    llm: str | None = None
    sim: float = 0.0

    @property
    def score(self) -> float:
        """Beitrag zur Gesamtähnlichkeit: 1.0, Zeichenähnlichkeit oder 0.0."""
        if self.status == MATCH:
            return 1.0
        if self.status == MISMATCH:
            return self.sim
        return 0.0


@dataclass(frozen=True)
class Alignment:
    """Ergebnis des Wortalignments zweier Texte.

    Attributes:
        tokens: Alignmentfelder in Leserichtung.
        similarity: ``sum(score) / n_units``, ``None`` wenn beide Seiten leer.
    """

    tokens: tuple[AlignedToken, ...]
    similarity: float | None

    @property
    def n_units(self) -> int:
        return len(self.tokens)

    @property
    def counts(self) -> dict[str, int]:
        """Anzahl je Status; alle vier Schluessel sind immer enthalten."""
        out = {MATCH: 0, MISMATCH: 0, MISSING: 0, EXTRA: 0}
        for t in self.tokens:
            out[t.status] += 1
        return out

    @property
    def n_errors(self) -> int:
        """Anzahl Felder, die nicht ``match`` sind."""
        return self.n_units - self.counts[MATCH]

    @property
    def error_rate(self) -> float | None:
        """Anteil Felder ohne Treffer, ``None`` wenn keine Felder."""
        if not self.n_units:
            return None
        return self.n_errors / self.n_units

    def errors(self, limit: int = MAX_ERROR_TOKENS) -> list[dict]:
        """Nicht-treffer-Felder als serialisierbare Liste."""
        out = []
        for t in self.tokens:
            if t.status == MATCH:
                continue
            out.append(
                {
                    "status": t.status,
                    "tess": t.tess,
                    "llm": t.llm,
                    "sim": round(t.sim, 3),
                }
            )
            if len(out) >= limit:
                break
        return out


def _char_sim(a: str, b: str) -> float:
    return SequenceMatcher(None, a, b, autojunk=False).ratio()


def align(llm_text: str, tess_text: str) -> Alignment:
    """Aligned den LLM-Boxtext gegen die Tesseract-Lesung desselben Ausschnitts.

    Args:
        llm_text: Zu pruefender Boxtext (Kandidat).
        tess_text: Tesseract-Lesung der BBox (unabhaengige Messung, ``a``).

    Returns:
        Siehe :func:`align_tokens`.
    """
    return align_tokens(
        a=tokenize(tess_text, restore_hyphens=True), b=tokenize(llm_text)
    )


def align_tokens(*, a: list[str], b: list[str]) -> Alignment:
    """Aligned zwei bereits zerlegte Tokenlisten.

    Reine Rechenroutine, damit zwei Aufrufer mit derselben Semantik arbeiten:
    ``a`` ist immer die Referenz (unabhaengige Messung), ``b`` der zu
    pruefende Kandidat.

    Args:
        a: Token der Referenzseite.
        b: Token des Kandidaten.

    Returns:
        :class:`Alignment`. ``similarity`` ist ``None``, wenn beide Seiten
        leer sind -- dann gibt es schlicht nichts zu pruefen. Liegt nur eine
        Seite vor, ist sie gegen eine leere Gegenseite bewertet, also 0.0.
    """
    if not a and not b:
        return Alignment(tokens=(), similarity=None)

    tokens: list[AlignedToken] = []
    matcher = SequenceMatcher(None, a, b, autojunk=False)
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            for k in range(i2 - i1):
                tokens.append(AlignedToken(MATCH, a[i1 + k], b[j1 + k], 1.0))
        elif tag == "replace":
            # Feldweise paarweise bewerten; laengere Seite liefert die
            # ueberzaehligen Tokens, die als missing/extra uebrig bleiben.
            n = max(i2 - i1, j2 - j1)
            for k in range(n):
                ta = a[i1 + k] if i1 + k < i2 else None
                tb = b[j1 + k] if j1 + k < j2 else None
                if ta is None:
                    tokens.append(AlignedToken(EXTRA, None, tb, 0.0))
                elif tb is None:
                    tokens.append(AlignedToken(MISSING, ta, None, 0.0))
                else:
                    tokens.append(AlignedToken(MISMATCH, ta, tb, _char_sim(ta, tb)))
        elif tag == "delete":
            for k in range(i2 - i1):
                tokens.append(AlignedToken(MISSING, a[i1 + k], None, 0.0))
        else:  # insert
            for k in range(j2 - j1):
                tokens.append(AlignedToken(EXTRA, None, b[j1 + k], 0.0))

    total = sum(t.score for t in tokens)
    return Alignment(tokens=tuple(tokens), similarity=total / len(tokens))
