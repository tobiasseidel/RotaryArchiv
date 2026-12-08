# PoC: Pixelgenaue OCR-Nachprüfung

**Status:** Planung
**Stand:** 2026-10-03
**Umfang:** Proof of Concept – kein Frontend, keine DB-Migration, keine Pipeline-Änderung

---

## 1. Ziel

Nach der Texterkennung durch das spezialisierte LLM (Bounding-Box-Ebene) prüfen, ob wir den
erkannten Text gegen das Originalbild nachprüfen können:

1. **Lokalisierung** – erkannte Wörter pixelgenau im Original verorten.
2. **Verifikation** – den Text gegen das Bild abgleichen und OCR-Fehler zuverlässiger finden.
3. **Darstellung** – Ergebnis als Overlay und kontrastverstärkte Ansicht nachvollziehbar machen.

Der Fokus liegt auf **maschinengeschriebenen Texten** (Schreibmaschine/Druck), nicht Handschrift.

### Abgrenzung (bewusst nicht im PoC)

- DB-Schema / Alembic-Migrationen
- API-Endpunkte und Frontend
- Worker-/Pipeline-Integration
- erneuter LLM-Lauf (wir verwenden die gespeicherten Texte)
- CTC-Forced-Alignment (späterer Ausbauschritt, siehe Abschnitt 8)

---

## 2. Ausgangslage im Projekt

| Vorhanden | Fundstelle |
|---|---|
| 103.643 BBoxen, davon 13.863 mit `ocr_results_data` (mehrere Engines) | `rotary_archiv.db` |
| 2.085 manuell `confirmed` BBoxen → erste Ground-Truth-Quelle | `bboxes.review_status` |
| 100 Seiten mit `PDF_NATIVE` → echter, nicht per OCR erzeugter Text als Referenz | `ocr_results.source` |
| 226 Seitenbilder als PNG, sonst PDF + `extract_page_as_image()` | `data/documents/pages/` |
| 226 Debug-Crops zum Sichtprüfen | `data/debug/bbox_crops/` |
| Tesseract 5.4 mit `deu`, `deu_latf`, `eng` (Windows) | `TESSERACT_CMD` in `.env` |
| `pytesseract.image_to_data()` wird bereits aufgerufen, **Wortkoordinaten aber verworfen** | `src/rotary_archiv/ocr/tesseract_ocr.py:87` |
| Crop, Deskew, Preprocessing | `src/rotary_archiv/utils/image_utils.py` |
| Zeichenweiser Vergleich (positionsweise – zu naiv) | `src/rotary_archiv/ocr/bbox_ocr.py:41` |
| OpenCV + NumPy + reportlab (PDF mit Textlayer) | `requirements.txt` |

### Feststellungen aus der Bestandsaufnahme

- **Encoding ist sauber.** Die DB speichert korrekt UTF-8. Die anfänglich auffälligen `?` in
  Konsolen-Ausgaben waren ein Problem der Windows-Konsole, nicht der Daten. Tatsächlich
  enthalten 501 BBoxen ein `?`; davon sind 494 echte Fragezeichen, nur 7 stehen zwischen
  Buchstaben und sind verdächtig auf einen fehlgeschlagenen Umlaut. Umlaut-Verteilung:
  16.798 × `ä`, 6.930 × `ö`, 15.921 × `ü`, 11.285 × `ß` → Umlauterkennung funktioniert
  grundsätzlich.
- **Der vorhandene Vergleich ist zu naiv.** `compare_ocr_results()` vergleicht Zeichen
  positionsgleich. Ein einzelner Auslassungs-/Einfügungsfehler verschiebt alle folgenden
  Zeichen und erzeugt eine Kaskade von Scheinabweichungen. Das ersetzen wir durch ein echtes
  Sequenz-/Wort-Alignment.
- **Tesseract liefert schon mehr, als wir verwenden.** `image_to_data()` enthält Wortboxen,
  Einzelkonfidenzen und Zeilennummern – aktuell wird nur der Mittelwert genutzt.

### Koordinaten: `bbox_pixel` ist **kein** Pixelmaß

Der wichtigste Befund der Datensatz-Erstellung – und ein Defekt im Bestandscode.
Die Spalte heißt `bboxes.bbox_pixel`, enthält aber **keine Pixel**, sondern Koordinaten
auf einem **0–1000-Raster je Achse**, so wie das OCR-LLM sie liefert. Umrechnung:

```
pixel = wert / 1000 × (ocr_results.image_width  bzw.  image_height)
```

Implementiert und getestet in `scripts/poc_textverify/coords.py` (`bbox_to_pixels()`).
Reproduzierbar über:

```
python -m scripts.poc_textverify.coords_check              # Geometrie-Test, ~30 s
python -m scripts.poc_textverify.coords_check --tesseract  # + Ausschnittstest, ~2 min
```

**Nachweis** (vier voneinander unabhängige Wege, alle zugunsten der 0–1000-Deutung):

| Weg | Ergebnis |
|---|---|
| Wertebereiche über alle Dokumente | `x` endet konstant bei ~1000, nie bei der tatsächlichen Bildbreite (694, 697, 707, 715, 723 …) |
| Geometrie gegen PDF-Textlayer, Dokument 15 | **214 : 2** Boxen zugunsten 0–1000; Median-Übereinstimmung **0,999** statt 0,922; ≥ 95 %: **91,6 %** statt 21,1 % |
| Sichtprüfung, Seite 8 | Überlagerung gezeichnet: 0–1000-Boxen liegen auf dem Text, Pixel-Boxen sind nach rechts verrückt und ragen über den Seitenrand |
| Ausschnittstest mit Tesseract (nicht zirkulär) | born-digital **10 : 0** (Ø F1 0,583 statt 0,000), Scans **16 : 2** (Ø F1 0,219 statt 0,024) |

**Symptom im Bestandscode:** `bbox_ocr.py` reicht `bbox_pixel` ungekürzt an
`crop_bbox_from_image()` (Zeile 369), also *als Pixel*. Bei Bildbreiten ≠ 1000 verschiebt
sich der Ausschnitt nach rechts und wird am Rand abgeschnitten – die Zeilenanfänge fehlen.
Das ist die wahrscheinliche Ursache dafür, dass in der DB `tesseract.text` als
`'u Kt aS'` mit Konfidenz **0,365** steht: Tesseract liest dort schlicht die falsche Stelle.
`job_processor.py:1704-1708` kennt das Problem und hantiert mit einer Heuristik
(„wenn die Koordinate die Crop-Größe übersteigt, als 0–1000 deuten“), die `bbox_ocr.py`
nicht anwendet.

**Für den PoC folgt:** alle Zugriffe laufen über `bbox_to_pixels()`. Die Reparatur von
`bbox_ocr.py` ist bewusst *nicht* Teil des PoC (Abgrenzung), wird aber in Phase 5 als
Ergebnis mitgeliefert, weil sie die Wortlokalisierung von Phase 1 überhaupt erst
verlässlich macht.

### Datensatz-Status nach Phase 0/1

Die Aufteilung ist **zweigeteilt** (beide entstehen in einem Lauf von
`python -m scripts.poc_textverify.dataset`):

| Datei | Inhalt | Größe | Repo |
|---|---|---:|---|
| `dataset.json` | ausschließlich Proben mit `gt_text` – der GT-Fixpunkt | 2,0 MB | ✅ eingecheckt |
| `boxes.json` | **alle** Boxen aller Seiten (Overlay + Seitenwahl) | 5,0 MB | gitignored, Cache aus der DB |
| `page_text.json` | `ocr_results.text` je Seite (Seitenschnitt) | 2,2 MB | gitignored |

Grund für die Trennung: der Fixpunkt muss versioniert sein, der volle
Boxbestand nicht – der wächst bei jeder Neuerzeugung um 5 MB und ist
unmittelbar aus der Datenbank reproduzierbar. Ohne `boxes.json` zeigt die
Overlay-Ansicht jedoch nur den geprüften Anteil einer Seite (Runner meldet
das ausdrücklich).

`dataset.json` – 1 992 Proben mit Ground Truth:

| Kategorie | Anzahl | Bedeutung |
|---|---:|---|
| `ok_known_correct` | 1 695 | manuell `confirmed` Boxen, Negativekontrolle |
| `ok` | 278 | ≥ 95 % Übereinstimmung mit dem PDF-Textlayer |
| `placeholder` | 18 | `image` / `image_caption` – gar kein Text, kein Fehler |
| `near` | 1 | 80–95 %, Breite-Box auf Seite 94 (259 Wörter), ref_sim 0,919 |

Damit stimmen **278 von 279 auswertbaren Boxen** mit dem Textlayer überein – das bestätigt
zunächst die Qualität der vorliegenden Erkennung *und* taugt als Ausgangslage für Phase 5:
gepflanzte Fehler müssen sich eindeutig von diesem Hintergrund abheben.

> **Korrektur:** Bisher stand hier `suspect: 1` und wurde als bekannte
> GT-Schwäche gewertet. Die Ursache war tatsächlich ein Defekt in
> `textalign.similarity()` (siehe Phase 1, Erkenntnis 4); seit der
> Korrektur steht dieselbe Box als `near`.

`boxes.json` enthält zusätzlich zu diesen 1 992 Proben 4 541 `no_gt`
(Boxen, die niemand geprüft hat), 88 `rejected` (als falsch markiert, aber
ohne korrigierten Text), 38 `no_reference` (Faksimile/Handschrift ohne
Textlayer) und 24 `placeholder` ohne überlappenden Text – zusammen
**6 683 Boxen auf 629 Seiten**.

**Seitenpool** (`pages_per_document` in `boxes.json`):

| Dokument | Seiten | Boxen | davon GT |
|---|---:|---:|---:|
| 9 | 208 | 2 008 | 245 |
| 4 | 121 | 1 679 | 169 |
| 2 | 104 | 1 294 | 255 |
| 15 (born-digital) | 95 | 357 | 297 |
| 5 | 88 | 1 168 | 865 |
| 3 | 13 | 177 | 161 |
| **Summe** | **629** | **6 683** | **1 992** |

Boxverteilung je Seite: 1–3 → 112, 4–10 → 253, 11–20 → 204, 21+ → 60.
Die fünf Scan-Dokumente wurden nach Ausbeute an `confirmed`-Boxen gewählt
und decken 1 695 (81 %) der gesamten, in der Datenbank vorhandenen
Negativekontrolle ab; `auto_confirmed` gilt **nicht** als GT
(`bbox_ocr.py` setzt den Status per Tesseract-Vergleich – für unsere
Prüfung zirkulär –, `job_processor.py` per LLM-Sichtlauf; aus der DB nicht
unterscheidbar).

---

## 3. Architektur des PoC

Eigenständiges Paket, das nur liest. Keine inhaltliche Änderung an
`src/rotary_archiv/` – mit **zwei** bewussten, rein additiven Ausnahmen:

1. `TesseractOCR.extract_words()` (Phase 1): eine neue Methode, die die
   bisher verworfenen Wortkoordinaten aus `image_to_data()` zurückgibt.
   Keine bestehende Methode wird verändert, dadurch läuft der PoC auf
   demselben Code wie die Produktion, ohne sie zu berühren.
2. Die Alignment-Funktion (Phase 2) so schreiben, dass sie später
   austauschbar in `bbox_ocr.py:41` übernommen werden kann.

```
scripts/poc_textverify/
├── __init__.py
├── run.py            # CLI: python -m scripts.poc_textverify --pages 1001,1047
├── dataset.py        # Seiten/BBoxen auswählen, Ground Truth zusammenführen
├── wordloc.py        # Tesseract TSV → Wortboxen in Seitenkoordinaten
├── align.py          # Wort-Alignment LLM-Text ↔ Tesseract-Text
├── verify.py         # Prüfscore je Wort/BBox
├── calibrate.py      # Precision/Recall gegen gepflanzte Fehler
├── report.py         # Sichtprüfung: report.html mit Scan-Ausschnitten + Texten
├── clean_text.py     # Sichtprüfung: clean_text.html, Textschicht auf dem Scan
├── glyphmatch.py     # Kernfrage Phase 3: bildlicher Zeichenabgleich
├── overlay.py        # PNG-Overlay, Kontrast-Varianten, HTML-Report
└── metrics.py        # Auswertung gegen Ground Truth

data/poc/textverify/
├── report.html           # Sichtprüfung aller markierten Boxen (report.py)
├── report/crops/<page>_<bbox>.png   # Ausschnitte dafür
├── clean_text.html       # Einstieg: Textschicht je Seite (clean_text.py)
├── verify.json           # Rangliste der Prüfscore-Werte (run.py)
└── <page_id>/
    ├── overlay.png           # Original + farbige Wortboxen
    ├── enhanced.png          # kontrastverstärkte Originalseite
    ├── page.jpg              # Seite im OCR-Zustand (Untergrund für clean_text.html)
    ├── clean_text.html       # positionsgenauer, gut lesbarer Text-Layer
    ├── words.json            # Wortboxen, Scores, Kandidaten
    └── report.md             # Metriken dieser Seite

tests/test_poc/           # synthetische Fixtures, laufen ohne DB und ohne Tesseract
```

**`.gitignore` – entschieden:** `data/*` ignoriert weiter alles unter `data/`, geöffnet ist
gezielt nur `!data/poc/textverify/dataset.json` (2,0 MB, enthält auch die Dokumentpfade,
damit der Runner ohne Datenbank läuft). Alle übrigen Artefakte (`overlay.png`, `words.json`,
`boxes.json`, `page_text.json`, Seitenordner) bleiben außerhalb des Repos; sie sind aus
`dataset.py` reproduzierbar.

---

## 4. Phasen

### Phase 0 – Datensatz & Ground Truth *(½ Tag, blockiert alles)*

**Aufgaben**

- [x] Encoding klären – **erledigt, Ergebnis siehe Abschnitt 2**
- [x] Stichprobe gewählt – **abweichend vom Ursprungsplan:** statt manueller Auswahl
      zwei komplementäre Quellen:
      1. **Dokument 15** (`ll_heft_13.pdf`, born-digital, QuarkXPress-Textlayer):
         357 `OLLAMA_VISION`-Boxen mit **geometrischer** Ground Truth aus
         `pdftotext -bbox` – die Zuordnung erfolgt über Flächenüberlappung, **nicht**
         über Textalignment. Sonst wäre die Bewertung zirkulär.
      2. **1 695 manuell `confirmed` Boxen** aus den Schreibmaschinen-Scans
         (Doks 2, 3, 4, 5, 9 – 81 % der gesamten Negativekontrolle der
         Datenbank): `gt_text = text` – sie messen, wie viele Fehlalarme das
         Verfahren bei ohnehin korrekten Boxen produziert.
- [x] `dataset.json` aufbauen – **1 992 Proben mit GT**, dazu `boxes.json` mit allen
      6 683 Boxen; Aufteilung und Seitenpool siehe Abschnitt 2
- [x] Koordinatenfrage klären – **`bbox_pixel` ist ein 0–1000-Raster, kein Pixelmaß**,
      siehe Abschnitt 2; Umrechnung in `coords.py`
- [ ] ~100 BBoxen manuell korrigieren, damit **echte OCR-Fehler** im Datensatz sind
      *(zurückgestellt auf Phase 5: die Metrik liegt jetzt bei 278/279 – ein sauberer
      Hintergrundwert, gegen den sich gezielt eingestreute Fehler messen lassen.
      Manuell zu korrigieren wäre jetzt nur noch die endgültige Fehler-Referenz.)*
- [x] Ziel ~300–500 BBoxen mit verlässlichem Referenztext – **1 992 erreicht**
      (von ursprünglich 757; die Obergrenze der `confirmed`-Auswahl wurde aufgehoben,
      s. Erkenntnis 1 in Phase 1)

**Abnahme:** Jede BBox im Datensatz hat `gt_text`. ✅ 1 992/1 992
(`gt_source`: `native_word_overlap` | `manual_confirmed`; `none` kommt in
`dataset.json` nicht mehr vor, die 38 Boxen ohne Textlayer stehen nur noch
in `boxes.json`).

### Phase 1 – Wortlokalisierung *(1–2 Tage)*

**Aufgaben**

- [x] `TesseractOCR.extract_words()`: `image_to_data()` → `[{text, conf, box}]` zurückgeben
      (Bestandsfunktion erweitern, nicht ersetzen) – **erledigt**,
      `src/rotary_archiv/ocr/tesseract_ocr.py`. Konfidenz wie im Rest der
      Klasse auf 0–1 normalisiert, zusätzlich `block`/`par`/`line` für die
      Zeilenzugehörigkeit.
- [x] Koordinatentransformation → Seite – **bewusst anders umgesetzt** als
      geplant, siehe „Abweichung“ unten. Umsetzung in `wordloc.py`
      (`PageGeometry`, `bbox_on_page`, `load_page_image`).
- [x] Ergebnis: pro BBox Wortliste mit Pixelboxen auf **Seitenebene**
- [x] Sichtprüfung: `overlay.png` mit Wortboxen für 10 Seiten, manuell beurteilt
- [x] Repräsentative Seitenauswahl: `select_pages()` in `run.py`, zweifach
      gestreut (Dokument × Boxzahl), `--native N` für geburtige Seiten,
      `--pages`/`--all` als Übersteuerung. Deterministisch, 4 Regressionstests.
- [x] Seitenschnitt in `words.json`: `page.coverage` (eindeutig gezählte
      Tesseract-Wörter in BBoxen / alle) und `page.agreement_page`
      (ganze Seite als eine Box, vgl. Erkenntnis 5)
- [x] `textalign.similarity()` korrigiert (Erkenntnis 4), Datensatz neu
      erzeugt – die `suspect`-Box klassiert sich dadurch als `near`

**Abweichung: ganze Seite statt Ausschnitt.** Geplant war, pro BBox einen
Ausschnitt zu lesen und die Wortboxen zurück auf die Seite zu rechnen.
Umgesetzt wird: **ein Tesseract-Lauf pro Seite**, die BBox wird in den
Seitenraum übersetzt und geschnitten. Gründe:

- Wortboxen für die Überlagerung fallen sowieso pro Seite an – ein Lauf
  statt *n* Läufen (3,3 s vs. pro Box).
- Es entfällt die fehleranfällige Rückrechnung Ausschnitt → Seite
  (DPI, Deskew, Versatz).
- Ausschnitte von 30 × 18 px, wie sie bei kleinen Boxen herauskämen, sind
  für Tesseract unbrauchbar.
- PSM 3 (automatisch) passt zu ganzen Seiten besser als PSM 6
  (einheitlicher Block), das `bbox_ocr.py` für Ausschnitte verwendet.

Die DPI- und Deskew-Logik wird dennoch wiederverwendet, nur nicht auf den
Ausschnitt bezogen: `load_page_image()` extrahiert mit
`settings.pdf_extraction_dpi` **und begradigt wie beim OCR-Lauf**, danach
skaliert `PageGeometry` vom Bildraum des LLM (`ocr_results.image_width/
height`) in den Seitenraum. Das Deckungsgleichheitsverhältnis wird
geprüft (`aspect_deviation`, Toleranz 2 %) und die Box im Zweifel
verworfen statt still falsch platziert.

**Erkenntnisse**

1. **`DocumentPage.deskew_angle` ist eine Falle.** In 523 von 618 Seiten
   der Scans (Doks 2, 4, 5, 9) ist der Winkel gesetzt, während das OCR
   ohne Deskew lief – er wurde per Nachlauf-Messung nachgefüllt
   (`pages.py:463`, Filter `deskew_angle IS NULL`). Verlässlich ist
   allein `bboxes.deskew_angle`, das aus `bbox_data[*].deskew_angle`
   stammt, d. h. dem tatsächlich angewandten Winkel: dort steht bei
   genau diesen 523 Seiten `None`. Wer nach `DocumentPage` begradigt,
   dreht die Seite um ±1° weg von den gespeicherten Koordinaten –
   `bbox_ocr.py:367` tut genau das. Für Dokument 15 stimmt beides
   (nur 2 von 98 Seiten sind geneigt, Winkel identisch).
2. **Wörter dürfen nicht nach `(y, x)` sortiert werden.** Die Scans sind
   durchweg ±1° geneigt; über eine Zeilenlänge von 1600 px sind das
   rund 28 px Steigung, die die Sortierung **kehrt herum** macht.
   Erstes Ergebnis: `'EN CLUB-DRESD ROTARY'` statt
   `'ROTARY CLUB DRESDEN'`, und die mittlere Übereinstimmung fiel von
   0,98 auf 0,16, obwohl jede Wortbox richtig auf dem Wort saß.
   Korrektur in `words_in_box()`: Zeilen nach Tesseracts
   `block`/`par`/`line`, sonst visuell über die senkrechte Überlappung
   zum unmittelbaren x-Nachbarn. Zwei Regressionstests.
3. **Seiten mit „zu wenigen Boxen“ waren ein Artefakt der Auswahl.**
   Seite 43 hatte in der Datenbank 17 OCR-Boxen (davon 2 im alten
   Datensatz), Seite 77 sechs (davon 3), Seite 149 vierzehn (davon 1).
   Ursache: `build_confirmed_samples(limit=400)` schnitt die Auswahl bei
   genau 400 Boxen mitten in Dokument 4 ab; Dokumente 5–14 kamen gar nicht
   vor, obwohl die Datenbank 2 085 bestätigte Boxen in 13 Dokumenten hat.
   Wer daraus folgerte, das LLM erkenne auf diesen Seiten fast nichts, sah
   den Prüfstand, nicht den Erkennungsstand. Deshalb: `dataset.json` führt
   nur noch Ground Truth, `boxes.json` den **vollen** Boxbestand (6 683
   Boxen auf 629 Seiten), und der Runner meldet ausdrücklich, wenn
   `boxes.json` fehlt. Echte Ausnahmeseiten gibt es trotzdem (69 in der
   Datenbank mit ≤ 2 Boxen) – sie sind über den erweiterten Seitenpool
   überhaupt erst erreichbar.
4. **`textalign.similarity()` liefert bei lokalem Versatz 0,0.** Der
   Suchanker wird aus den Positionen des längsten gemeinsamen Blocks
   gebildet, der zulässige Fensterbereich dagegen allein aus der
   Gesamtlängen-Differenz. Liegt der Anker außerhalb von
   `0 … len(reference) - len(candidate)` und tiefer als −10, prüfte die
   ±10-Jitter-Schleife **kein einziges Fenster** und gab 0,0 zurück –
   obwohl die Texte übereinstimmen. Realfall Seite 20: offset −14 bei
   room 12, Übereinstimmung 0,00 statt 0,984. Betroffen war auch die
   Phase-0-GT: die einzige `suspect`-Box (Seite 94) war kein
   GT-Artefakt, sondern dieser Defekt – sie steht jetzt als `near`
   (0,919). Korrektur: Anker in den gültigen Bereich klemmen; vier
   Regressionstests.
5. **Die ganze Seite als Box braucht kein neues Modul** – `words.json`
   enthält den Seitenschnitt bereits: `page.coverage` (Anteil der
   Tesseract-Wörter, die in *irgendeiner* BBox liegen, eindeutig gezählt)
   und `page.agreement_page` (LLM-Seitentext `ocr_results.text` gegen die
   Tesserakt-Lesung der ganzen Seite). Beide sind unabhängig von der
   Segmentierung und beantworten genau die Frage bei sparsamen Seiten:
   wie viel der Seite wird überhaupt geprüft. Auf Seite 813 z. B. nur 27 %
   (eine BBox, der Rest unbedeckt), auf Seite 20 dagegen 99 %.

**Erste Messung – nur geprüfte Boxen** (10 Seiten, 4 050 Wörter, 56 BBoxen, davon 7 Platzhalter):

| Kennzahl | Wert |
|---|---:|
| Übereinstimmung LLM ↔ Tesseract, Median (n=49) | **0,979** |
| Ø (n=49) | 0,890 |
| ≥ 0,95 | 32 von 49 |
| < 0,80 | 11 von 49 – **alle auf einer Seite** (121, Dok 3) |
| Boxen ohne zugeordnetes Wort | 1 (Platzhalter `image`) |
| Laufzeit | 0,8–3,6 s pro Seite |

Seite 121 ist ein qualitativ schlechter Scan: Ø-Konfidenz 0,47,
Tesseract liest dort `'ed et ah g Ped [23 ae ks bc @ w Bie & 3'`, wo das
LLM korrekt „Rotary Club Dresden“ liefert. Das ist kein Problem der
Wortlokalisierung, sondern der Erkennungsqualität – genau der Grund,
warum Phase 2 die Konfidenz als Score-Bestandteil mitführt und Phase 3
den Pixelabgleich braucht.

**Zweite Messung – repräsentative Auswahl, vollständiger Boxbestand**
(`--n 10` nach den Erkenntnissen 3 und 5; Zahlen aus den erzeugten
`words.json` nachgerechnet):

Auswahl: Dokumente 2:2, 3:1, 4:2, 5:2, 9:2, 15:1 – Boxen je Seite von
1 (Seiten 20, 214, 813) über 14/33/43/74 bis 101 (Seite 95), d. h. der
gesamte Bereich der Pool-Verteilung ist abgedeckt und die geburtige
Seite ist mit genau einem Platz dabei.

| Kennzahl | Wert |
|---|---:|
| Seiten / Boxen / Wörter | 10 / 273 / 3 604 |
| Ø Tesseract-Konfidenz | 0,833 |
| Übereinstimmung LLM ↔ Tesseract, Median (n=269) | **0,946** |
| Ø (n=269) | 0,806 |
| ≥ 0,95 | 129 von 269 |
| < 0,80 | 77 von 269 |
| Deckung der Seite durch BBoxen, Ø / Median | **82,9 % / 89,9 %** |
| Seiten mit < 80 % Deckung | 3 von 10 (285: 71 %, 813: 27 %, 1296: 75 %) |
| Seitenabgleich ganze Seite, Ø / Median | 0,781 / 0,829 |
| Laufzeit | 0,9–5,5 s pro Seite |

Die 77 Werte unter 0,80 verteilen sich extrem ungleich: Seite 711 (43
Boxen) liegt im Mittel bei 0,58, Seite 813 (eine Box) bei 0,16 – die
übrigen sieben Seiten liegen zwischen 0,77 und 0,99. Genau diese
Konzentration ist das Signal, das Phase 2 heben soll.

Der Mittelwert 0,806 liegt deutlich unter den 0,890 der ersten Messung –
keine Verschlechterung, sondern ein Effekt der Auswahl: dort hatte ein
Mensch die Boxen **vorher** für korrekt erklärt, hier zählen alle.

Auffällig im Detail:

- **Seite 20** (eine Box, 99 % Deckung): LLM-Text 3 559 gegen
  Tesseract-Text 3 560 Zeichen – Übereinstimmung 0,984. Vor der
  Korrektur von `similarity()` stand hier 0,00 (Erkenntnis 4).
- **Seite 813** (eine Box, 27 % Deckung): die BBox bedeckt nur den
  ersten Absatz, der Rest der Seite ist ungeprüft; der Boxtext umfaszt
  41 077 Zeichen bei 147 zugeordneten Worten, Uebereinstimmung 0,16.
- **Seite 711** (43 Boxen, 81 % Deckung): einzelne Boxen stimmen sehr
  gut (0,90–1,00), der Mittelwert zerfällt durch drei Boxen ohne Wort
  und mehrere Zeilen, die Tesseract anders segmentiert.

**Abnahme:** ≥ 95 % der Wörter liegen sichtbar auf dem richtigen Wort
(manuelle Stichprobe, 200 Wörter). ✅ Sichtprüfung der ersten Auswahl
von `overlay.png` auf 14, 77, 1245, 1285: jede Wortbox auf dem
zugehörigen Wort, BBoxen decken die Textblöcke ab, die begradigte Seite
1245 (3,14°) stimmt ebenfalls. ✅ Nach Auswahlwechsel erneut geprüft auf
813 (sparsam: eine BBox über 27 % der Seite, Rest korrekt unbedeckt
gelassen) und 95 (101 BBoxen, alle gezeichnet, Mehrheit auf ihrem Text;
die rechtsschriftige Namenspalte bleibt ohne BBox und ist über die
Deckung sichtbar).

### Phase 2 – Textabgleich & Prüfscore *(1–2 Tage)*

**Aufgaben**

- [x] Wortbasiertes Alignment (Levenshtein/Diff auf Wortebene) statt zeichenweisem
      Vergleich → Status je Wort: `match | mismatch | missing | extra`
- [x] Prüfscore je BBox aus: Alignment-Ähnlichkeit, mittlerer Tesseract-Konfidenz,
      Tintenmetrik. Statt der `black_pixels_per_char`-Werte aus der DB wird die
      Tinte im PoC neu aus dem Seitenbild gemessen – die DB-Metrik skaliert die
      X-Koordinate mit 0,7 und trifft nur bei Bildbreite ~694 zufällig zu
      (`quality_metrics.BBOX_CROP_X_SCALE`), außerdem zählt sie `len(text)` statt
      Glyphen.
- [x] Ausgabe `words.json` + Fehler-Ranking
- [x] Kalibrierung gegen Ground Truth: welche Schwelle erkennt echte Fehler?
      → Precision/Recall der Fehlererkennung
- [x] Sichtprüfung als `report.html`: Ausschnitt der Box aus dem Originalscan
      neben LLM-Text, Tesseract-Lesung und Ground Truth, mit Urteilsknopf je
      Box (`python -m scripts.poc_textverify.report`)

**Abnahme:** Fehlerdetektion mit Precision ≥ 0,6 bei Recall ≥ 0,7 gegen `gt_text`.

> Ergebnis ist auch ohne Phase 3 verwertbar: Es beantwortet, ob die Nachprüfung überhaupt
> Fehler findet – bevor aufwändige Pixelvergleiche gebaut werden.

#### Ergebnis der Abnahme: **nicht erfüllt** (Messung vom 04.10.2026)

Reproduzierbar mit

```
python -m scripts.poc_textverify.calibrate --target-gt 400 --rate 0.10 --seed 7
```

Auswahl und Umfang: 1 797 saubere GT-Boxen (`gt_text == text`) auf 310 Seiten
stehen zur Verfügung, daraus stratifiziert nach Dokument und Seitenreihenfolge
72 Seiten mit rund 429 Boxen. Bewertet werden **427 Fälle**, davon **50 mit
gepflanztem Fehler (11,7 %)** – `drop_word` 11, `dup_word` 15, `substitute` 12,
`transpose` 12. 2 Boxen hatten kein einziges Tesseract-Wort, 0 waren nicht
vergleichbar. Tesseract-Laufzeit 371 s für die 72 Seiten.

**Beste Parameterkombination** (`trust_weight` 0, `ink_weight` 0, Schwelle 0,05):

| Kennzahl | Wert |
|---|---:|
| Precision | **0,206** |
| Recall | 0,720 |
| F1 | 0,320 |
| gefunden / gepflanzt | 36 von 50 |
| Fehlalarme | 139 |
| davon `drop_word` | **11 von 11** |
| davon `dup_word` | 12 von 15 |
| davon `transpose` | 8 von 12 |
| davon `substitute` | **5 von 12** |
| Abnahme (≥ 0,60 bei ≥ 0,70) | **NICHT ERFÜLLT** |

PR-Kurve derselben Kombination:

| Schwelle | Precision | Recall | F1 |
|---:|---:|---:|---:|
| 0,05 | 0,206 | 0,720 | 0,320 |
| 0,10 | 0,215 | 0,560 | 0,311 |
| 0,15 | 0,215 | 0,460 | 0,293 |
| 0,20 | 0,179 | 0,340 | 0,234 |
| 0,25 | 0,159 | 0,280 | 0,203 |
| 0,30 | 0,128 | 0,200 | 0,156 |
| 0,40 | 0,145 | 0,180 | 0,161 |
| 0,50 | 0,154 | 0,120 | 0,135 |
| 0,60 | 0,050 | 0,020 | 0,029 |

Auch jenseits der beschrifteten Stichprobe markiert die Empfehlung **41,1 %**
aller entscheidbaren Boxen (419/1 020), ohne `gt_text` sogar **44,0 %**
(248/564). Der ehrlichere Wert liegt also *unter* der gemessenen Precision,
weil die Negativbeispiele bestätigte – also günstige – Boxen sind.

#### Untersuchte Signale im Vergleich

Alle Merkmale auf denselben 427 Fällen; AUC = Fläche unter der ROC-Kurve,
„bestes P“ = höchste Precision bei Recall ≥ 0,70.

| Merkmal | AUC | bestes P bei R ≥ 0,70 |
|---|---:|---:|
| Boxtext ↔ LLM-Seitentext (`contain`) | **0,790** | **0,265** |
| Ausschnitt-Schnittmenge Boxtext ↔ Seitentext (`region`) | 0,731 | 0,197 |
| Tesseract-Alignment `discrepancy` | 0,712 | 0,206 |
| Tintenabweichung `ink_signal` | 0,493 | – (nicht trennend) |
| mittlere Tesseract-Konfidenz | 0,412 | – (invers informativ) |
| beste gewichtete Summe über alle Signale | 0,790 | 0,265 |

Die Kombination bringt nichts: Jedes Zulegen von `discrepancy` oder `region`
zum Seitentext-Signal *verschlechtert* die Precision bei festem Recall. Die
Merkmale sind nicht unabhängig – sie messen alle „stimmt der Boxtext mit einer
zweiten Lesart überein", und die zweite Lesart macht dieselben Fehler wie die
erste.

**Theoretische Untergrenze:** Bei 11,7 % Fehleranteil entsprechen
Precision 0,60 bei Recall 0,70 einer Falschalarmquote von 6,2 %. Unter der
grob gültigen Annahme gleichstreuender Merkmale bräuchte das eine **AUC von
rund 0,93** – gemessen sind 0,79.

#### Warum: das Rauschen ist so groß wie das Signal

Wortalignment auf bekannt **korrektem** Text (377 Negative) nach dem
Tokenisierungs-Fix:

| Kennzahl | vorher | nachher |
|---|---:|---:|
| Diskrepanz Median / p75 / p90 | 0,053 / 0,355 / 0,672 | **0,018 / 0,115 / 0,489** |
| abweichende Token | 18,9 % | **12,8 %** |
| AUC des Signals | 0,653 | **0,712** |

Der Fix (Erkenntnis 6) hat das Rauschen also um mehr als ein Drittel
gesenkt – und die Precision nur von 0,187 auf 0,206 gebracht. Der Grund steht
in der Tabelle oben: ein gepflanzter Einzelwortfehler verschiebt die
Diskrepanz einer Box mit 8 Token um etwa 0,125, ein Zeichenfehler um etwa
0,01–0,03. Das Rauschen derselben Größe liegt bei p75 = 0,115. **Signal und
Rauschen überlappen**, und keine Gewichtung kann sie trennen, weil beide
dieselbe Form haben.

Die Sortierung nach Fehlerart bestätigt die Diagnose strukturell:

- `drop_word` **11/11** und `dup_word` 12/15 werden gefunden – das sind
  Wortgrenzen-Fehler, und genau die sieht das Wortalignment.
- `substitute` 5/12 und `transpose` 8/12 fallen durch – Einzelzeichen in
  einem Wort. Dafür bräuchte es die Pixel-Ebene aus Phase 3.

#### Erkenntnisse

6. **Tokenisierung war die größte Rauschquelle.** Die Wortgrenzen der beiden
   Lesarten stimmen nicht überein: das LLM liefert eine Überschrift als
   `SEKRETARIAT:WAISENHAUSSTR.20`, Tesseract als `SEKRETARIAT: WAISENHAUSSTR.
   20`; `join_words()` wirft die Zeilenumbrüche weg, sodass aus
   `Golfspielan-\nlage` ein `Golfspielan- lage` wird. Beides erzeugte einen
   Wanderteff von mehreren Fehlern bei identischem Inhalt. `align.tokenize()`
   trennt jetzt an jedem nicht-wortbildenden Zeichen und stellt auf der
   Tesseract-Seite Zeilenenden-Bindestriche wieder her (Tests
   `test_satzzeichen_ist_woertrenner`, `test_tesseract_zeilenenden_...`).

7. **Der LLM-Seitentext ist die beste verfügbare zweite Lesart – und trotzdem
   zu schwach.** `ocr_results.text` liefert AUC 0,790 (gegen 0,712 für
   Tesseract), weil beide Lesarten aus derselben Quelle stammen und damit
   dieselbe Segmentierung haben. Er taugt aber nicht als Referenz:
   - Auf 47 der 634 Seiten mit Seitentext (7 %) degeneriert er in
     Wiederholungsschleifen (`i,i,i,i…`, `1-1-1-1…`); die Boxen dieser Seiten
     haben eine `contain`-Median von 0,455, obwohl sie korrekt sind.
   - Auf 61 Seiten (10 %) ist der Seitentext deutlich kürzer als die Summe der
     Boxtexte (p5 des Verhältnisses 0,24) – Inhalte fehlen schlicht.
   - Selbst auf den 534 unauffälligen Seiten sind nur **302 von 1 576
     (19 %)** sauberen Boxen zu mehr als 97 % im Seitentext enthalten. Der
     Grund ist nicht Messfehler, sondern inhaltlich: Überschriften, Tabellen
     und Seitenränder stehen in den Boxtexten, aber nicht im Fließtext
     (`6. JAHRGANG NR. 4 (234)`, `Präsident: K.v.Frenckell / Vicepris.:
     Koppenberg …`).
   - Nur 52 % (815/1 573) der sauberen Boxtexte sind als Teilstring im
     normalisierten Seitentext enthalten.

8. **„Beide Referenzen einig gegen die Box“ rettet die Precision nicht.** Die
   Idee, nur zu markieren, wenn Tesseract *und* Seitentext am selben Token
   widersprechen (Auszählung über alle 427 Fälle), bringt AUC 0,675 und
   Precision 0,201 – schlechter als der Seitentext allein. Der Grund: alle
   drei Lesarten lesen dasselbe schwierige Schriftbild, sie scheitern also
   **gemeinsam** an denselben Stellen, statt unabhängig zu sein.

9. **Boxlänge hilft nicht.** Der Fehlerbeitrag einer Pflanzung ist konstant
   (ein Token), das Tesseract-Rauschen wächst mit der Länge – klingt nach
   einem Hebel für kurze Boxen, ist aber messbar keiner: aufgeteilt nach
   `n_units` (0–6 / 6–12 / 12–25 / 25–60 / > 60) liegt die beste Precision
   je Stratum zwischen 0,15 und 0,31, nirgends bei 0,6.

> **Fazit:** Textvergleich allein erreicht die Abnahme nicht – nicht mit
> Tesseract, nicht mit dem LLM-Seitentext, nicht mit ihrer Kombination. Das
> ist die quantitative Begründung für Phase 3: gefragt ist ein Verfahren, das
> den *Beweis* liefert statt einer zweiten Lesart, und das ist der
> zeichenweise Pixelabgleich. Gleichzeitig ist die Sortierung selbst bei
> 41 % Markierungsquote brauchbar: `drop_word` wird vollständig gefunden, die
> strukturellen Fehler also fast immer.

#### Sichtprüfung: `report.html`

Die Zahl allein sagt nicht, ob eine Markierung **berechtigt** ist – dafür muss
man den Ausschnitt neben den beiden Lesarten sehen. `report.py` baut daraus eine
einzige HTML-Datei:

```
python -m scripts.poc_textverify --pages 14,119,122,214,711,813 \
    --threshold 0.05 --ink-weight 0 --trust-weight 0
python -m scripts.poc_textverify.report          # -> data/poc/textverify/report.html
```

Je Karte (Standard: nur die markierten Boxen, `--all` für alle):

- Ausschnitt der Box aus dem Originalscan, in der Boxfarbe gerahmt und auf
  Anzeigebreite skaliert – schmale Boxen dadurch vergrößert;
- **LLM-Text** (der zu prüfende), **Tesseract-Lesung** derselben Box,
  **Ground Truth**, sofern vorhanden;
- Einzelwerte des Prüfscores und die Alignment-Unterschiede als Liste;
- Hinweis `bekannt korrekt → Markierung = Fehlalarm`, wenn die Box zu den
  bestätigten GT-Boxen gehört – dort ist jede Markierung per Definition falsch;
- Link auf die ganze Seite (`overlay.png`) und zwei Urteilsknopfe
  (`berechtigt` / `Fehlalarm`), deren Zähler im Kopf mitläuft.

Die Urteile liegen im `localStorage` des Browsers, es wird also keine
Ergebnisdatei geschrieben. Ausschnitte liegen unter
`data/poc/textverify/report/crops/` und sind wie der Rest der Laufdaten
gitignored. Erste Auswahl: 6 repräsentative Scanseiten (14, 119, 122, 214,
711, 813), 93 Boxen, davon 77 markiert – sichtbar daran, dass die Mehrheit
Fehlalarme sind, also die gemessene Precision von 0,206 im Bild bestätigt.

### Phase 3 – Bildlicher Zeichenabgleich *(2–3 Tage, das eigentliche Risiko)*

Nur für Wörter, die in Phase 2 auffällig sind. Drei Varianten parallel, dann vergleichen:

| Variante | Idee | Erwarteter Aufwand |
|---|---|---|
| **A – Render-and-Compare** | Kandidatentext mit PIL rendern (Schriftgröße/Grundlinie aus Wortboxen schätzen), binarisieren, per Distanztransform mit Original abgleichen; Varianten für Verwirr-Zeichen erzeugen (`rn`↔`m`, `e`↔`c`, `l`↔`1`, `ä`↔`a`) und bewerten | mittel |
| **B – Dokumentinterne Zeichenvorlagen** | Gut erkannte Zeichen derselben Schreibmaschinenseite sammeln, pro Zeichen gemittelt/geclustert, unsichere Zeichen dagegen abgleichen | mittel–hoch |
| **C – Baseline** | zweite Tesseract-Lektüre mit anderem PSM bzw. `deu_latf`, Konfidenz-Vergleich | niedrig |

Ausgabe: pro auffälligem Wort beste Kandidatin + Score + Vergleichsbild (`…_cmp.png`).

**Abnahme / Go-No-Go**

- Variante A oder B erkennt ≥ 60 % der Phase-2-Fehler **zusätzlich** oder **korrigiert sie
  messbar**, oder
- Fehlalarmquote ≤ 20 %,
- Variante C als Referenz: wenn C alles allein schafft, sparen wir uns A/B.

#### Ergebnis der Abnahme: **nicht erfüllt** (Messung vom 04.10.2026)

**Lauf** (PoC-Stand-alone, kein Frontend, keine Pipeline, keine neuen LLM-Läufe):

```
python -m scripts.poc_textverify.phase3
# -> data/poc/textverify/phase3/phase3.json + data/poc/textverify/phase3.html
```

72 Seiten, 427 Fälle, davon 50 mit gepflanztem Fehler (Seed 7, Rate 0,1) →
1 156 Streitstellen, davon 544 ohne Streit (gleicher Wortlaut, anders getrennt),
120 Einheiten ohne eigenes Tesseract-Wort; 140 Boxen ohne jede Streitstelle.
Margin-Default 0,02 (F1-Bestpunkt), Phase-2-Baseline 0,05 / 0,0 / 0,0.

| Variante | TP | FP | FN | Prec. | Recall | F1 | Fehlalarm | Wort-R | korrigiert |
|---|---|---|---|---|---|---|---|---|---|
| Phase 2 | 36 | 139 | 14 | 0,206 | 0,720 | 0,320 | 79,4 % | – | – |
| A Raster | 29 | 79 | 21 | 0,269 | 0,580 | 0,367 | 73,2 % | 0,415 | 18 (36,0 %) |
| B Dokument | 29 | 66 | 21 | 0,305 | 0,580 | 0,400 | 69,5 % | 0,415 | 19 (38,0 %) |
| C Votum | 40 | 79 | 10 | 0,336 | 0,800 | 0,473 | 66,4 % | 0,774 | 35 (70,0 %) |

> **Zwei Ebenen, zwei Zahlen.** `korrigiert` in dieser Tabelle zählt **Boxen**
> (18 / 19 / 35 von 50 gepflanzten Fehlern) und ist die Zahl der Abnahme.
> Die Konsole druckt mit `Korr.E` dieselbe Größe auf **Einheitenebene** – bei C
> 41 statt 35, weil C in einer Box mehrere Streitstellen zugleich trifft. Für A
> und B fallen beide Zahlen zusammen (18 / 19).

| Abnahmekriterium | A | B | C (Referenz) |
|---|---|---|---|
| ≥ 60 % der Phase-2-Fehler zusätzlich bestätigt | 55,6 % (20/36) ✗ | 55,6 % (20/36) ✗ | 72,2 % (26/36) ✓ |
| ≥ 60 % messbar korrigiert | 36,0 % ✗ | 38,0 % ✗ | 70,0 % ✓ |
| Fehlalarmquote ≤ 20 % | 73,2 % ✗ | 69,5 % ✗ | 66,4 % ✗ |

> **Abnahme nicht erfüllt.** C erreicht beide Zahlen der ersten Route – aber mit
> zwei Dritteln Fehlalarmen. Genau darum ist die dritte Route („wenn C alles
> allein schafft, sparen wir uns A/B") **nicht** erfüllt: C spart uns A/B erst,
> wenn es auch praktikabel arbeitet, und 66 % Fehlalarme sind es nicht. Für A
> und B gilt dasselbe Bild wie in Phase 2: mehr Treffer pro Markierung, aber
> dieselbe Fehlalarmlast.
>
> **Nachtrag (22.10.2026, korrigiert 25.10.):** Die Fehlalarmquote in dieser
> Tabelle ist gemessen gegen einen Textlayer, der in einer 40er-Zufallsstichprobe
> in 11 von 40 Fällen selbst nicht dem Scan entsprach. Nachgerechnet liegt die
> Korrektur bei **58 – 69,5 %** statt 69,5 %, **nicht** bei 43 – 58 %: die
> Stichprobe-Sichtung hatte alle 11 abweichenden Etiketten als echte Funde
> gewertet, PP4 zeigt aber, dass die meisten davon falsch angeordnete Boxen
> waren und gar keinen Textbefund darstellen. Der Abstand zur Abnahmegrenze von
> 20 % bleibt also fast unverändert groß – der Grund wechselt nur von
> „gemessen gegen schlechte GT" zu „Boxen, die keine Zeilenboxen sind".
> Rechnung und Intervalle stehen unten bei Sichtung und PP4.

**Kein Margin rettet A/B.** Sweep über die gespeicherten Datensätze (Variante B):

| Margin | TP | FP | Fehlalarm | bestätigt | korrigiert |
|---|---|---|---|---|---|
| 0,02 | 29 | 66 | 69,5 % | 55,6 % | 38,0 % |
| 0,05 | 27 | 58 | 68,2 % | 52,8 % | 36,0 % |
| 0,10 | 21 | 46 | 68,7 % | 44,4 % | 30,0 % |
| 0,20 | 13 | 22 | 62,9 % | 33,3 % | 20,0 % |
| 0,50 | 9 | 14 | 60,9 % | 25,0 % | 14,0 % |
| 0,90 | 6 | 2 | 25,0 % | 16,7 % | 10,0 % |
| 0,92 | 4 | 1 | **20,0 %** | 11,1 % | 8,0 % |

Der beste Punkt ≤ 20 % findet `recommend` bei `--margin 0.92`
(Precision 0,800, Recall 0,080, F1 0,145, Wort-R 0,075, vier Korrekturen –
die Stellen darüber liegen bei 0 % Fehlalarm, finden aber nur noch 6 % der
Fehler). Route (ii) wäre damit *technisch* erfüllt – an einem Betriebspunkt,
an dem nur noch jeder zwölfte Fehler gefunden wird. Die Abnahme führen wir am
F1-Bestpunkt 0,02; sie gilt als **nicht erfüllt**, und der Sweep steht als
Beleg, dass zwischen beiden Lesarten kein brauchbarer Punkt liegt.

**Die zwei strukturellen Ursachen**

1. **Duplikate sind für A/B nicht entscheidbar.** 12 der 36 Phase-2-Markierungen
   sind `dup_word` (die Übersicht nennt zusätzlich 11 `drop_word`, 8
   `transpose`, 5 `substitute`). Bei einer EXTRA-Einheit hat nur die Kandidatin
   das Wort – A und B vergleichen Striche gegen eine zweite Lesung und können
   „steht dort kein Wort" nicht beweisen (`run_glyph` → Enthaltung, nur C
   stimmt ab). Deckel für A/B: 24/36 = 66,7 %; tatsächlich holen beide 20/36,
   davon 18 der 24 entscheidbaren (75 %).
2. **Kein Margin trennt Signal und Rauschen** – dieselbe Diagnose wie in
   Phase 2. Die 85 falschen Mismatch-Einheiten von B haben eine mediane
   Abweichung von Δ 0,09, 43 davon liegen ≤ 0,09; echte Treffer liegen in
   derselben Größenordnung (S303/B5828: Δ 0,014 und damit knapp daneben).
   Ein Unterschied von 0,02 ist keine Aussage über die Schrift.

**Die sechs verbleibenden entscheidbaren Fehler** (Variante B; die Zeilen dazu
stehen in `phase3.html`, die Vergleichsbilder unter `phase3/img/` als
`<seite>_<box>_<variante>_<einheitenindex>_cmp.png`):

| Seite/Box | Art | Streitstelle | Grund |
|---|---|---|---|
| S299/B5763 | substitute | `rotary` → `rotarv` | Enthaltung „keine vergleichbare Streitstelle" |
| S303/B5828 | transpose | `jahrgang` → `jahrgagn` | Δ 0,014, knapp unter der Margin 0,02 |
| S707/B11532 | substitute | `tüste` → `göstw` | Δ −0,045 – die Messung stimmt der falschen Lesart zu |
| S731/B11841 | drop_word | `zusammenkünfte` | Tesserat liest den Zeilenumbruch als `Zusammen-` + `künfte`; kein einziges Wort trägt das Token |
| S885/B13229 | drop_word | `prag` | Streitstelle am Boxrand → „Kandidatin deckt diesen Ausschnitt nicht ab" |
| S885/B13238 | transpose | `ausgeschideene` | Alignment bricht auf (`ausgeschiedene` → `b`, Länge 14 gegen 1); die eigentliche Tauschstelle wird zur EXTRA-Einheit und fällt damit unter Ursache 1 |

**Fehlalarm-Familien** (B: 66 Boxen mit 124 markierten Einheiten – 85 `mismatch`,
39 `missing`, 0 `extra`):

- **Tintenprobe bei `missing` (39 Einheiten, Δ 0,13–0,93).** Die Kandidatin
  kennt das Wort nicht, das Tesserat liest; die Prüffrage „steht dort überhaupt
  Text mit Schriftköpfen?" wird fast immer mit Ja beantwortet, obwohl es um
  ein anderes Wort geht – Tesserat-Lesefehler und Randabschnitte. Beispiele:
  S119/B1207 (10 Einheiten, u. a. `kererute`, `toraussiohtiicher`, Δ 0,16–0,78),
  S14/B17 (`42`, Δ 0,78), S29/B105726 (`etc`, Δ 0,93).
- **Verwechslbare Zeichen bei gleicher Länge (43 von 85 mit Δ ≤ 0,09).**
  S23/B88 `des` → `die` (Δ 0,084), S19/B59 `pro` → `pre` (Δ 0,026) und
  `n` → `u` (Δ 0,093), S19/B53 `tehlten` → `fehlten` (Δ 0,073): die
  Spaltenmessung entscheidet hier im Rauschen und stimmt dann für die
  Tesserat-Lesung, obwohl die Kandidatin die richtige ist.
- **ß/ss und Längenvarianten.** S23/B88 `grosser` → `großer` (Δ 0,151),
  `ausserordentlich` → `außerordentlich` (Δ 0,139), S14/B14 `postscheck` →
  `postcheck` (Δ 0,140): das Zellenraster wird aus der Zeichenzahl des
  Tesserat-Wortes gebaut; weicht die Kandidatin in der Länge ab, bekommt sie
  eine naive Teilung des Strichbereichs und verliert strukturell, nicht wegen
  der Schrift.

**Gemessen, nicht umgesetzt** – zwei naheliegende Regeln, beide mit derselben
Frage geprüft: was passiert mit den Kennzahlen, wenn wir sie anwenden? (Zählung
über alle markierten Einheiten, Margin 0,02.)

| Regel | Wirkung auf Einheiten (A / B) | Wirkung auf Boxen (B) |
|---|---|---|
| Verwirr-Variante gewinnt → Enthaltung | −42 / −25 Fehlalarme, −3 echte je Variante | Fehlalarm 69,5 → 67,1 %, bestätigt 55,6 → 52,8 % |
| Tintenprobe nur bei MATCH-Nachbarn beidseits | −43 Fehlalarme (A und B), −2 echte | Fehlalarm 69,5 → 69,0 %, bestätigt 55,6 → 47,2 % |
| beide zusammen | −85 / −68 Fehlalarme, −5 echte je Variante | Fehlalarm 69,5 → 64,8 %, bestätigt 55,6 → 44,4 % |

Die zweite Regel packt die Tintenprobe-Einheiten zielgenau an (43 der 140
falschen Einheiten von B), tötet dabei aber auch Boxen, in denen nur diese
Einheit stand – und verschiebt die Fehlalarmquote kaum, weil die verbleibenden
Fehlalarme aus anderen Familien kommen. Zusammen kosten beide Regeln über ein
Drittel der Bestätigung und bringen die Fehlalarmquote weiterhin nicht in die
Nähe von 20 %. Route (ii) bleibt auch damit unerreichbar, also bleiben sie
ungesetzt – die Zahlen stehen hier, damit die Entscheidung nicht neu
ausgehebelt werden muss.

**Was in Phase 3 repariert wurde** (Fähigkeiten, kein Regeltuning):

- **Tinten-Skalafix:** `words.json`-Konfidenzen stehen auf 0…1; `conf/100`
  hätte `delta` auf höchstens 0,01 gedrückt und die Tintenprobe still auf
  „nie" gestellt (`test_konfidenz_traegt_die_margin`).
- **Wortboxen mit mehreren Tokens:** `glyphmatch.token_span` schneidet den
  Bereich des streitigen Tokens aus der Wortbox (`E.JAHRGANG` → `jahrgang`,
  `RC.St.Moritz,` → `st`, `20.12.1998` → `12`), `word_for` darf solche Boxen
  liefern. Vorher blieb jede Streitstelle in geteilten Wörtern unentscheidbar:
  Einheiten ohne eigenes Tesseract-Wort 183 → 120, A/B von 24/27 auf 29 TP,
  Bestätigung 44,4 %/52,8 % → 55,6 %.
- **Überspring-Regeln** in `dispute_note`: „andere Segmentierung" (Mehr als
  ein Zeichen Unterschied ist Teil gegen Ganzes), „Kandidatin schreibt … in
  einem Wort mit", „Kandidatin kennt … an anderer Stelle", „Kandidatin deckt
  diesen Ausschnitt nicht ab" (Boxrand) und „Tesserat kennt das Wort in
  gleicher Zahl" – sie verhindern, dass Stellen bewertet werden, über die nie
  gestritten wurde. A/B enthält sich bei 161 Einheiten mit „keine
  vergleichbare Streitstelle" – nur 5 davon waren echte Fehler
  (S249/B5062, S283/B5552, S299/B5763, S299/B5772, S842/B12750), die Enthaltung
  trifft also überwiegend Rauschen.

#### Sichtprüfung: `phase3.html`

Zahlen sagen nicht, ob eine Markierung **berechtigt** ist – dafür braucht man
das Bild daneben. Der Report ist ein Index mit vier Tabellen:

```
python -m scripts.poc_textverify.phase3          # Report + Bilder
python -m scripts.poc_textverify.phase3 --no-images   # nur Zahlen
```

- **Kennzahlen** – TP/FP/FN, Precision, Recall, F1, Fehlalarm, Wort-R und
  Korrekturen je Variante gegen Phase 2;
- **Abnahme gegen Phase 2** – je Variante: gepflanzte Fehler, wie viele davon
  Phase 2 fand, wie viele die Variante nennt, Bestätigungsquote, geschlossene
  Lücken und Korrekturquote (das Urteil je Route druckt `print_summary` auf die
  Konsole);
- **Margin-Sweep** – jede geprüfte Margin mit denselben Kennzahlen;
- **Markierte Streitstellen** – alle Einheiten, die bei der eingestellten
  Margin ein Flag setzen, *auch die Fehlalarme* (die sind für die Beurteilung
  die interessanteren): Seite, Box, Art, Variante, Kandidatin, Tesserat,
  **Kontext** (die ganze Box aus der Kandidatin mit hervorgehobenem Wort),
  Gewinner, Δ, ob es ein Fehler oder ein Fehlalarm ist, und das Vergleichsbild.
  Das Bild zeigt einen **Ausschnitt mit Umgebung** – links der Druck, daneben
  die Lesart auf die Druckgeometrie gelegt (grün = Gewinner, rot = zu prüfende
  Lesart), der gemessene Bereich ist als Rahmen markiert. Der Grund ist hell,
  nicht negativ; Zeichen, für die es keine Vorlage gibt und die im Panel
  daher fehlen, stehen als Hinweis unter dem Panel.

  Warum diese drei Baustellen so gebaut sind (Rückmeldung aus der ersten
  Sichtprüfung): Wortboxen schneiden Schrift häufig ab („das *s* oder *w*
  ist links abgeschnitten") – ohne Nachbarschaft ist so eine Stelle nicht
  zu beurteilen; die Lesart-Masken kamen als Negativ („weiße Buchstaben auf
  schwarz") und bei fehlenden Stempeln leer („nur Teile vom Original ohne
  Buchstaben drüber") – beides ist an der Darstellung gelegt und an der
  Messung nicht beteiligt; und isolierte Wortfotos verleiten zu Fehlurteilen
  – deshalb steht die Fundstelle im Kontext der Box.

Erste Auswahl für die Sichtung: die sechs verbleibenden Fehler der Tabelle
oben sowie die drei Fehlalarm-Beispiele S119/B1207, S23/B88 und S14/B14.
Der Grund für jede Enthaltung steht je Einheit in `phase3/phase3.json` unter
`records[*].methods.<variante>.reason` (z. B. „Tesserat liest dieses Wort
nicht" für alle 166 EXTRA-Einheiten, „keine vergleichbare Streitstelle" für
161).

#### Erste Sichtprüfung: die Etiketten selbst sind angreifbar

Sechs markierte Stellen wurden am Papier geprüft – und in **fünf von sechs**
wich die Ground Truth (PDF-Textlayer) von dem ab, was gedruckt steht
(Rückmeldung vom 20.10.2026):

| Stelle | GT (Textlayer) | gedruckt | Urteil |
|---|---|---|---|
| S23/B88 – `großer` | `großer` | `grosser` | GT falsch → **echter Fund** |
| S23/B88 – `die` | `die` | `des` | GT falsch → **echter Fund** |
| S14/B14 – `postcheck` | `postcheck` | `Postscheck` | GT falsch → **echter Fund** |
| S29/B105726 – fehlt `etc` | kein `etc` | `etc.` vorhanden | GT unvollständig → **echter Fund** |
| S14/B17 – fehlt `42` | `312` | „3 1/2" | GT *und* Tesserat falsch |
| S14/B14 – `für` | `für` | `für` | GT richtig → **echter Fehlalarm** |

Der Textlayer schreibt `grosser` als `großer`, `Postscheck` als `postcheck`,
lässt ein `etc.` weg und liest „3 1/2" als `312`. Wo ein Plausibilitätsprüfer
auf Papier gegen den Textlayer geht, gewinnt das Papier – die Marke
„Fehlalarm" trifft dann die Variante zu Unrecht: sie hat eine Abweichung
gefunden, die real ist.

**Aber:** die sechs Stellen sind keine Zufallsstichprobe, sondern handverlesen.
Herausgezogen sind sie als Beispiele der Fehlalarm-Familien – daraus lässt
sich keine Quote ableiten, nur die Aussage, dass die Etiketten fehlbar sind
und die gemessene Fehlalarmquote deshalb eine **Obergrenze** ist, kein
Ist-Zustand. Die belastbare Zahl liefert die Zufallsstichprobe unten – wobei
sich deren Korrektur inzwischen selbst wieder teilweise zurückgenommen hat
(PP4: die meisten „falschen" Etiketten waren falsch angeordnete Boxen; die
Bandbreite steht dort bei **58 – 69,5 %** statt 69,5 %).

#### Stichproben-Bogen: `stichprobe.html`

Damit aus der Anekdote eine Zahl wird, zieht der Lauf eine Zufallsstichprobe
aus allen markierten Einheiten – mit fester Quelle, also nachrechenbar:

```
python -m scripts.poc_textverify.phase3 --sample 40 --sample-fp
# -> data/poc/textverify/stichprobe.html
```

- `--sample N` – wie viele Einheiten gezogen werden (`0` = alle markierten);
- `--sample-fp` – **nur** Boxen, die als sauber gelten (Label 0) – das ist die
  Menge, aus der die Fehlalarmquote stammt;
- `--sample-method A|B` – aus welcher Variante gezogen wird (Default B);
- `--sample-seed N` – die Zufallsquelle (Default 7).

Pro Zeile: Fundstelle, Art, Etikett („Fehlalarm (laut Etikett)"), **eine**
Kontextspalte mit der ganzen Box und dem zu beurteilenden Wort hervorgehoben
(die Kandidatin, sonst die Tesserat-Lesung), Kandidatin, Tesserat, GT, das
Vergleichsbild und drei Kästchen (stimmt / falsch / unklar). Eine Zaehlleiste am Kopf rechnet
mit: `falsch / (stimmt + falsch)` ist die **korrigierte Fehlalarmquote**,
`s` die Quote der Stellen, an denen der Textlayer vom Papier abweicht.
Nichts wird gespeichert und nichts gesendet – die Datei ist eine Helferdatei
wie die Vergleichsbilder.

Die GT-Spalte unterscheidet dabei, was sie weiß: bei `missing`-Einheiten ohne
gepflanzten Fehler ist `gt_token` im JSON die Tesserat-Lesung und **keine**
GT-Aussage (`gt_hint` schreibt dort „nicht in der GT"), bei EXTRA „auch in
der GT". Eine Marke, die als GT belegt gilt, ohne belegt zu sein, wäre im
Sichtprüfer die schlimmste denkbare Falle.

#### Ergebnis der Sichtung: 40/40 beurteilt (22.10.2026)

18 „stimmt", 11 „falsch", 11 „unklar". Die Zaehlleiste druckt daraus
**27,5 %** – das ist die Quote der beurteilt **falschen** Etiketten auf
Einheitenebene, gemessen gegen das Papier. Zwei Einschränkungen gehören
dazu, sonst wird die Zahl überlesen:

**1. Die Abnahme zählt Boxen, die Stichprobe zählt Einheiten.** Die 66
FP-Boxen von B enthalten 124 markierte label-0-Einheiten (Mittel 1,88 je
Box, Median 1, eine Box 10). Wo mehrere Einheiten einer Box markiert sind,
genügt ein echter Fund, um die ganze Box zum Treffer zu machen. Rechnet man
die Einheitenquote auf Boxenebene hoch (je Box mit `1 − (1 − p)^k`, soweit
die Einheiten unabhängig sind):

| Umrechnung | nur „falsch" (11/40) | „falsch + unklar" (22/40) |
|---|---|---|
| Einheitenquote (gemessen) | 27,5 % | 55,0 % |
| Wilson 95 %-Intervall | 16,1 – 42,8 % | 39,8 – 69,3 % |
| **Boxenquote** (umgerechnet) | **58,0 %** [50,4 – 62,9] | **43,3 %** [33,1 – 52,0] |

Die Unabhängigkeit innerhalb der Box ist eine Annahme, keine Messung – echte
Textlayer-Fehler häufen sich pro Seite (dort, wo die Setzerei schwächelt),
also ist die wahre Boxenquote **eher noch niedriger** als 58 %. Das
Intervall steht als Korrektur für n = 40; eine engere Aussage bräuchte mehr
beurteilte Stellen.

> **Stand 25.10.:** Beide Spalten setzten voraus, dass die Etiketten „falsch"
> bzw. „falsch + unklar" echte Funde sind. PP4 zeigt, dass die meisten davon
> falsch angeordneten Boxen sind – damit ist `p` kleiner als 11/40 und die
> **linke Spalte (58,0 %) ist der einzige noch erreichbare Wert**; die rechte
> entfällt. Die Rechnung oben bleibt gültig, nur ihr Anwendungsfall nicht.

**2. Die 11 „unklar" sind eine Aussage über die Methode, nicht über das
Papier.** In 27,5 % der gezogenen Stellen konnte der Prüfer am Bild nicht
entscheiden – bei einer Menge, die ohnehin als sauber galt. Ob das an der
Bildqualität, an der Boxgeometrie oder am Textlayer selbst liegt, sagt die
Stichprobe nicht; die Entscheidung fiel an der Kontextspalte.

**Konsequenz für die Abnahme.** Unter der Annahme, dass alle 11 Etiketten
„falsch" echte Funde sind, läge die Fehlalarmquote von B bei 43 – 58 % statt
69,5 %; die Marke „Fehlalarm" träfe B dann bei einem großen Teil der Fälle zu
Unrecht. Auch diese korrigierte Quote läge weit über der Abnahmegrenze von
20 %: **Route (ii) bleibt verfehlt**, der Abstand schrumpfte von „um das
Vierfache" auf „um das Doppel- bis Zweieinhalbfache".

> **Vorbehalt (PP4, 25.10.2026):** Die Annahme hielt der Nachprüfung nicht
> stand – die meisten der 11 waren falsch angeordnete Boxen und damit **keine**
> Funde. Die Bandbreite steht deshalb bei **58 – 69,5 %**, nicht bei 43 – 58 %;
> Einzelheiten und Rechnung im nächsten Abschnitt.

Route (i) (55,6 % Bestätigung, 38,0 % Korrekturen) ist von der GT-Schwäche
kaum betroffen, weil gepflanzte Fehler definitionsgemäß eine echte Abweichung
zur GT sind. Der Bericht nennt die Spalte deshalb **„Etikett"** statt
„Wahrheit" – sie beschreibt, was die GT behauptet, nicht, was gedruckt steht.

#### PP4: die Störquelle sind die Boxen, nicht die Ground Truth *(25.10.2026)*

Rückmeldung zur Sichtung: die Vergleichsbilder allein überzeugen nicht. Die
meisten Boxen mit falscher Ground Truth waren **falsch angeordnet** – Beispiel
ein Artefakt der Nachbarseite am Seitenrand –, die Stelle war für die
Textprüfung also irrelevant. Nachgemessen an den 66 FP- und 29 TP-Boxen von B
(margin 0,02; `bbox_pixel` ist ein 0–1000-Raster, alle Angaben in Promille):

| Befund | FP (66 Boxen) | TP (29 Boxen) |
|---|---|---|
| nächster Seitenrand ≤ 80 ‰ | 47 (71 %) | 11 (38 %) |
| Boxbreite Median | 812 ‰ | 765 ‰ |
| Boxhöhe Median | **60 ‰** (≈ 2 Zeilen) | **31 ‰** (≈ 1 Zeile) |

Zwei Befunde tragen die Aussage:

- **Seite 119 allein liefert 7 FP-Boxen mit 33 Einheiten** – rund ein Viertel
  aller 124 markierten label-0-Einheiten – und **keinen einzigen Treffer**.
  Alle sieben laufen von x ≈ 92 ‰ bis x ≈ 950 ‰, also über die **volle
  Satzbreite quer durch den Spaltensteg**, zwischen 30 und 75 ‰ hoch (ein bis
  zweieinhalb Zeilen). Ihre Wörter sind „kererute", „jonluss",
  „toraussiohtiicher". Ihre Ground Truth ist nicht *falsch*, sie ist **nicht
  definiert**: für eine Box, die zwei Spalten und zwei Zeilen überspannt,
  sagt der Textlayer dieser Seite schlicht nichts aus.
- **Die Höhe trennt stärker als Rand oder Breite.** Einzelne Filter, jeweils
  „die Box wird nicht mehr markiert, wenn …":

  | Filter | FP übrig | TP übrig | Fehlalarm |
  |---|---|---|---|
  | Randabstand ≥ 80 ‰ | 19 | 18 | 51,4 % |
  | Höhe ≤ 40 ‰ | 19 | 20 | 48,7 % |
  | Höhe ≤ 50 ‰ **und** Rand ≥ 80 ‰ | 10 | 13 | 43,5 % |

**Damit kippt das Ergebnis der Sichtung – nach oben.** Die 43 – 58 % beruhten
darauf, alle 11 Etiketten „falsch" als echte Funde zu zählen (deshalb `p` =
11/40). Wenn die meisten davon falsch angeordnete Boxen sind, sind sie **keine**
Funde, und die korrigierte Quote rückt zur Messung zurück:

| echte Textbefunde unter den 11 Etiketten (r) | 0 | 3 | 5 | 8 | 11 |
|---|---|---|---|---|---|
| korrigierte Fehlalarmquote (Boxenebene) | 69,5 % | 66,5 % | 64,4 % | 61,3 % | 58,0 % |

„Die meisten von 11 sind irrelevant" heißt `r ≤ 5`, also **mindestens 64,4 %**.
Die 43 %-Variante (alle „falsch" **und** alle „unklar" als Funde) ist damit
ungenutzt geworden. Die ehrliche Bandbreite über alle Lesarten ist jetzt
**58 – 69,5 %**: der Zuschlag der fehlbaren Ground Truth beträgt damit höchstens
elf Punkte, nicht sechsundzwanzig. **Der Fehlalarm ist echt, nicht gemessen
gegen ein schlechtes Etikett.**

Zwei Vorbehalte zu den Filterzeilen: erstens sind sie **nachgeschaut**, nicht
vorausgesagt – ausgerechnet an denselben 95 Boxen, die sie bewerten, und jede
Zahl braucht eine Bestätigung an frischen Daten. Zweitens nimmt der beste
Filter 56 der 66 FP aus der Bewertung und mit ihnen **16 der 29 TP**: die
gepflanzten Fehler sitzen sehr häufig in genau denselben unplausiblen Boxen.
Als Rezept ist das nichts. Als Diagnose ist es viel: **der Fehlalarm-Anteil
sitzt überwiegend in Boxen, die keine Zeilenboxen sind** – und genau das ist
obenstream zu beheben (Boxplausibilität vor dem Textabgleich), nicht an der
Schwelle des Prüfscores.

### Phase 4 – Overlay & Lesbarkeit *(1–2 Tage)*

**Aufgaben**

- [ ] `overlay.png`: Original + Wortboxen eingefärbt nach Score (grün/gelb/rot) +
      Korrekturvorschläge als Label – *teilweise da:* `overlay.py` kennzeichnet
      auffällige Boxen magenta gegen blaue Normbox und färbt Wortrahmen nach
      Tesseract-Konfidenz; die Dreiteilung nach Score und eigene
      Korrekturvorschläge fehlen noch
- [x] `enhanced.png`: CLAHE + Otsu-Binarisierung der Originalseite → Originaltext deutlich
      besser lesbar, drei Panels nebeneinander – **erledigt**, siehe unten (`enhance.py`)
- [x] `clean_text.html`: statatische Einzeldatei mit positionsgenauem, kontrastreichem Text
      (Wort für Wort an `words.json`-Koordinaten) – **kein Produkt-Frontend**, nur zum
      Nachschlagen im Browser – *erledigt als Vorschau, siehe unten*
- [ ] optional: PDF mit echtem Textlayer via `reportlab` (bereits Dependency)

**Abnahme:** Auf einer Seite finden wir eine bewusst eingebaute Fehlstelle in < 30 Sekunden
über Overlay + Enhance. – **Nicht erfüllbar wie formuliert.** Die Fehlstelle existiert
nirgends sichtbar: `calibrate.build_cases` erzeugt sie mit `plant_with_fallback` in der
Kandidatin **im Speicher**, nur damit Score und Etikett berechnet werden können. Weder
`words.json` noch `overlay.png` tragen sie – nachgeprüft für Seite 14: alle 17 Boxen mit
GT haben `text == gt_text`. Beide Bilder liegen je Seite nebeneinander, die Voraussetzung
ist also erfüllt, aber es gibt nichts einzufinden. Das Kriterium wurde deshalb umformuliert
und am 26.10. in PP5 beantwortet, siehe Abschnitt „PP5" unten.

#### Lesbarkeit: `enhanced.png`

`enhance.py` schreibt je Seite ein Bild mit drei Panels **nebeneinander**, ohne die
Geometrie zu verändern – sonst passt es nicht mehr zum `overlay.png` daneben:

| Panel | Inhalt |
|---|---|
| Original | das Seitenbild unverändert, zum Gegenprüfen |
| CLAHE | lokale Kontrastverstärkung (cv2, `clipLimit=2.0`, 8×8-Kacheln) |
| Otsu | Hart-Schwarzweiß über die Otsu-Schwelle des Histogramms |

```
python -m scripts.poc_textverify.enhance --pages 14,119   # einzelne Seiten
python -m scripts.poc_textverify.enhance --all            # alle mit page.jpg/words.json
#  -> data/poc/textverify/<seite>/enhanced.png
```

Die Otsu-Schwelle wird aus dem Histogramm gerechnet (256 Schritte, reines Python),
damit das Ergebnis nicht davon abhängt, ob OpenCV installiert ist; ohne cv2 fällt
CLAHE auf `ImageOps.autocontrast` zurück **und sagt das im Panel auch**. Geprüft in
`tests/test_poc/test_enhance.py` (13 Tests): Panelmaße, unverändertes Original,
hart binäres Otsu-Panel, CLI samt ehrlichem Überspringen fehlender Seiten.

#### Textschicht auf dem Scan: `clean_text.html`

Die Frage, die vor jeder Messung zu beantworten ist: **sieht das gesetzte Original auf dem
Scan so aus, als gehörte es dahin?** Schriftart, Schriftgrad und Satzspiegel lassen sich
nicht sinnvoll als Zahl fassen, aber sie lassen sich zeigen. `clean_text.py` legt dazu den
LLM-Boxtext Wort für Wort auf die Tesseract-Wortboxen der Seite und das Original darunter:

```
python -m scripts.poc_textverify.clean_text --pages 14,119,122,214,711,813
#  -> data/poc/textverify/clean_text.html (Einstiegsseite)
#  -> data/poc/textverify/<seite>/clean_text.html + <seite>/page.jpg
```

- **Position und Größe kommen aus dem Scan, nicht aus der Schrift:** pro Wortbox wird der
  Bereich der dunklen Pixel gemessen (`ink_rect()`, gegen Staub abgesichert) und die
  gesetzte Schrift exakt auf diese Strichhöhe und -mitte gerechnet. Bei 200 dpi trifft das
  gemessene Overlay die gedruckten Striche innerhalb von 1–3 px (gemessen an mehreren
  Wörtern der Seite 14).
- **Laufweite statt Streckung:** Schriftart und Satzspiegel weichen voneinander ab, deshalb
  gibt es drei Ansichten: *angleichen* verteilt den Längenunterschied auf die
  Buchstabenabstände (Form bleibt, Breite stimmt), *strecken* zieht die Zeichen auf die
  Strichbreite, *natürlich* zeigt den ungefilterten Unterschied – je schlechter die drei
  zusammenpassen, desto mehr weicht die Schrift ab.
- **Regler:** Textquelle (LLM / Tesseract / LLM mit markierten Abweichungen), Schriftart,
  Schriftgrad (Skalierung relativ zur Strichhöhe), Laufweite, Scan-Deckkraft bis zum
  Ausblenden (reine Textschicht lesbar), BBox-Konturen, weißer Grund.
- **Zuordnung:** die Leerraum-Wörter des LLM-Textes werden gegen die Tesseract-Wörter der
  Box über normalisierte Schlüssel aligniert (Groß/Klein und Satzzeichen zählen nicht).
  Rot unterstrichen heißt „LLM weicht ab“, rot strichpunktiert „hierfür gibt es keine
  LLM-Lesung“, pink strichpunktiert ein Kasten, dessen LLM-Wort auf keine Wortbox passte –
  ohne diese Fallbacks wäre der Rest der Seite schlicht unsichtbar. Die Kopfzeile zählt
  mit, wie viele Wörter überhaupt eine Lesung haben (Seite 14: 481 von 513).

Erste Auswahl wie bei `report.html`: die sechs repräsentativen Scanseiten 14, 119, 122,
214, 711, 813. `page.jpg` und die HTML-Dateien sind wie der Rest der Laufdaten gitignored
und mit einem Lauf von `clean_text.py` reproduzierbar. Zwei Dinge fallen dabei auf, die für
Phase 3 interessant sind:

1. Die Schriftmaße treffen sich fast: Breite je Zeichen relativ zur Strichhöhe misst das
   Original (280 Wörter der Seite 14, bei denen beide Lesarten identisch sind) mit **0,804**,
   `Courier New` mit **0,876** – rund 9 % Unterschied. Genau deshalb lohnt sich der Regler
   *Laufweite*: er verteilt diese 9 % auf die Abstände, ohne die Zeichenform anzufassen,
   und die Schrift liegt dann Zeichen für Zeichen auf dem Scan. Ohne Anpassung bleibt der
   Unterschied als sichtbare Verschiebung stehen – das ist die ehrliche Antwort auf
   „passt das Spacing“.
2. Jeder rot unterstrichene Strich ist ein Wort, das Tesseract und LLM unterschiedlich
   lesen – dieselbe Fehlerklasse, die Phase 2 finden soll (deren Schwellwert dort eine
   Markierungsquote von 41 % ergab). Gemessen: rund **8 %** der Wörter auf Seite 14 und
   **36 %** auf der dichten Listenseite 711.

### Phase 5 – Auswertung & Entscheidung *(½–1 Tag)*

| Metrik | Frage | Stand *(26.10.2026)* |
|---|---|---|
| Wortfehlerrate vorher / nachher Phase 3 | Bringt die Nachprüfung echten Zugewinn? | **nicht direkt messbar** – es gibt keine beschriebene Fehlerliste vorher/nachher. Als Surrogat: 9 von 24 beurteilten Markierungen sind echte Textbefunde (37,5 %), 8 echte Fehlalarme, 1 unklar |
| Precision/Recall der Fehlererkennung (Phase 2) | Lohnt sich die Nachprüfung grundsätzlich? | 0,206 / 0,720 gegen das Ziel 0,60 / 0,70 → **Abnahme nicht erfüllt**; nach dem Gutachten Fehlalarmquote **43 %** statt 69,5 %, also Precision rund 57 % (Bandbreite 45 – 70 %) – besser, aber immer noch weit vom Ziel |
| Anteil „nur Encoding“-Fehler | (geklärt – kein Faktor mehr, siehe Abschnitt 2) | – |
| Laufzeit je BBox / je Seite | Skaliert es auf 3.769 Seiten? | **1,2 s je Seite** (63 Seiten in 75,3 s) → rund 75 Minuten für 3 769 Seiten, einfach gerechnet und ohne Parallelisierung |
| Manuelle Sichtung: Overlay korrekt positioniert? | Ist die Darstellung brauchbar? | **PP5 beantwortet:** Kästen größtenteils passend, die Magenta-Markierung mit 12 von 18 auf Seite 14 viel zu dicht, `enhanced.png` nicht hilfreich – siehe Abschnitt „PP5“ unten |

Ergebnis: **Go / No-Go / Modell-Tausch** als einseitige Entscheidungsvorlage →
`docs/entscheidungsvorlage_textverifikation.md`.

#### Zwischenstand zur Entscheidung *(Rückmeldung 25.10.2026)*

**Go mit Auflagen – die Richtung trägt, aber zwei Bedingungen müssen zuerst
erfüllt sein.**

**1. Die Wortpositionierung für sich genommen ist sinnvoll.** Das ist die
Grundentscheidung, und sie fällt aus: liegen die Wörter richtig auf dem Scan,
ist die Positions-Erkennung brauchbar. Der Mehrwert entsteht im nächsten
Schritt, nicht mehr in der Erkennungstechnik – sondern beim **Matching von
Schriftart und Schriftgröße**. Die Basis dafür steht: `clean_text.py` misst
je Wortbox die tatsächliche Strichhöhe und sagt für die Seite 14 (280 Wörter,
beide Lesarten identisch) eine Zeichenbreite von **0,804** Strichhöhen für das
Original gegen **0,876** für `Courier New` – rund 9 % zu breit, über die
Laufweite verteilt ist der Unterschied sichtbar weg. Offen ist, wodurch die
Schriftart und der Schriftgrad automatisch bestimmt werden (Familie aus den
Glyphenformen, Grad aus der gemessenen Strichhöhe relativ zum Satzspiegel).

**2. Bedingung: Datenbank und Abfragen.** Wortidentifikation heißt „wo steht
dieses Wort" – und diese Antwort muss aus der DB kommen, nicht aus einem JSON,
das der Browser filtert. Wir hatten früher genau das; gefunden ist es an
diesen Stellen:

| Stelle | Fund |
|---|---|
| `V16Units.vue:21-25` | `fetchDocuments({limit: 500})`, danach **ein Request je Dokument** (`/api/documents/{id}/units`) – bis zu 501 Aufrufe, alles in den Speicher, danach clientseitig `units.filter()` (Zeile 43) |
| `V15Documents.vue:32` | `limit: 500`, Textfilter clientseitig (Zeile 38); zusätzlich `/api/pages/document/{docId}` je Dokument (Zeile 73) |
| `useApi.js:127-134` | `getStories` schickt `epoch`/`q`, aber `GET /api/stories` kennt nur `published`/`featured` und liefert `q...all()` (`api/stories.py:105-118`) – **der Filter greift serverseitig nie**; in der Mock-Variante filtert der Browser (Zeile 131) |
| `GET /api/erschliessung-overview/entities` | `q.all()` ohne `limit` (`api/erschliessung_overview.py:61-89`) – gibt alle Zeilen zurück |
| `GET /api/v1/persons` | ohne `limit`/`offset`, aggregiert über alle public Units (`api/v1.py:337-348`) |

Die Paginierung ist auf der Serverseite **vorhanden** – `/api/documents/summary`
(`skip`/`limit`), `/api/documents/` (`skip`/`limit`, Standard 100),
`/api/v1/documents` (`limit`/`offset`, Standard 50) – das Frontend holt sie
sich nur nicht und umgeht sie mit `limit: 500`. `stores/admin.js` zeigt die
richtige Fassung (`params.limit` wird durchgereicht); die Views sind der Teil,
der abgeschaltet gehört. Bevor Wortabfragen dazukommen, braucht es:

- serverseitige Filterung mit `WHERE` auf indizierten Spalten statt
  `Array.filter()` im Browser,
- einen begrenzten, paginierten Listen-Endpunkt je Ansicht,
- einen Tabellenzugriff für „Wort suchen" über einen **Index auf dem
  normalisierten Token** (plus Seite/BBox-Spalten), nicht über einen Dump der
  Texttabelle.

**3. Offen bleibt die Fehlalarmquote.** Sie liegt nach PP4 bei **58 – 69,5 %**
statt der gemessenen 69,5 % – also nahezu unverändert weit über 20 %. Die
Störquelle sind Boxen, die keine Zeilenboxen sind; die Behebung gehört vor den
Textabgleich (Boxplausibilität), nicht an die Score-Schwelle. Ohne diesen
Schritt liefert die Prüfung so viele unbrauchbare Markierungen, dass der
Mehrwert in der Sichtung untergeht.

> **Stand 26.10.:** durch das Gutachten unten beantwortet – die Bandbreite
> 58 – 69,5 % war zu pessimistisch. Ein Drittel der Fehlalarm-Boxen ist ein
> echter Fund, die korrigierte Quote liegt bei **ca. 43 %** (Bandbreite
> 30 – 55 %). Der vorgeschlagene Geometriefilter dagegen ist im Blindtest
> gescheitert und wird nicht gebaut; die Störquelle „keine Zeilenbox" bleibt
> mit einem Viertel der Markierungen bestehen, ist aber über die Koordinaten
> nicht zu fangen.

Damit sind alle drei Punkte oben beantwortet: die Boxplausibilität durch das
Gutachten vom 26.10., PP5 am selben Tag (Abschnitt unten), Auflage 2 (Datenbank
und Abfragen) ist die einzige, die noch Arbeit ist. Die Entscheidungsvorlage
steht in `docs/entscheidungsvorlage_textverifikation.md`.

#### Gutachten: „sitzt die Box auf ihrem Text?" *(Werkzeug zu Punkt 3, 25.10.)*

Punkt 3 ist bisher **beobachtet**, nicht gemessen: die Regel „Höhe ≤ 50 ‰ und
Rand ≥ 80 ‰" entstand, nachdem dieselben Boxen angesehen worden sind, auf die
sie angewendet werden soll – ein Filter, der an seinem eigenen Beleg optimiert
wurde, belegt nichts. Deshalb steht vor der Umsetzung ein Bogen, der die Frage
**ohne** diese Regel beantwortet:

```bash
$env:PYTHONPATH = <Projektwurzel>
venv\Scripts\python -m scripts.poc_textverify.gutachten
# -> data/poc/textverify/gutachten.html
# -> data/poc/textverify/gutachten/<seite>_<box>_uebersicht.png
```

- **36 Zeilen, pro Box gezogen** (nicht pro Einheit – dieselbe Box dreimal zu
  beurteilen kostet Zeit und sagt nichts Neues): 24 saubere Boxen (Etikett 0)
  und 12 Fundboxen (Etikett 1), Quelle 23. Die 27 Boxen der ersten Stichprobe
  (Quelle 7, 40 Einheiten) sind ausgeschlossen – 0 Boxen Überschneidung, alles
  ist neu.
- **Zwei Urteile je Zeile.** *Box* (alle Zeilen): liegt die Umrandung auf dem
  Text, umfasst sie genau eine Zeile, bleibt sie im Satzspiegel? *GT* (nur
  Etikett 0, wie in der ersten Stichprobe): stimmt die als sauber geltende
  Ground Truth mit dem Scan überein? Wo beide vorliegen, entsteht die Zahl, die
  für die Abnahme fehlt: **GT „falsch" + Box „sitzt" = echter Fund**, GT
  „falsch" + Box „falsch angeordnet" = kein Fund. Das legt `r` fest und damit
  die korrigierte Fehlalarmquote (58 – 69,5 %).
- **Blind.** Weder die gemessenen Boxwerte noch das Ergebnis des
  Geometriefilters stehen im Bogen; die Urteile sollen unabhängig von der Regel
  zustande kommen, erst danach werden sie dagegen gerechnet.
- **Pro Zeile zwei Bilder:** die Seitenansicht mit roter Box (440 px, Rahmen aus
  `bbox_px_page` – geprüft: alle 36 Rahmen innerhalb von 2 px auf dem
  erwarteten Platz) und der Vergleichsbild-Ausschnitt, dazu der Kontext mit
  markiertem Wort.
- **Auswertung:** die Zaehlleiste rechnet beide Urteile und das Kreuz mit; der
  Knopf „Ergebnis in die Zwischenablage kopieren (JSON)" legt die Einzelurteile
  ab, damit je Zeile gegen die Regel gerechnet werden kann. Gespeichert und
  gesendet wird nichts.

Gezogen wird `scripts/poc_textverify/gutachten.py` (`--fp`, `--tp`, `--seed`,
`--method`, `--margin` bestimmen die Stichprobe, `--pages`/`--bilder`/`--out`
die Pfade). Tests: `tests/test_poc/test_gutachten.py` (16 Tests) – Auswahl,
Ausschluss der ersten Stichprobe, Bildmaße, beide Urteilsspalten, Blindheit
und die CLI.

#### Ergebnis des Gutachtens *(26.10.2026)*

36 von 36 Zeilen beurteilt, Einzelurteile als JSON übernommen. Zwei Fragen,
zwei Antworten – und die Antwort auf die erste schlägt die Regel um, die
zuvor im Raum stand.

**1. Die Box sitzt – auch bei den als Fehlalarm geltenden.**

| Stichprobe | Box sitzt | Box falsch angeordnet | unklar |
|---|---|---|---|
| 24 Boxen ohne gepflanzten Fehler (Etikett 0) | **17** (70,8 %) | **6** (25,0 %) | 1 |
| 12 Boxen mit gepflanztem Fehler (Etikett 1) | 11 (91,7 %) | 1 | – |
| Summe | 28 | 7 | 1 |

Die aus PP4 übernommene Vermutung, **die meisten** Fehlalarm-Boxen seien falsch
angeordnet, hält der Blindsight nicht stand: sieben Zehntel sitzen auf ihrem
Text. Falsch angeordnet ist jede vierte – ein Anteil, der sich lohnt, aber die
Menge nicht erklärt.

**2. Die Geometrieregeln wird verworfen.** Getestet wurde genau die aus PP4
nachgeschobene Regel „Höhe ≤ 50 ‰ **und** Rand ≥ 80 ‰ → behalten", ohne dass
sie im Bogen stand:

| | Regel behält | Regel verwirft |
|---|---|---|
| 7 als falsch angeordnet beurteilt | 1 | **6** (86 % erkannt) |
| 28 als sitzend beurteilt | 6 | **22** (79 % verworfen) |
| 9 echte Funde darunter | 1 | **8** (89 % verworfen) |

Die Erkennungsquote ist gut, der Preis nicht: die Regel würde nahezu das ganze
Material mitreißen, auch die Funde, die sie eigentlich schützen soll. Beide
Schwellen treffen die Sache nicht – gute Boxen haben Randabstände von 1 ‰ bis
198 ‰ und Höhen von 13 ‰ bis 339 ‰, die sechs falschen liegen mit 1 – 80 ‰
und 28 – 195 ‰ mitten darin. **Boxplausibilität ist keine Frage der
Koordinaten**, sondern davon, ob in dem Kasten wirklich eine Zeile Text steht
(Pixelprofil der Zeile) – und sie betrifft ohnehin nur ein Viertel der
Markierungen. Die Regel wird nicht umgesetzt.

**3. Der GT-Befund senkt die Fehlalarmquote.** Kreuztabelle der 24
Fehlalarm-Boxen (Etikett 0):

| | GT stimmt | GT falsch | unklar |
|---|---|---|---|
| Box sitzt | **8** echte Fehlalarme | **9** echte Funde | – |
| Box falsch angeordnet | 5 | 1 | – |
| unklar | – | – | 1 |

Extrapoliert auf die 66 als Fehlalarm gezählten Boxen ergibt das:

| Kategorie | Zeilen | Anteil | × 66 Boxen |
|---|---|---|---|
| Box falsch angeordnet | 6 | 25,0 % | 16,5 |
| Box sitzt, GT falsch → **echter Fund** | 9 | 37,5 % | 24,8 |
| Box sitzt, GT stimmt → **echter Fehlalarm** | 8 | 33,3 % | 22,0 |
| unklar | 1 | 4,2 % | 2,8 |

Und damit die Zahl, um es in Punkt 3 des Zwischenstands ging (Formel wie
bisher: Fehlalarm = (66 − r) / 95 über die 95 markierten Boxen):

| Annahme | r | Fehlalarm |
|---|---|---|
| wie gemessen, nichts korrigiert | 0 | **69,5 %** |
| GT-Befund als echter Fund gewertet | ≈ 25 | **43,4 %** |
| dazu die falsch angeordneten ausschließen | ≈ 25 + 14 | **≈ 29 %** |

Der Fehlerbalken bleibt breit: 9 von 24 sind 37,5 % ± 18 Prozentpunkte, für
`r` heißt das 14 – 38 Boxen und für die Quote **ca. 30 – 55 %**. Die frühere
Bandbreite 58 – 69,5 % (aus der ersten Stichprobe, `r ≤ 11`) gilt damit als
überholt; nach unten geht sie, nicht nach oben.

**4. Großschreibung – beobachtet, gemessen, aber nicht der Treiber.** Die
Sichtung meldete: „Grundsätzlich ist die Großschreibung falsch – oft passen
die ersten Buchstaben nicht, weil sie groß geschrieben sind oder ‚DEN‘ wird als
‚den‘ erkannt; in Überschriften gibt es gesperrt Großgeschriebenes oder
Kapitälchen." Nachgemessen:

- **Wortebene:** 16 der 95 markierten Boxen (17 %) enthalten mindestens ein
  Wortpaar, das sich nur in der Schreibung unterscheidet – überwiegend
  Zeilenanfänge (`Danke`/`danke`, `Die`/`die`, `Anzahl`/`anzahl`,
  `Salzburg`/`salzburg`), dazu eine Box nur mit ß/SS
  (`große`/`grosse`, `außerordentlich`/`ausserordentlich`).
- **Streitstelle selbst:** nur 3 von 162 markierten Einheiten (1,9 %)
  unterscheiden sich allein in der Schreibung. Groß/Klein-Normalisierung ist
  also billig und räumt rund zwei Prozent der Markierungen weg – sie dreht
  aber nichts am Bild.
- **Die GT ist nicht die Quelle:** in 95 von 95 markierten Boxen stimmt der
  LLM-Text mit dem GT-Text zeichengleich überein. Korpusweit (1304 Boxen)
  gibt es genau zwei Fälle, in denen beide allein in der Schreibung
  auseinanderfallen – beide sind Überschriften, die der LLM in Versalien
  setzt, während die GT Titelschreibung trägt (`FRIEDRICH SALZBURG …` gegen
  `Friedrich Salzburg …`, Seiten 1229/1326).
- **Konsequenz:** Groß/Klein gehört in den Textabgleich als Normalisierung
  (billig), und gesperrte Versalien bzw. Kapitälchen in Überschriften gehören
  als eigene Schriftklasse in die Schrift-Matching-Arbeit – nicht in den
  Fehlalarm-Kreislauf.

**5. Konsequenz.** Kein Geometriefilter. Was bleibt, ist (a) die
Groß/Klein-Normalisierung als kleine Korrektur, (b) der inhaltliche
Zeilen-Test als eigene Prüfung, falls er sich überhaupt lohnt (ein Viertel der
Markierungen), und (c) die Erkenntnis, dass rund ein Drittel der „Fehlalarme"
echte Funde sind: die Quote liegt bei etwa 43 % statt 69,5 %, sobald die
Etiketten ehrlich umgebucht werden.

#### PP5 – Sichtung der Darstellung *(26.10.2026)*

Der 30-Sekunden-Test aus Phase 4 ist wie formuliert nicht durchführbar (siehe
oben: die einzubauende Fehlstelle ist nirgends sichtbar). Ersetzt durch drei
Fragen an `data/poc/textverify/14/overlay.png` und `14/enhanced.png`, nebeneinander
geöffnet, ohne dass Messwerte oder Filterurteile im Spiel waren:

| Frage | Ergebnis |
|---|---|
| Sitzen die farbigen Kästen auf dem gedruckten Text? | **Größtenteils ja, mit Ausnahmen** – die Geometrie trägt, zweite Bestätigung nach dem Gutachten (28 von 36 Boxen „sitzt") |
| Ist die Magenta-Markierung ein brauchbarer Hinweis für Fehler suchende? | **Nein, viel zu viele** – auf Seite 14 sind 12 der 18 Boxen markiert (67 %), laufweit 41 % bei Schwelle 0,05. Fast alles ist „auffällig"; ein Finder ist das nicht |
| Hilft `enhanced.png` (Original / CLAHE / Otsu) beim Lesen? | **Nein** – kein Zugewinn gegenüber dem Original |

**Was das heißt.** Die Positionierung ist gut genug – Punkt 1 des Zwischenstands
hat damit zwei Belege. Die *Hervorhebung* dagegen hat keine Aussagekraft: 41 %
Markierungsquote ist eine Schwellenentscheidung, kein Hinweis, und genau der
Punkt „zu viele Fehlalarme" ist derselbe, den das Gutachten auf 43 % gebracht
hat. `enhanced.png` gehört aus dem Sichtungsweg gestrichen – es wurde gebaut,
weil „Lesbarkeit" in Phase 4 als Aufgabe stand; gemessen hat es nichts.

Damit ist die Phase-5-Tabelle vollständig und die Entscheidungsvorlage steht:
`docs/entscheidungsvorlage_textverifikation.md`.

---

## 5. Reihenfolge & Risiko

```
Phase 0 ──► Phase 1 ──► Phase 2 ──┬──► Phase 3 ──► Phase 4 ──► Phase 5
                                  │
                                  └── wenn Score schon reicht: direkt 4
                                        Go/No-Go #1: finden wir Fehler überhaupt?
                                  Go/No-Go #2: bringt Pixelabgleich Zusatzwert?
```

- **Phasen 0–2 sind risikoarm** und liefern allein schon einen brauchbaren Prüfmechanismus.
- **Phase 3 ist der eigentliche Wagnis** – deshalb eigene Phase mit klaren
  Abnahmekriterien und günstiger Baseline C.
- **Empfehlung:** Vor A/B zuerst `deu_latf` und PSM-Varianten (C) ausprobieren – oft ist die
  zweite Tesseract-Lektüre schon der halbe Weg.

**Geschätzter Aufwand: 5–8 Tage** bis zur Entscheidungsvorlage.

---

## 6. Teststrategie

- **Synthetische Fixtures:** mit PIL bekannten Text rendern → Alignment, Glyphenmatch und
  Overlay sind ohne DB und ohne Tesseract-Fehlerfälle deterministisch testbar
  (`tests/test_poc/`).
- **Phase 3:**
  - `tests/test_poc/test_glyphmatch.py` (49 Tests) – Zellenbau aus den
    Spaltenläufen, Fensterwahl bei nachbarnübergreifenden Boxen, Seitenvorlagen
    mit zu wenigen Belegen, Verwirr-Varianten und der Token-Bereich
    (`token_span`) für Wortboxen mit mehreren Tokens;
  - `tests/test_poc/test_phase3.py` (56 Tests) – Wortsuche, Überspring-Regeln,
    Tintenprobe, Entscheidung und Abstention, Fallmetriken, Margin-Empfehlung,
    Kontext-Spalte, Stichproben-Bogen, GT-Hinweis und die Etikett-Spalte des
    Berichts. Die Tintenprobe rendert ihre Fixtures selbst; fehlt auf der
    Maschine eine Monospace-Schrift, überspringt sie diese Tests (`HAS_FONT`).
  - `tests/test_poc/test_enhance.py` (13 Tests) – Otsu-Schwelle aus dem
    Histogramm, Panelmaße und unverändertes Original von `enhanced.png`, CLI
    samt ehrlichem Überspringen fehlender Seiten.
  - `tests/test_poc/test_gutachten.py` (16 Tests) – Auswahl der frischen Boxen
    (gruppiert, ausgeschlossen, seedfest), Bildmaße und Rahmenlage der
    Seitenansicht, die beiden Urteilsspalten, Blindheit des Bogens (keine
    Messwerte, kein Filterurteil) und die CLI samt Bildpfaden.
  - Zusammen 324 Tests in `tests/test_poc/`, alle ohne DB, ohne Netz und ohne
    Tesseract-Binär (`python -m pytest -o addopts="" tests/test_poc`).
- **Tesseract-Integrationstest** mit einem kleinen, versionierten Bild.
- **Ground-Truth-Abgleich** (`metrics.py`) läuft als Skript, nicht als Unit-Test
  (benötigt das Tesseract-Binär und den Datensatz).

---

## 7. Laufzeitumgebung: Windows-Dev vs. NAS/Portainer

**Kurzantwort: Tesseract läuft im Container – kein separates Service-Container nötig.**

`pytesseract` ist nur ein Wrapper, der das native `tesseract`-Binär als Subprozess aufruft
und das Bild über Stdin reicht. Es gibt keinen Client/Server-Verkehr zwischen Containern.
Wer das Binär im selben Container hat, kann es direkt nutzen – die Python-Codebasis bleibt
**identisch** auf Windows und Linux.

### Empfohlene Lösung: Tesseract ins gemeinsame Image bauen

`backend` und `worker` bauen beide aus demselben `Dockerfile`. Ein Eintrag genügt also für
beide Prozesse:

```dockerfile
FROM python:3.11-slim

RUN apt-get update && apt-get install -y --no-install-recommends \
    poppler-utils \
    tesseract-ocr \
    tesseract-ocr-deu \
    tesseract-ocr-deu-latf \
    tesseract-ocr-eng \
    tesseract-ocr-osd \
    && rm -rf /var/lib/apt/lists/*
```

Danach in `.env.docker`:

```bash
TESSERACT_ENABLED=true
# In Linux ist das Binär simply "tesseract" im PATH – KEIN Windows-Pfad:
TESSERACT_CMD=tesseract
```

Der Config-Default ist bereits `tesseract_cmd: str = "tesseract"`
(`src/rotary_archiv/config.py:37`), d.h. ohne Setzen funktioniert es im Container ohnehin.
Nur das Windows-`.env` überschreibt es lokal auf `C:\Program Files\...` – die beiden Dateien
dürfen also nicht verwechselt werden.

> **Wichtig für den PoC:** Der PoC ruft Tesseract ebenfalls auf. Auf dem Windows-Rechner
> läuft er direkt (das Binär ist installiert), auf der NAS entweder im Container
> (`docker compose run --rm worker python -m scripts.poc_textverify ...`) oder in einem
> separaten schlichten Tesseract-Container.

### Warum nicht ein eigener OCR-Service-Container?

| | Tesseract im App-Container (empfohlen) | Eigener OCR-Container mit HTTP-API |
|---|---|---|
| Aufwand | 5 Zeilen Dockerfile | neuer Service, API-Schicht, Serialisierung |
| Latenz | Subprozess, µs–ms | Netzwerk pro Bild |
| Bildtransport | nichts zu übertragen | Bild als Base64/Datei zwischen Containern |
| Skalierung | folgt worker | eigene Skalierung nötig |
| Isolation | Tesseract stürzt mit worker ab | isoliert |
| Wartung | apt-Paket im bestehenden Image | zweites Image, Versions-Abgleich |

Ein eigener Container lohnt erst, wenn Tesseract getrennt von Python skaliert oder
ausgelagert werden soll. Für den aktuellen Fall (arbeitsintensiv ist das Vision-LLM, nicht
Tesseract) ist der Mehraufwand nicht gerechtfertigt.

Falls doch gewünscht: es existieren fertige Images (z. B. `ocrmypdf/api`, `tesseractocr/tesseract`
mit REST-Schaum). Das bräche allerdings die `pytesseract`-Schnittstelle und würde
`bbox_ocr.py` umbauen erfordern – kein PoC-Umfang.

### NAS-spezifische Hinweise

- **Ollama auf dem NAS-Host:** `docker-compose.yml` verwendet
  `OLLAMA_BASE_URL=http://host.docker.internal:11434`. Unter Linux (Portainer/Compose)
  existiert `host.docker.internal` **nicht automatisch**. Im `backend`- und `worker`-Service
  ergänzen:
  ```yaml
  extra_hosts:
    - "host.docker.internal:host-gateway"
  ```
  Ohne das Feld endet der OCR-Job in einem Connection-Timeout.
- **Datenbank:** Die Compose-Datei setzt `SQLITE_PATH=/app/data/rotary_archiv.db` und mounted
  `${DATA_DIR}/data:/app/data`. SQLite über eine Datei in einem Docker-Volume ist in Ordnung,
  solange **nur ein Prozess** schreibt (der Worker). Für wachsende Last lohnt der Wechsel
  auf Postgres (Compose bietet ihn bereits an).
- **Tesseract-Fonts:** `tesseract-ocr-deu-latf` liefert die lateinische Fraktur-Erkennung –
  für historische Rotary-Dokumente prüfen, ob das Material Fraktur enthält; falls ja, ist
  `deu_latf` in der Sprachkette zu berücksichtigen (Reihenfolge beeinflusst Ergebnis).
- **Arbeitsverzeichnis:** `WORKDIR /app`, `scripts/` wird per `COPY . .` mitkopiert. Der PoC
  ist damit ohne weitere Anpassung im Container aufrufbar.

---

## 8. Spätere Ausbauschritte (nicht PoC)

1. **CTC-Forced-Alignment:** Wenn Render-and-Compare nicht reicht – erkannten Text mit
   Zeichenwahrscheinlichkeiten im Bild ausrichten. Benötigt ein Modell mit Zugriff auf die
   Emissionswahrscheinlichkeiten (Kraken oder vergleichbar). Ermöglicht gezielte Prüfung
   einzelner Zeichen statt ganzer Blöcke.
2. **Integration in `bbox_ocr.py`:** Alignment- und Score-Funktionen übernehmen, statt der
   zeichenweisen `compare_ocr_results()`.
3. **Review-Oberfläche:** Overlay und Unsicherheitsmarkierungen in die vorhandene
   BBox-Review einbauen (erst dann Frontend).
4. **PDF-Export mit Textlayer** über `reportlab` (bereits vorhanden).

---

## 9. Schritt 0+1: Datenbank-Grundlage (27.10.2026)

Vor der Umsetzung (Worttabelle, Schrift-Matching) wurde die Alembic-Kette
repariert und `bboxes.page_id` befüllt. Beides ist Voraussetzung: ohne Head
lässt sich keine neue Struktur einführen, und ohne `page_id` muss jede
Seiten-Abfrage um den Umweg über `ocr_results` machen.

### Befund: die Kette stand still – mit zwei unabhängigen Ursachen

`alembic current` = `a1b2c3d4e5f6`, `alembic heads` = `n0t3s00001`. Nachgewiesen
durch Nachspielen auf Kopien, nicht vermutet:

| # | Ursache | Betroffen |
|---|---------|-----------|
| 1 | `op.add_column` mit Inline-ForeignKey → SQLite `NotImplementedError: No support for ALTER of constraints` | **jede frische Installation** scheitert an `page_id` |
| 2 | `shared`/`page_id` existierten bereits → `duplicate column name: shared` | Bestands-Instanz scheitert sofort |
| 3 | `alter_column(nullable=…)` → SQLite `near "ALTER": syntax error` | `ocr_result_id` nicht auf nullable zu bringen |
| 4 | `main.py` fing den Fehler ab und loggte nur `logger.warning` | Kette hängt **unsichtbar** dauerhaft, alle folgenden Migrationen wirkungslos |

Also weder frische noch bestehende Datenbank erreichten den Head.

**Zweiter, bisher unentdeckter Befund:** `bboxes.ocr_result_id` stand in der
Bestands-DB auf **NOT NULL**, obwohl das Modell `nullable=True` sagt. `api/notes.py`
erlaubt aber ausdrücklich eine Notiz *nur* mit `page_id` und ohne `ocr_result_id`
(validierungsseitig erzwungen) – genau diese Notizart war auf der Bestands-DB
nicht anlegbar.

### Was geändert wurde

* **`n0t3s00001` idempotent:** vor jedem Schritt werden Spalten und Indizes aus
  dem Bestand gelesen (`PRAGMA table_info`/`sqlite_master`), nicht aus dem Modell.
  Vorhandenes wird übersprungen, fehlendes angelegt; `page_id` bewusst **ohne
  Inline-FK** (SQLite kann das nicht, und SQLite erzwingt Foreign Keys ohnehin
  nur mit `PRAGMA foreign_keys=ON`, das nirgends gesetzt wird); die
  Not-NULL-Änderung läuft per `batch_alter_table`.
* **Neue Migration `p4g3b4ckf1ll`:** `page_id`-Backfill aus
  `ocr_results.document_page_id` und Nachziehen von `ix_bboxes_review_status`
  (in `20260321000000` deklariert, im Bestand nie angelegt), plus
  `ix_bboxes_page_id` als Sicherheitsnetz für den halb angewendeten Zustand.
  Reihenfolge bewusst: **erst füllen, dann Indizes** – ein Index mitten in
  100k Updates ist doppelte Arbeit.
* **`main.py` schluckt nichts mehr:** statt `logger.warning` ein `logger.error`
  mit Traceback, dazu `MIGRATION_STATUS` (Fehlergrund, angewandte und erwartete
  Revision, Dauer), das `/health` als `degraded` mit **HTTP 503** meldet.
  Die App bleibt absichtlich bedienbar – ein abstürzender Startvorgang würde auf
  der NAS alles lahmlegen, während der Fehler ohnehin nur im Log stünde.
* **`docker-compose.yml`:** `healthcheck` auf `/health` für `backend`, damit in
  Portainer „unhealthy" sichtbar wird, statt nur einer Warnzeile im Log.
* **`alembic/env.py`:** `fileConfig(..., disable_existing_loggers=False)` – der
  Default würde die Logger der Anwendung (und von pytest) stilllegen, wenn die
  Migration aus dem App-Start heraus läuft.

### Gemessene Kosten (103.643 Boxen, 322 MB `bboxes`)

| Schritt | Dauer |
|---|---|
| Tabellenumbau `ocr_result_id` → nullable | 5,3 s |
| Backfill `page_id` über Mapping-Tabelle (3.868 Zeilen) | 5,1 s |
| … dieselbe Abfrage als korrelierte Subquery ohne Mapping | 14,8 s |
| zwei Indizes anlegen | 0,3 s |
| **`alembic upgrade head` komplett auf 1:1-Kopie der Live-DB** | **15,5 s** |
| zweiter Lauf (No-op) | 1,4 s |

* **Einmaligkeit:** `WHERE page_id IS NULL` findet danach fast nichts mehr, der
  Lauf bleibt auch bei größeren Beständen billig.
* **Platz:** der Tabellenumbau wächst die DB-Datei um bis zu ~350 MB; das
  Freigegebene gibt SQLite nicht an das Dateisystem zurück.
* **Regel präzisiert:** Daten in der Start-Migration nur, wenn sie begrenzt und
  selbstbeschränkend sind (hier: einmalig, messbar, 15 s). Der Wort-Backfill
  mit Stundenumfang bleibt ein eigenes, unterbrechbares Kommando.
* Die **Live-DB lokal wurde nicht angefasst** – alle Messungen liefen auf
  Kopien. Der nächste App-Start zieht die Kette nach.

### Tests

`tests/test_core/test_migrations.py` (10) baut beide beobachteten Zustaende nach
(frische DB, halb angewendeter Altbestand mit Daten) und prüft: Head wird
erreicht, Indices/Nullability repariert, Bestandsdaten überleben den
Tabellenumbau, `page_id` wird gefüllt, eine Notiz ohne OCR-Bezug ist speicherbar,
der zweite Lauf ist ein No-op, und `/health` liefert bei Fehler 503 mit Grund.

## 10. Schritt 2: Worttabelle `words` (28.10.2026)

Die DB-Auflage aus der Entscheidungsvorlage („eine ordentliche Datenbank, die
gut performt, brauchen wir, wenn wir Woerter identifizieren"): Wort-Zeilen mit
Vergleichsschluessel, belastbar indiziert.

### Was gebaut wurde

* **`src/rotary_archiv/utils/textnorm.py`** – `normalize_word` und `split_words`
  aus dem PoC herausgehoben und zur Produktiv-Quelle gemacht; `clean_text.py`
  importiert und re-exportiert sie. Damit benutzt der Prueflauf **denselben
  Schluessel** wie der Suchindex – sonst sucht die DB nach „clubdresden" und
  der Prueflauf prueft „CLUB-DRESDEN", und der Unterschied faellt erst beim
  Kunden auf.
* **Tabelle `words`** (`id`, `bbox_id` CASCADE, `page_id` SET NULL, `ord`,
  `text`, `normalized`; drei Indizes) plus `bboxes.words_extracted_at` als
  Fortschrittsmarke. Keine Zusatztabelle: die Marke sagt an einem Datensatz,
  ob er fertig ist, und `WHERE words_extracted_at IS NULL` ist ein
  Index-Scan, keine Tabelle mit offen/zu.
* **`python -m src.rotary_archiv.ocr.word_backfill`** – Fensterweise (1000
  Boxen je Transaktion), **DELETE + INSERT je Fenster**, danach Commit. Ein
  abgebrochener Lauf laesst keine halben Fenster stehen, und ein
  wiederholtes Fenster schreibt nicht doppelt.
* Quelle ist `bboxes.text` (LLM-Boxtext), **nicht** `ocr_results.bbox_data`.
  Die 331 MB JSON bleiben unberuehrt.

### Gemessene Kosten (1:1-Kopie der Live-DB, SQLite 3.45.1)

| Schritt | Dauer |
|---|---|
| `alembic upgrade head` (Tabelle + Spalte + drei Indizes) | 9,8 s |
| erster Wort-Backfill: 103.643 Boxen → 2.642.924 Zeilen | 43,9 s |
| zweiter Lauf (nichts offen) | 1,5 s |
| `ANALYZE` nach dem Lauf | in den 43,9 s enthalten |
| **Platz: `words` + drei Indizes** | **163,7 MB** (65 B/Zeile) |

* Verwerfungsquote: **7,6 %** der Tokens haben keinen Vergleichsschluessel
  (nur Satzzeichen) und werden nicht geschrieben; `ord` bleibt trotzdem
  lueckenlos, damit die Lesereihenfolge des Prueflaufs erhalten bleibt.
* **9.069 markierte Boxen ohne Wortzeilen** – erwartet (leerer Text oder nur
  Satzzeichen), kein Fehler. 0 Boxen ohne Marke.
* Platz auf der Live-DB: die Datei waechst um bis zu ~164 MB, aber die
  1016 MB sind bereits vorher da -- die 350 MB des Tabellenumbaus aus Schritt 1
  haben freie Seiten hinterlassen, die der Wort-Aufbau auffuellt.
* **Live-DB lokal wurde nicht angefasst.** Alle Zahlen stammen von der Kopie.

### Suchzeit: Index gegen Vollscan

Fünf Wiederholungen, Median, gleiche Datei, gleicher Prozess:

| Abfrage | Dauer |
|---|---|
| `WHERE normalized = 'club'` (Index) | **0,043 ms** |
| `WHERE normalized = 'klee'` (5 Treffer) | 0,036 ms |
| `WHERE normalized = 'xyzq'` (0 Treffer) | 0,034 ms |
| `WHERE text LIKE 'klee%'` (Praefix, Index moeglich) | 182 ms |
| `WHERE text LIKE '%klee%'` (Vollscan) | 195 ms |
| alle 2,64 Mio Woerter, nur `text` | 1.323 ms |
| alle 2,64 Mio Woerter, `SELECT *` | 3.772 ms |
| alle 103.643 Boxtexte (das bisherige Vorgehen) | 146 ms |
| Woerter einer Seite über `page_id` | 0,087 ms |

`EXPLAIN QUERY PLAN` bestaetigt den Index: `SEARCH words USING INDEX
ix_words_normalized (normalized=?)`.

Zum Einordnen: **der Suchpfad fuer „dieses Wort kommt wo vor" ist 30.000 bis
90.000 mal schneller als jeder Scan**, und `LIKE` mit Praefix gewinnt nichts,
weil SQLite den Text-Index nur fuer `BETWEEN`-Formen nutzt. Die bisherige
Moeglichkeit -- alle Boxtexte lesen und im Browser filtern -- kostet allein
im DB-Teil 146 ms, dazu kommt JSON-Transfer und Filterarbeit im Client.

`dbstat` ist in diesem SQLite-Build nicht enthalten; die Groesse wurde
gemessen, indem `words` mit seinen Indizes in eine leere Datei kopiert und
deren Groesse gewogen wurde.

### Tests

`tests/test_ocr/test_word_backfill.py` (12) deckt Zerlegung, No-op,
Wiederanlauf, Wiederholungsfenster, Trockenlauf und Reset ab;
`tests/test_core/test_migrations.py` (12) umfasst die `words`-Migration samt
Downgrade; `tests/test_poc/test_clean_text.py` (26) laeuft unveraendert ueber
die re-exportierten Funktionen.

## 11. Schritt 3: Abfragen aufräumen (28.10.2026)

Vor der eigentlichen Sucharbeit wurden die verdächtigen Stellen aus der
Entscheidungsvorlage geprüft – **N+1-Queries, `limit:500`, `q`-Suche**. Das
Ergebnis ist uneinheitlich und soll hier so stehen, wie es gemessen wurde.

### Der N+1 ist ein Defekt, kein Engpass

`/api/stories/{id}` und `/api/v1/stories/{slug}` lösten pro verknüpfter Note
zwei bis drei Abfragen auf (`BBox` → `OCRResult` → `DocumentPage` →
`DocumentUnit`). Das ist jetzt `services/note_locations.py`: **höchstens zwei
Statements für beliebig viele Notes**, über `bboxes.page_id` aus Schritt 1.

Aber: die DB enthält **4 Stories, davon 1 mit einer einzigen Note**. Vorher
3 Abfragen, nachher 2. Gemessen wurde die Abfragezahl, nicht die Laufzeit –
denn Laufzeit wäre hier ein Scheinbeweis gewesen. Der Wert liegt darin, dass
der Code mit wachsendem Bestand nicht quadratic wird.

Die Rückfallebene über `ocr_results` bleibt erhalten und ist getestet:
`page_id` ist nullable, persönliche Notizen ohne OCR-Bezug haben keine, und
die Migration kann auf einer Bestands-Instanz fehlschlagen. Ohne Rückfallebene
würde dann jede Note ihre Seitenangabe verlieren, ohne dass jemandem eine
Meldung auffiele.

Drei Tests zählen die Statements über einen SQLAlchemy-Event-Listener. Sie
mussten die Boxen erst frisch laden: nach `commit()` sind ORM-Objekte
abgelaufen, und jeder Attributzugriff lädt einzeln nach – das wäre eine N+1
in der Messtrecke, nicht in der Funktion.

### Die Suche ist nicht langsam – die Datenmenge ist es

`/api/pages/search` (`V05Search.vue` verlinkt „Volltext-Treffer im
Admin-Viewer") sucht per `ilike '%…%'` über 3.868 OCR-Texte:

| Begriff | `ilike` | Wort-Index `normalized = …` | Treffer `ilike` | Treffer Index |
|---|---|---|---|---|
| klee | 38 ms | 0,07 ms | 21 | 8 |
| club | 34 ms | 6,1 ms | 1725 | 1120 |
| dresden | 34 ms | 14,5 ms | 2598 | 2517 |
| verein | 37 ms | 0,09 ms | 378 | 50 |
| präsident | 32 ms | 8,0 ms | 1679 | 1378 |

**34 ms sind in Ordnung.** Die erwartete „ganze DB als JSON"-Katastrophe tritt
nicht ein, weil `LIMIT 300` schon greift. Der teure Teil ist die
**Datenmenge**: für 300 Trefferseiten lädt der Endpunkt den vollständigen
OCR-Text – gemessen **0,8–1,1 Mio Zeichen ≈ 1 MB JSON pro Suche**, nur um
Snippets anzuzeigen.

Zwei Nebenbefunde, die vor einer Umstellung bekannt sein müssen:

* **Der Index und `ilike` durchsuchen verschiedene Korpora.** Der Index sucht
  in `bboxes.text` (LLM-Boxtext), `ilike` in `ocr_results.text` (Tesseract).
  Bei „club": 1725 bzw. 1733 Seiten – **152 nur per `ilike`, 160 nur per
  Index**. Keine Messungenauigkeit, zwei Textquellen. Für den Reviewer ist
  `bboxes.text` die richtige, denn genau die wird im Viewer angezeigt.
* **`GLOB` nutzt den Index, `LIKE` nicht.** `EXPLAIN QUERY PLAN` liefert bei
  `GLOB 'klee*'` → `SEARCH words USING INDEX`, bei `LIKE 'klee%'` →
  `SCAN words`. Prefix-Suche ist damit indexfähig – nur nicht über `LIKE`.

### Was nicht der Engpass war

| Verdacht | Befund |
|---|---|
| `erschliessung_overview` fünf `.all()` ohne Limit | 62 Boxen gesamt, 0,2 ms |
| `v1.py` `list_public_stories` ohne Limit | 4 Stories |
| `/entities` N+1 gegen den Triplestore | 24 Aufrufe – der einzige Punkt mit Potenzial, aber Triplestore, nicht SQLite |

Die Datenbank ist für den Listendurchgang **nicht** der Engpass. Die einzigen
großen Tabellen (`bboxes` 103k, `words` 2,6 Mio) werden nirgends vollständig
gelesen. Die Worttabelle bleibt berechtigt – sie beantwortet eine andere
Frage („wo kommt dieses Wort vor"), nicht die („wie lange dauert eine Liste").

### Tests

`tests/test_services/test_note_locations.py` (9) deckt beide Auflösungswege,
Notizen ohne jeden Seitenbezug, unbekannte `page_id` und die Abfragezahl ab.

## 12. Schritt 4/4b: Volltextsuche über die Worttabelle (29.10.2026)

`/api/pages/search` sucht jetzt über `words` statt über `ilike '%…%'`. Zwei
Dinge mussten dafür zusammenkommen, und beim zweiten fielen **zwei echte
Fehler** auf, bevor irgendetwas gemessen wurde.

### Zwei Fehler, die vor der Messung auffielen

**1. Die Trefferfindung verglich roh.** `_page_search_hits` prüfte
`term_l not in text.lower()` – den rohen Begriff gegen den Boxtext. Die
Seitenauswahl dagegen suchte über normalisierte Schlüssel. Ergebnis auf der
Datenkopie: **0 von 162 Verbundform-Seiten** hatten eine `region_id`, bei
Einwoert-Suchen 100 %. Der Benutzer bekam eine Seite in der Liste, an der
nichts markiert war.

**2. Die Trefferfindung fand Teilstrings.** `klee` traf `Kleemann`, obwohl
die Auswahl ganze Wörter sucht. Auch das ein Widerspruch in sich: die
Seite wurde ausgewählt (oder eben nicht), und die Markierung entschied
anders.

Beide sind in `word_search.treffer_pos` vereint: dieselbe Zerlegung wie der
Backfill (`split_tokens_mit_pos`), normalisiert, ganze Wörter. Messung
danach: Verbundform **0 → 162/162**, Gegenprobe unverändert (klee 8/8,
Dresden 2517/2517, Zeppelin 1/1).

### Was sonst noch fiel

`QUELLE_LEER` wurde im Endpunkt nicht behandelt. Ein Suchbegriff ohne
verwertbaren Schlüssel („...") fiel in den `ilike`-Zweig und suchte
`%...%` – **185 Seiten** für etwas, das kein Begriff ist. Jetzt gibt der
Endpunkt hier ausdrücklich leer zurück, und die Antwort trägt `quelle`.

## 13. Google-Suchsyntax (30.10.2026)

Die Suche verhält sich jetzt wie Google, und die Wortzerlegung auch. Das ist
eine bewusste Umstellung, die zwei Regeln ersetzt, die vorher nebeneinander
standen.

### Die zwei Regeln, die jetzt eine geworden sind

Vorher: `split_words` zerlegte nur an Leerzeichen. `ROTARY CLUB·DRESDEN` war
also **ein** Token mit dem Schlüssel `clubdresden`. Wer „Club Dresden" tippte,
brauchte die Sonderregel `verbundener_schluessel`, die alle Schlüssel zu
einem verband – und trotzdem fand sie `Rotary-Club Dresden` nicht, weil dort
`rotaryclub` als ein Wort in der Tabelle stand.

Jetzt: `split_tokens` zerlegt an **allem außer Buchstaben und Ziffern**, so
wie Google. `CLUB·DRESDEN`, `CLUB-DRESDEN` und `CLUB, DRESDEN` ergeben alle
`club` + `dresden`. Die Sonderregel ist damit **gefallen** – nicht ersetzt,
überflüssig geworden.

Deshalb gibt es jetzt zwei Zerlegungen mit geteilter Aufgabe:

| Funktion | Zerlegt an | Aufgabe |
|---|---|---|
| `split_words` | nur Leerzeichen | **ausschließlich** das PoC-Alignment mit den Tesseract-Wortboxen |
| `split_tokens` | alles außer Buchstaben/Ziffern | Backfill und Suche |

`split_words` durfte **nicht** mitumbgebaut werden: Tesseract macht aus
`CLUB·DRESDEN` eine Wortbox. Wer dort zwei Schlüssel gegen eine Box legt,
erhält statt `equal` ein `replace` – der Prüflauf würde also kaputt, ohne
dass die Suche besser würde. Der Prüflauf liest außerdem `words.json`, nicht
die Tabelle; ein Alignment-Risiko besteht deshalb nicht.

### Suchsyntax

| Eingabe | Modus | Regel |
|---|---|---|
| `club dresden` | `und` | beide Wörter, **seitenweit**, Abstand egal |
| `"club dresden"` | `gruppe` | benachbart, Trennzeichen egal |
| `club ODER dresden` | `oder` | eine der Alternativen |
| `club \| dresden` | `oder` | dasselbe |

`ODER` wird nur groß erkannt, so wie `OR` bei Google – sonst würde ein
vorkommendes „oder" im Text versehentlich zum Operator. Operatoren **innerhalb**
von Anführungszeichen sind keine: `"club ODER dresden"` ist eine Gruppe aus
drei Woertern. Das war ein Fehler im ersten Entwurf, den die Tests gefasst
haben – dort wurde zuerst auf `ODER` gesplittet und die Gruppe mit.

Die Wortgruppe liegt als `ord`-Nachbarschaft in derselben Box
(`seiten_mit_gruppe`). Das trägt die Zerlegung selbst: `CLUB·DRESDEN` liegt als
`club` mit `ord=n` und `dresden` mit `ord=n+1` vor.

### Gemessener Vorher/Nachher – dieselbe Frage, dieselbe Tabelle

„Club Dresden" auf der Datenkopie (103.643 Boxen, 2,87 Mio Wort-Zeilen):

| Eingabe | Seiten | Modus | Laufzeit |
|---|---|---|---|
| **Alt** (Stand `fa12a29`) | **1156** | UND + Verbundregel | – |
| `club dresden` | **1384** | und | 59 ms |
| `"club dresden"` | 865 | gruppe | 21 ms |
| `club ODER dresden` | 2754 | oder | 38 ms |
| Gegenprobe `dresden` | 2628 | wort | 2 ms |

Die alte Menge ist **rekonstruiert**, nicht gemessen – die alte Worttabelle
wurde ja neu gebaut. Rekonstruktion aus `bboxes.text` mit der alten Zerlegung
ergibt exakt 1156 (994 getrennte Wörter + 194 Verbundform, 32 doppelt). Damit
ist der Vergleich derselbe Maßstab, nicht zwei verschiedene.

**229 Seiten dazu, 1 verloren.** Die 229 sind fast durchweg **Bindestrich-Formen:
218 davon sind Seiten wie „Rotary-Club Dresden"**, die die alte Suche gar nicht
erreichen konnte. Das ist der eigentliche Befund: nicht die Verbundregel wurde
überboten, sondern eine Lücke geschlossen, vorher niemand auffiel.

Die **eine** verlorene Seite (ID 3774) enthält `ROTARY CLUBDRESDEN` –
**verklebt**, ohne jedes Trennzeichen. Die alte Regel fand das über
`clubdresden`; die neue Zerlegung sieht ein einziges Wort `clubdresden`, und
`club dresden` sucht zwei Wörter. Das ist der beabsichtigte Trade-off, so wie
bei Google: wer den Klebstoff sucht, tippt ihn so, wie er dasteht. Der Test
`test_verklebte_form_bleibt_eigenes_wort` hält das fest.

### Was die Boxmarkierung jetzt ehrlicher ausweist

`treffer_in_kasten` markiert nur eine Box, die die **ganze** Anfrage trägt.
Drei Fälle, die vorher nicht unterscheidbar waren:

* **UND, Wörter in derselben Box** → Box markiert, auch mit Lücke dazwischen.
* **UND, Wörter in verschiedenen Boxen** → Seite in der Liste,
  `region_id=None`. Der Viewer zeigt den Volltextausschnitt statt eines
  Boxfokus. Bei „Club Dresden" sind das 18 der 314 gelieferten Treffer.
* **Wortgruppe mit Lücke** → Seite gar nicht erst in der Liste, denn
  `seiten_mit_gruppe` verlangt dieselbe Nachbarschaft. „Hier" gibt es an
  dieser Stelle nicht, nur „woanders auf der Seite".

Das Frontend zeigt den beschrittenen Weg (`Wortindex · UND · seitenweit`)
zusammen mit `quelle` – dieselbe Eingabe liefert je nach Zerlegung eine andere
Seitenmenge, und der Benutzer muss sehen können, welche Regel gegriffen hat.

### Worttabelle neu gebaut

Die Zerlegung hat sich geändert, deshalb musste `words` **komplett neu**:
`--zuruecksetzen` (2.642.924 Zeilen gelöscht) dann Backfill. Ergebnis
**2.866.590 Wörter, 100.737 eindeutige Schluessel, 52,75 s** für 103.643
Boxen. Der Zuwachs von ~224k Zeilen sind die Paare, die vorher als ein Token
in der Tabelle standen.

Auf der **Produktiv-Instanz ist dieser Backfill noch offen** – bis er läuft,
sucht die alte Worttabelle mit der alten Zerlegung, und die Zahlen oben gelten
dort noch nicht. `words_extracted_at` macht den Lauf wiederholbar und
unterbrechbar; ein zweiter Aufruf setzt genau dort fort.

### HTTP-Nachweis

Alle fünf Eingaben gegen den laufenden Endpunkt, gegen `data/test.db`:
1384/und, 865/gruppe, 2754/oder (beide Schreibweisen), 9/wort – jede Zahl
deckt sich mit der Direktmessung über `word_search.suche`.

### Tests

* `tests/test_utils/test_textnorm.py` (22, neu) – beide Zerlegungen
  nebeneinander, inklusive des **bewussten** Unterschieds bei `CLUB·DRESDEN`.
* `tests/test_services/test_word_search.py` (47) – Parser (inkl.
  Operator-in-Gruppe), ODER, Wortgruppe über `ord`, `treffer_pos`,
  `treffer_in_kasten`, Rückfallebene.
* `tests/test_api/test_pages_search.py` (34) – HTTP-Kette, `modus` im
  Response, die drei Boxmarkierungs-Fälle, ODER-Schreibweisen.
* `tests/test_ocr/test_word_backfill.py` – vier Annahmen korrigiert:
  verworfene Tokens sind strukturell 0 (Satzzeichen ist Grenze, kein Token),
  und `CLUB·DRESDEN` erzeugt zwei Zeilen mit `ord` und `ord+1`.

## 14. Schritt 5: Wort-Geometrie – Position und Schriftgröße (08.12.2026)

Wörter in der Datenbank zu haben ist die halbe Messe – brauchbar wird es
erst, wenn eine Wortzeile auch **liegt** und ihre **Schriftgröße** kennt.
Beide Werte fallen in einem einzigen Tesseract-Lauf an (`hOCR` liefert
neben den Wortboxen auch `x_size` und `x_wconf`), deshalb gibt es genau
einen Lauf für beides und nicht zwei.

### Was gebaut wurde

* **Schema** (Migration `w0rdg30m3try`, Bestandsprüfung wie `w0rd57ab1e`):
  sechs nullable Spalten auf `words` – `x1`/`y1`/`x2`/`y2` als Integer im
  **0-1000-Raster** (dasselbe Raster wie `bboxes.bbox_pixel`, damit
  Frontend und Suche dieselben Koordinaten lesen), `font_size` in **pt**
  (hOCR `x_size` × 72/200), `tess_conf` 0–100. Fortschrittsmarke
  `bboxes.words_geometry_at`. Spalten statt eigener Tabelle: die Suche
  liest Treffer ohnehin als Wort-Zeile, ein Join wäre dieselbe Auskunft
  doppelt – und ein Neuaufbau des Backfills legt die Geometrie mit der
  Zeile still, statt verwaiste Zeilen zu hinterlassen.
* **`extract_hocr()`** in `tesseract_ocr.py`: Rohstring plus
  `processing_time_ms` und `error`, ohne `--psm` (Auto, wie gemessen –
  `extract_words` nutzt dagegen `--psm 6`).
* **`ocr/word_geometry.py`**: hOCR-Parser, Zuordnung, Raumwahl,
  paralleler Lauf (`--worker`, spawn-Context; Worker rechnen Bild/hOCR/
  Zuordnung, der Hauptprozess schreibt serial – ein SQLite-Schreiber),
  Endkontrolle, `--zuruecksetzen` für den Neuaufbau. Seitenfehler werden
  **nicht** markiert, der nächste Lauf holt sie nach.
* **Reihenfolge:** erst `word_backfill`, dann `word_geometry` – die
  Geometrie hängt an den Wortzeilen.

### Zuordnung: Leserichtung statt Boxmitte

Die DB-Wortliste eines Kastens und die hOCR-Wortliste werden über
`SequenceMatcher` auf normalisierten Schlüsseln gepaart – dieselbe
Richtung wie `clean_text.map_llm_words`, nur mit echter Leserichtung:
Zeilen nach y, Wörter nach x, Silbentrennung über den Zeilenumbruch
fusioniert (Großbuchstabe oder Ziffer nach dem Bindestrich verhindert
die Fusion). Gemessen: **94,9 % gedeckter DB-Wörter**; die frühere
Sortierung nach Boxmitte kam nur auf 64,6 %, weil sie die Leserichtung
zerstörte. Ein als `replace` gepaartes Wort (OCR-Fehlschlag) bekommt die
Box seines DB-Wortes – die Position des DB-Wortes ist die brauchbare.
`delete`/`insert` lassen das Wort ohne Geometrie, statt ihm eine fremde
Box zu geben.

### Deskew: eine Konvention, kein zweiter Lauf

Die Boxen liegen im gedrehten Raum, deshalb wird vor hOCR
`deskew_image(img, page.deskew_angle)` angewendet – Vorzeichen `a`,
`expand=True`, Schwelle 0,1°, exakt der Weg aus `bbox_ocr.py`. Ohne
Deskew bricht die Deckung auf stark gedrehten Seiten auf ~54 % ein.

Die **Zwei-Kandidaten-Strategie** (je Seite roh und deskewed rechnen,
besseren behalten) ist verworfen – frisch nachgemessen auf 20 Seiten
über alle Winkel-Buckets:

| Wahl | mittlere Deckung |
|---|---|
| nur roh | 74,2 % |
| nur deskew (Winkel > 0,1°) | 68,9 % |
| besserer der beiden (Zwei-Kandidaten) | 75,0 % |

Deskew gewinnt nur auf 2 von 15 rotierten Seiten und bringt +0,8
Punkte – ein zweiter Tesseract-Lauf je Seite ist das nicht wert. Es
gibt **einen** Lauf mit `deskew(+a)`.

### Koordinatenraum: 156 Überlauf-Seiten

`bboxes.bbox_pixel` liegt auf **156 von 3.769 Seiten (4,1 %)** außerhalb
des 0-1000-Rasters – Werte bis 7575, ein eigener Bildraum des
Vision-Modells (Seite 16: `bbox`-Floats > 1,0, Koordinaten bis 2280 bei
1600×2304). Der Lauf bewertet beide Kandidaten mit demselben
Alignierungsscore und behält den höheren:

* **A = (1000, 1000)** – Normatraster wie alle normalen Seiten,
* **S = (max(pw, ph), max(pw, ph))** – quadratischer Canvas der
  Seitenhöhe.

Bei Gleichstand gewinnt A. Messung: Normalseiten A 90–97 % gegen
S 10–31 %, Überlauf-Seiten S 87–96 % gegen A 0–24 % – keine Seite
kippt, die Wahl ist eindeutig (konkrete Verlaufszahlen im Volllauf
unten).

### Gemessene Deckung

Stratifiziert nach Deskew-Winkel, je Bucket 6 Seiten, Konvention
`deskew(+a)`, gerechnet mit festem 0-1000-Raster (also **ohne** die
Raumwahl – deshalb steht die Überlaufseite 16 mit 3,7 % drin, die der
Produktiv-Lauf über S löst):

| Winkel-Bucket | median | mittel | Streuung |
|---|---|---|---|
| 0° | 89,5 % | 89,8 % | 86,1–93,9 % |
| 0,1–1,5° | 88,4 % | 74,5 % | 3,7–89,5 % |
| 1,5–3° | 89,7 % | 84,6 % | 65,6–95,4 % |
| >3° | 59,1 % | 51,4 % | 9,4–68,8 % |

Bis 3° hält sich die Deckung rund um 89 %; jenseits von 3° wird es
dünn.

**Volllauf über den ganzen Bestand** (3.704 Seiten, 4 Worker): 0 Fehler,
**64,2 min** (1,04 s/Seite effektiv, linear gerechnet ≈ 4,2 h mit einem
Worker). Die Raumwahl wählte 3.653× das 0-1000-Raster und 51× den
quadratischen Canvas. Die **Gesamtdeckung fiel aber nur auf 31,0 %**
(887.268 von 2.866.590 Wortzeilen) – der Lauf deckte einen Bestands-
defekt auf, der nichts mit der Geometrie zu tun hat:

### Was der Volllauf aufdeckte: 18,3 % der Boxentexte sind Müll

Der Rückstand von 1.977.547 Wortzeilen ohne Geometrie verteilt sich
sehr ungleich:

| Defektklasse | Boxen | Seiten | Wortzeilen |
|---|---|---|---|
| Vision-Halluzination, >5.000 Zeichen | 67 | 67 | 1.873.951 |
| Literal `text` als gesamter Boxinhalt | 17.379 | 29 | 17.379 |
| Literal `table` als Boxinhalt | 1.478 | 794 | 1.478 |
| Platzhalter `[Region – keine Unterboxen erkannt]` | 65 | 65 | ~65 |
| **Summe defekt** | **18.989 (18,3 %)** | **922** | **≈1.893.000** |

* **67 Halluzinationsboxen** tragen **94,6 % des gesamten
  Geometrie-Rückstands**: bis zu 333.281 Zeichen desselben Satzes
  („The text is in the same font as the text in the original
  document.", Seite 595) – das Vision-Modell hat einmal halluziniert
  und der Backfill hat den Wortschatz in die Worttabelle zerlegt.
  Tesseract findet davon natürlich nichts am Kasten.
* **17.379 Mini-Boxen mit dem Literal `text`** (Seite 2438: 3.888 von
  3.892 Boxen, ein Feldname, der ins Ergebnis gerutscht ist) – die
  visuelle Prüfung zeigt, dass die Seite selbst heil ist: die zwei
  echten Textboxen tragen den Tabellentext, die Kästchen sind
  Struktur-Perlmutt ohne Inhalt.
* 65 `[Region…`-Platzhalter sind mit 35 Zeichen pro Box harmlos.

Bereinigt um alle Defektklassen liegt die Deckung des Laufs bei
**90,4 %** (880.187 von 973.542 Wortzeilen); auf Textseiten mit
normalem Wortumfang sogar bei **91,5 %**. Von den 124 Seiten unter 50 %
tragen 58 eine Defekt-Box; die anderen 66 (Formulare, Seiten mit
Tausenden Mini-Boxen wie 3237/2438) bleiben eine eigene offene
Frage. Der Lauf selbst meldet die Endzahl `ohne_zuordnung` weiterhin
ehrlich, statt sie zu verstecken – die Zahlen oben stammen aus der
Nachrechnung über `bboxes.text`-Länge und Literalinhalte.

**Konsequenz für die Kette:** die Worttabelle spiegelt diese
Defekt-Boxen wider – eine Suche nach „font" oder „original document"
liefert Treffer aus Halluzinationstext. Das ist ein eigener
Folgeschritt (Boxentexte prüfen/entsorgen, `words` bei Bedarf neu
aufbauen), kein Geometrie-Problem.

Die Größenhierarchie kommt sauber durch: Fließtext 9,7 pt,
Überschrift 18,6 pt, Kleindruck 6,2 pt (Seite 17), und die visuelle
Prüfung – Wortboxen aufs Seitenbild gezeichnet – sitzt auf beiden
Testseiten pixelgenau, einschließlich der Canvas-Seite 16.

### Was sonst noch auffiel

* **`left_pct`-Bug** (bewiesen, nicht Teil dieser Aufgabe): die
  Prozentwerte teilen 0-1000-Koordinaten durch die Pixel-Bildbreite,
  Ergebnisse bis 193,6 %. Werden sie gebraucht, gehören sie in einen
  eigenen Schritt.
* Seite 3237 ist kein Maßstab: Formular mit 3.697 Mini-Boxen; die
  Median-Seite hat 12 Boxen.
* `x_size` steht im `ocr_line`-`title` mit Leerzeichen und **ohne** `=`
  (`x_size 28.228174`); die Anführungszeichen in `title` sind gemischt
  ( `'` und `"` in derselben Ausgabe).

### Tests

* `tests/test_ocr/test_word_geometry.py` (22, neu): hOCR-Parser
  (Anführungszeichen, Leserichtung, Silbentrenn-Fusion, fehlende
  `x_wconf`/`x_size`), Zuordnung (equal/replace/delete), Raumwahl
  (Normalseite → A, Überlauf → S, Gleichstand → A, Umrechnung nach
  0-1000 und pt) und der Lauf mit gefälschtem Bild/hOCR: Marke nach
  Erfolg, Noop beim zweiten Lauf, Fehlerhafte Seite bleibt offen,
  Fortsetzung nach Abbruch, `--trocken`, `--zuruecksetzen`, Seite mit
  offener Box bleibt unmarkiert.
* `tests/test_core/test_migrations.py` (15): Schema nach `upgrade head`,
  Bestandszeilen überleben den Spaltenzusatz (Geometrie auf NULL),
  Downgrade entfernt Spalten und Marke.
* Vollsuite **706 grün**, 4 erwartete Alt-Fehler (`test_multibox_region`
  ×2, `test_pdf_splitter` ×2); `pre-commit` über alle geänderten Dateien
  grün.

## 15. Automatische Nachführung: die Läufe ohne Konsole (08.12.2026)

Die Produktiv-Instanz wird mit Portainer aus git gezogen und **hat keine
Konsole**, auf der man `python -m src.rotary_archiv.ocr.word_backfill`
tippen könnte. Was einmalig nach einem Update ansteht, muss deshalb in
der Routine stecken, die ohnehin beim Container-Start läuft – so wie die
Alembic-Migrationen, die `run_pending_migrations()` in `main.py`
beim Start ausführt und deren Zustand `/health` meldet.

### Was gebaut wurde

* **`src/rotary_archiv/core/datenlauf.py`** – dieselbe Kette, nur ohne
  Handarbeit:
  1. zweimal zählen, was offen ist (Boxen ohne Wortzeilen, Seiten ohne
     Geometrie) – bei „nichts offen" ist der Durchlauf ein Noop ohne
     Fortschrittslog;
  2. erst `word_backfill`, dann `word_geometry` (die Geometrie hängt an
     den Wortzeilen);
  3. Fehler werden ehrlich geloggt und die Routine läuft weiter – ein
     Fehlschlag des Backfills stoppt die Geometrie nicht, und ein
     Fehlschlag des ganzen Durchlaufs stoppt das Intervall nicht.
* **Start + periodisch:** beim App-Start und danach alle 30 Minuten
  (`AUTO_BACKFILL_INTERVAL_MIN`, `0` = nur beim Start). Der Lauf läuft
  in einem eigenen Thread hinter der API – der Geometrie-Lauf braucht
  auf der NAS Stunden und darf `/health` und den ersten Request nicht
  aufhalten. Eine Sperre verhindert, dass sich Intervall- und
  Startprüfung überschneiden.
* **Abschaltbar:** `AUTO_BACKFILL=false`; und bei fehlgeschlagener
  Migration (`MIGRATION_STATUS["ok"]`) startet gar nichts – ohne
  passendes Schema wären die Läufe zum Scheitern verurteilt.
* **Kein `--zuruecksetzen`:** ein Neuaufbau der Worttabelle bleibt eine
  bewusste Handentscheidung, nie ein Seiteneffekt des Startvorgangs.
* **Zwei Regeln für die Marken** (gegenüber dem ersten Entwurf geändert,
  nachdem die Reihenfolge im Betrieb gedacht wurde):
  * eine **neue Box** hat `words_extracted_at = NULL` und damit auch
    `words_geometry_at = NULL` – die Seite wird automatisch wieder
    offen, es braucht keine Zusatzlogik;
  * **eine Seite wird erst markiert, wenn keine Box mehr auf den
    Backfill wartet** (`word_geometry.py: _schreibe`). Sonst würde die
    Marke „alle Boxen dieser Seite haben ihre Geometrie" lügen und die
    später eintreffenden Wortzeilen der offenen Box bekämen nie eine
    Position. Die vorhandenen Wortzeilen kriegen ihre Position trotzdem
    – der nächste Lauf setzt sie ohnehin neu.
* **Tesseract im Image:** das Docker-Image enthielt nur `poppler-utils`.
  Ohne das Binary bliebe die Geometrie auf der NAS dauerhaft offen (keine
  Seite je markiert), deshalb jetzt `tesseract-ocr` mit `deu`/`eng`.
  Zusätzlich prüft `tesseract_da()` das Binary selbst, bevor ein Lauf
  anläuft – ohne Binary ein Log-Eintrag statt 3.700 Einzelfehlern.

### Konfiguration (`.env` / compose)

| Variable | Default | Bedeutung |
|---|---|---|
| `AUTO_BACKFILL` | `True` | Daten-Läufe ganz ausschalten |
| `AUTO_BACKFILL_INTERVAL_MIN` | `30` | Intervall in Minuten, `0` = nur beim Start |
| `AUTO_BACKFILL_WORKER` | `0` | `0` = `min(4, CPU-Kerne)` wie der CLI-Default |

### Tests und Echtdurchlauf

* `tests/test_core/test_datenlauf.py` (13, neu): Noop bei leerem Stand,
  Zählung, Reihenfolge Backfill → Geometrie, Tesseract-fehlt-Verhalten,
  Fehler des Backfills stoppt die Geometrie nicht, Sperre (zweiter
  Durchlauf wird übersprungen), Intervall-Schleife endet bei `0`,
  Worker-Defaults und die drei Fälle des Startup-Handlers.
* `test_word_geometry.py` +1: Seite mit offener Box bleibt unmarkiert.
* Echtdurchlauf gegen den Klon (alles markiert): `boxen_offen 0`,
  `seiten_offen 0` → Noop in 0,0 s, `tesseract_da(): True`.
* App-Start mit `TestClient`: Migrationen angewendet (`w0rdg30m3try`),
  `/health` 200, Daten-Lauf startet ohne Fehler und endet sauber.
* Vollsuite **706 grün** (4 bekannte Alt-Fehler).

Damit entfallen die Konsolenbefehle für das Deployment: ein `git pull`
in Portainer (bzw. ein Rebuild des Images, weil sich der Dockerfile
geändert hat) reicht – Migration, Backfill und Geometrie ziehen beim
Start selbst nach, die Probe mit `--seiten 20` war ein
Entwicklungsschritt.

Offen bleibt Punkt 5 der Entscheidungsvorlage (Go/No-Go) –
Nutzerentscheidung. Als eigener Schritt folgt die **Schriftfamilie**:
`x_size` deckt nur die Größe, Referenzglyphen für die Familie fehlen
weiterhin. Der Boxentext-Säuberungsschritt (18,3 % Müll, Abschnitt 14)
ist unabhängig davon nötig.
