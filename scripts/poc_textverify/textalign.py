"""Textnormalisierung und Aehnlichkeitsmessung fuer den PoC.

Zentrale Stelle fuer die Fragen:
- Wie vergleichen wir Boxtext mit Referenztext?
- Wie behandeln wir Zeilenenden-Bindestriche, Markdown-Artefakte,
  Laufweite-Buchstaben (\"S a l z b u r g\")?

Ersetzt mittelfristig die zeichenweise Positionsvergleichung in
src/rotary_archiv/ocr/bbox_ocr.py:compare_ocr_results().
"""

from __future__ import annotations

from difflib import SequenceMatcher

# LLM-Platzhalter, die gar kein Text sind
PLACEHOLDER_TOKENS = frozenset(
    {"image", "image_caption", "figure", "table", "chart", "photo", "logo"}
)


def normalize(text: str) -> str:
    """Normalisiert Text fuer den Vergleich.

    Reihenfolge ist wichtig:

    1. Zeilenumbrueche vereinheitlichen.
    2. Markdown-Heading-Praefixe (``#``) entfernen -- das LLM liefert
       Ueberschriften so, die PDF-Referenz nicht.
    3. Typografie vereinheitlichen (Schweife-Striche, Zitate, mittlere
       Punkte) -- **vor** der Zeilenenden-Behandlung, damit ein ``–`` am
       Zeilenende wie ein Bindestrich behandelt wird.
    4. Bindestrich am Zeilenende aufloesen (``"Salz-\\nburg"`` -> ``"Salzburg"``).
    5. Allen Leerraum entfernen. Das loest zugleich Laufweite auf
       (``"S a l z b u r g"`` -> ``"Salzburg"``), weil die Rohfassung nur
       Leerzeichen als Sperrung benutzt.
    6. Klein schreiben.

    Warum Kleinbuchstaben: Schriften in Versalien werden vom PDF-Textlayer
    teils als ``Friedrich Salzburg``, teils in der tatsaechlichen
    Gross-/Kleinschreibung geliefert, waehrend die Erkennung ``FRIEDRICH
    SALZBURG`` liefert. Schreibweise ist in diesem PoC kein Erkennungsfehler,
    darum wird sie nicht bewertet.

    Args:
        text: Beliebiger Rohtext, auch ``None``/leer.

    Returns:
        Normalisierter String, nie ``None``.
    """
    if not text:
        return ""
    s = text.replace("\r\n", "\n").replace("\r", "\n")

    # "# Heading" / "## Heading" des LLM -> Text behalten, Praefix weg
    lines = []
    for line in s.split("\n"):
        stripped = line.lstrip()
        while stripped.startswith("#"):
            stripped = stripped[1:]
        lines.append(stripped)
    s = "\n".join(lines)

    s = unify_typography(s)
    # Bindestrich am Zeilenende: Wort wird zusammengefuehrt
    s = s.replace("-\n", "")
    # Leerraum weg (fuegt Sperrung und Zeilenumbrueche zusammen)
    s = "".join(s.split())
    return s.lower()


# Alle Striche, die in deutschen Texten als Bindestrich, Gedankenstrich oder
# Trennstrich auftauchen -> einheitlich "-"
_DASHES = "‐‑‒–—―−⁃"
# Zitatzeichen inklusive deutscher Anfuehrungszeichen und Guillemets
# -> vollstaendig entfernen: ob die Schreibweise "…" oder „…" benutzt wird,
# ist kein Erkennungsfehler
_QUOTES = "„“”‚‘’«»‹›\"'"
# Dekorative Trennzeichen zwischen Woertern (Titelzieren) -> entfernen
_DECOR = "·•∙⋅◦⁌‣※"

_TYPOTRANS = str.maketrans(dict.fromkeys(_DASHES, "-")) | str.maketrans(
    dict.fromkeys(_QUOTES + _DECOR)
)


def unify_typography(s: str) -> str:
    """Fuehrt Striche zusammen und entfernt Zitat-/Schmuckzeichen.

    Oeffentlich, weil ``align.tokenize()`` dieselbe Behandlung braucht,
    aber die Wortgrenzen stehen lassen muss. Die Rohformen der Striche und
    Anfuehrungszeichen stehen bewusst im Quelltext -- genau diese Zeichen
    normalisiert die Funktion.
    """
    return s.translate(_TYPOTRANS)


def normalize_spaced(text: str) -> str:
    """Alias fuer :func:`normalize`.

    Frueher noetig, weil Laufweite (``"S a l z b u r g"``) eigens
    zusammengefuehrt werden musste. Das erledigt ``normalize()`` inzwischen
    ueber das Entfernen aller Leerraumzeichen -- der Rohtext unterscheidet
    Sperrung ja nur durch Leerzeichen. Der Name bleibt, damit Aufrufer mit
    ``spaced=True`` weiterhin klar zeigen koennen, dass hier beide
    Schreibweisen (gesperrt und ungesperrt) gleich behandelt werden.
    """
    return normalize(text)


def is_placeholder(text: str) -> bool:
    """True wenn der Boxtext ein LLM-Platzhalter statt echter Inhalt ist."""
    t = (text or "").strip().lower()
    if not t:
        return True
    if t in PLACEHOLDER_TOKENS:
        return True
    return t.startswith("image") and len(t) < 30


def similarity(candidate: str, reference: str, spaced: bool = False) -> float | None:
    """Beste Aehnlichkeit von candidate an irgendeiner Stelle in reference.

    Rueckgabe 0.0..1.0, None wenn einer der Texte leer ist.

    Position wird ueber den laengsten gemeinsamen Teil als Anker bestimmt
    (m.a = Stelle im Referenztext, m.b = Stelle im Kandidaten) und nur
    ein Fenster um diesen Offset bewertet -- deutlich schneller als ein
    Vollscan bei vergleichbarem Ergebnis.
    """
    if spaced:
        candidate = normalize_spaced(candidate)
        reference = normalize_spaced(reference)
    else:
        candidate = normalize(candidate)
        reference = normalize(reference)

    if not candidate or not reference:
        return None
    if len(candidate) > len(reference):
        return 0.0

    matcher = SequenceMatcher(None, reference, candidate, autojunk=False)
    anchor = matcher.find_longest_match(0, len(reference), 0, len(candidate))
    if anchor.size == 0:
        return 0.0
    offset = anchor.a - anchor.b

    # Der Anker kann ausserhalb des zulaessigen Fensterbereichs liegen.
    # ``offset`` entsteht aus lokalen Positionen, ``room`` allein aus der
    # Gesamtlaengen-Differenz; kumulierter Drift trennt beide. Beispiel
    # Seite 20 (PoC-Lauf): offset -14, room 12 -> der alte Loop mit
    # +/-10 um den Anker pruefte gar kein Fenster und lieferte 0.0, obwohl
    # die Texte zu 99 % uebereinstimmen. Ohne Begrenzung entsteht ein
    # Fehlalarm, der nur von der Textlaenge abhaengt.
    #
    # Deshalb: Anker in den gueltigen Bereich ziehen. Das kostet nichts,
    # weil das Fenster ohnehin nur zur Positionsfindung dient -- bewertet
    # wird der Inhalt, und der stimmt auch bei um wenige Zeichen
    # verschobener Ausrichtung noch ueberein.
    lo, hi = 0, len(reference) - len(candidate)
    target = min(max(offset, lo), hi)

    best = 0.0
    for start in range(max(lo, target - 10), min(hi, target + 10) + 1):
        window = reference[start : start + len(candidate)]
        ratio = SequenceMatcher(None, window, candidate, autojunk=False).ratio()
        if ratio > best:
            best = ratio
            if best > 0.999:
                return 1.0
    return best


def classify(candidate: str, ref_sim: float | None) -> str:
    """Ordnet eine Box anhand ihrer Aehnlichkeit einer Kategorie zu.

    Reihenfolge ist bewusst so: Der Platzhalter-Test kommt **vor** der
    Referenzfrage. Ein ``image``/``image_caption``-Marker ist auch dann kein
    inhaltlicher Fehler, wenn zufaellig kein PDF-Textlayer darunter liegt --
    und wir wollen wissen, wie viele Boxen ueberhaupt kein Text sind.

    Kategorien:
      placeholder    - LLM-Platzhalter statt Text (39 von 357 Boxen)
      no_reference   - kein Referenztext vorhanden (Faksimile, Handschrift,
                       Fussnoten-Spalte ohne Textlayer)
      ok             - >= 95 %, unauffaellig
      near           - 80..95 %, geringfuegige Abweichung
      suspect        - < 80 %, echter Fehlerkandidat
    """
    if is_placeholder(candidate):
        return "placeholder"
    if ref_sim is None:
        return "no_reference"
    if ref_sim >= 0.95:
        return "ok"
    if ref_sim >= 0.80:
        return "near"
    return "suspect"


def agreement(a: str, b: str, spaced: bool = False) -> float | None:
    """Symmetrische Uebereinstimmung zweier Texte.

    ``similarity()`` misst "passt a irgendwo in b". Das greift zu kurz, wenn
    die Referenz unvollstaendig ist -- etwa wenn die Ueberlappungsschwelle
    einzelne Woerter der BBox nicht eingefangen hat. Dann waere der OCR-Text
    laenger als die Referenz und ``similarity()`` lieferte zu Unrecht 0.0.

    Daher: beide Richtungen bewerten und das Maximum nehmen. Das misst
    "enthalten in" in beliebiger Richtung und bleibt gegen unvollstaendige
    Referenzen robust.
    """
    s1 = similarity(a, b, spaced=spaced)
    s2 = similarity(b, a, spaced=spaced)
    vals = [v for v in (s1, s2) if v is not None]
    if not vals:
        return None
    return max(vals)
