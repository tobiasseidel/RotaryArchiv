# Entscheidungsvorlage: Pixelgenaue OCR-Nachprüfung

**Frage:** Go / No-Go / Modell-Tausch für den zweiten, pixelgenauen Prüfdurchgang nach
der Vision-LLM-Bbox-Erkennung.
**Stand:** 26.10.2026 · **Grundlage:** `docs/poc_texterkennung_nachpruefung.md`
(Phasen 0–5, 324 Tests in `tests/test_poc/`, alle ohne DB und ohne Netz)

---

## 1. Ergebnis des PoCs

| Kennzahl | Wert |
|---|---|
| Datenbasis | 72 kalibrierte Seiten, 427 Fälle (50 mit gepflanztem Fehler), 1 156 Streitstellen |
| Markierungsquote Phase 2 (Schwelle 0,05) | **41 %** aller Boxen |
| Precision / Recall Phase 2 | 0,206 / 0,720 gegen Ziel 0,60 / 0,70 → **Abnahme nicht erfüllt** |
| Variante B, Margin 0,02 | 95 markierte Boxen, davon 66 als Fehlalarm gezählt |
| Fehlalarmquote **nach dem Gutachten 26.10.** | **43 %** (Bandbreite 30 – 55 %), nicht 69,5 % |
| Echte Funde unter 24 beurteilten Markierungen | 9 (37,5 %) · 8 echte Fehlalarme · 1 unklar |
| Boxen, die auf ihrem Text sitzen | 28 von 36 (78 %) |
| Großschreibung als Streitursache | 3 von 1 156 Einheiten (1,9 %) – **nicht** der Treiber |
| Geometriefilter (Höhe ≤ 50 ‰ / Rand ≥ 80 ‰) | **verworfen** – erkennt 6 von 7 falschen, verwirft aber 8 von 9 Funden |
| Laufzeit Nachprüfung | 1,2 s je Seite → rund 75 min für 3 769 Seiten (63 Seiten in 75,3 s, einfach gerechnet) |
| Schriftmaß | Original 0,804 gegen `Courier New` 0,876 Strichhöhen je Zeichen (~9 % zu breit) |
| LLM-Text gegen GT in den markierten Boxen | **95 von 95 zeichengleich** – das Modell ist nicht der Störfaktor |

## 2. Die drei Auflagen aus der Rückmeldung vom 25.10.

| # | Auflage | Status |
|---|---|---|
| 1 | Wortpositionierung trägt sich | **erfüllt** – zweifach belegt: Rückmeldung 25.10. und Gutachten (28 von 36 Boxen sitzen) |
| 2 | Erst Datenbank und Abfragen, dann Wortidentifikation | **offen** – 5 Fundstellen notiert, Arbeit noch nicht begonnen |
| 3 | Fehlalarmquote klären | **erfüllt** – 43 % statt 69,5 %; kein Blocker mehr, aber immer noch ~43 % Rauschen |

**Die einzige offene Auflage ist Nummer 2.** Sie ist keine Nice-to-have, sondern die
Voraussetzung dafür, dass es eine Wortabfrage gibt, für die sich die Prüfung überhaupt
lohnt: serverseitige Filterung mit `WHERE` auf indizierten Spalten statt
`Array.filter()` im Browser, paginierte Listen-Endpunkte je Ansicht, ein Index auf dem
normalisierten Token für „Wort suchen". Fundstellen: `V16Units.vue:21-25` (bis zu 501
Requests plus clientseitiges Filtern), `V15Documents.vue:32`, `useApi.js:127-134`
(der `q`-Filter greift serverseitig **nie**, `api/stories.py:105-118` filtert nicht),
`api/erschliessung_overview.py:61-89` und `api/v1.py:337-348` (beide ohne `limit`).

## 3. Was nicht trägt – bewusst vollständig

- **Die Abnahmekriterien sind nicht erreicht.** Phase 2 verfehlt das Ziel um den
  Faktor drei; Phase 3 verfehlt alle drei Kriterien. Die 20-%-Fehlalarmquote ist nur
  bei `--margin 0.92` erreichbar – mit Recall 0,08, also jedem zwölften Fehler.
- **Die Markierung ist kein Finder.** 41 % der Boxen, auf Seite 14 zwölf von achtzehn;
  im Blind-Test als „viel zu viele" beurteilt (PP5).
- **Die Sichtbilder helfen nicht.** `enhanced.png` als nicht hilfreich beurteilt;
  das Overlay zeigt nur Kästen, keinen Text. Der 30-Sekunden-Test der Phase 4 ist
  ohnehin nicht durchführbar, weil der gepflanzte Fehler nirgends sichtbar existiert.
- **Boxplausibilität ist nicht über Koordinaten fangbar** (Blindsight) und betrifft
  ohnehin nur ein Viertel der Markierungen.
- **Ein Modellwechsel ändert nichts am Befund** – in 95 von 95 markierten Boxen stimmt
  der LLM-Text zeichengleich mit der GT; das Problem liegt im Abgleich, nicht im Modell.

## 4. Empfehlung: Go mit Auflagen

Der Mehrwert entsteht nicht in der Erkennung, sondern in den beiden Schritten danach.
Reihenfolge:

1. **Datenbank und Abfragen** (Auflage 2, unverändert offen) – die Bedingung für alles Weitere.
2. **Schriftart und Schriftgrad matchen** – der eigentliche Wertstreiber: Familie aus den
   Glyphenformen, Grad aus der gemessenen Strichhöhe relativ zum Satzspiegel; dazu
   Groß/Klein-Normalisierung im Textabgleich (billig, räumt rund 2 % der Markierungen)
   und gesperrte Versalien/Kapitälchen als eigene Schriftklasse.
3. **Optional und zuletzt:** inhaltlicher Zeilen-Test für das Viertel der Markierungen,
   das keine Zeilenboxen sind – nur wenn sich 1 und 2 gelohnt haben.

Dazu zwei Folgearbeiten, die **keine** Bedingung sind: die Hervorhebung im Overlay neu
schwellen (Ziel 10 – 20 % statt 41 %) und `enhanced.png` aus dem Sichtungsweg nehmen.

**Kein Modell-Tausch. Kein Geometriefilter.**

## 5. Entscheidung

- [ ] Go
- [ ] **Go mit Auflagen** (Empfehlung oben)
- [ ] No-Go
- [ ] Modell-Tausch

Begründung / Datum / Name:
