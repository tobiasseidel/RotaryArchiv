"""Phase 0: Ground-Truth-Datensatz fuer den PoC aufbauen.

Zwei komplementaere Quellen:

1. **Born-digital (Dokument 15, ``ll_heft_13.pdf``)**
   Der PDF-Textlayer liefert pro Wort Text *und* Koordinaten
   (``pdftotext -bbox``). Ground Truth wird rein geometrisch ueber
   Ueberlappung mit der OCR-BBox gebildet -- ohne Textalignment, damit die
   spaetere Auswertung nicht zirkulaer wird.

2. **Gescannte Schreibmaschinenseiten (Rotary Protokolle)**
   Kein Textlayer, aber 2.085 manuell ``confirmed`` BBoxen. Damit lassen
   sich **bekannt korrekte** Boxen als Negativekontrolle benutzen: was das
   Verfahren dort als Fehler markiert, ist ein Fehlalarm.

   Der Datensatz enthaelt davon die 1695 aus den fuenf Dokumenten mit der
   hoechsten Ausbeute. Zusaetzlich zu diesen GT-Boxen liegen **alle**
   weiteren OCR-Boxen derselben Dokumenten im Datensatz (Kategorie
   ``unreviewed``/``rejected``): erst so zeigt die Overlay-Ansicht den
   echten Boxbestand einer Seite und kann die Seitenwahl darauf aufbauen.

Ausgaben (alle unter ``data/poc/textverify/``):

``dataset.json``
    Ground-Truth-Fixpunkt -- ausschliesslich Proben mit ``gt_text``,
    damit die Auswertung reproduzierbar bleibt, wenn sich die Datenbank
    aendert. Wird eingecheckt.
``boxes.json``
    vollstaendiger Boxbestand aller Seiten. Reiner Cache aus der DB,
    deshalb gitignored. Ohne ihn sieht die Overlay-Ansicht nur den
    geprueften Anteil einer Seite.
``page_text.json``
    Seitentext des LLM je Seite, fuer die Pruefung der ganzen Seite
    als eine Box. Ebenfalls gitignored.

Aufruf::

    venv/Scripts/python -m scripts.poc_textverify.dataset
"""

from __future__ import annotations

import io
import json
import sqlite3
import subprocess
import sys
from dataclasses import asdict, dataclass
from pathlib import Path
from xml.etree import ElementTree

from src.rotary_archiv.config import settings
from scripts.poc_textverify.coords import bbox_to_pixels
from scripts.poc_textverify.textalign import agreement, classify, is_placeholder

ROOT = Path(__file__).resolve().parents[2]
OUT_PATH = ROOT / "data" / "poc" / "textverify" / "dataset.json"
# Vollstaendiger Boxbestand: ALLE Boxen der Seiten, nicht nur die mit GT.
# Reiner Cache aus der Datenbank -- gitignored, weil er bei jeder
# Neuerzeugung 6 MB waechst, waehrend nur die Ground Truth fixiert sein
# muss. Ohne diese Datei zeigt die Overlay-Ansicht nur den geprueften
# Anteil einer Seite (siehe build_scan_samples()).
BOXES_PATH = ROOT / "data" / "poc" / "textverify" / "boxes.json"
# Seitentext des LLM je Seite -- fuer die Pruefung der ganzen Seite als
# eine Box: die Summe der Boxentexte deckt nur ab, was eingekastelt wurde.
PAGE_TEXT_PATH = ROOT / "data" / "poc" / "textverify" / "page_text.json"

# Dokument mit PDF-Textlayer + OCR-BBoxen
NATIVE_DOCUMENT_ID = 15

# Gescannte Protokolle. Hier landen **alle** OLLAMA_VISION-Boxen im
# Datensatz, nicht nur die bestaetigten -- warum, siehe build_scan_samples().
#
# Auswahl der Dokumente nach Ausbeute an manuell bestaetigten Boxen
# (Gesamtvorrat: 2085 in 13 Dokumenten):
#
#   Dok  5: 865   Dok  2: 255   Dok  9: 245   Dok  4: 169   Dok  3: 161
#   Dok  6: 126   Dok 14: 118   Dok  7:  63   Dok  8:  43   Rest: 40
#
# Die fuenf Dokumente mit den meisten bestaetigten Boxen decken 1695 (81 %) der
# gesamten Ground Truth ab. Die uebrigen Dokumente bringen kaum GT bei
# doppeltem Datensatzumfang (13154 statt 6683 Boxen), deshalb nicht dabei.
SCAN_DOCUMENT_IDS = (2, 3, 4, 5, 9)


@dataclass
class NativeWord:
    """Ein Wort aus dem PDF-Textlayer, in Pixelkoordinaten des OCR-Bildes."""

    text: str
    x1: float
    y1: float
    x2: float
    y2: float


@dataclass
class Sample:
    """Ein Datensatz-Eintrag: eine BBox mit Quelle und Referenz."""

    bbox_id: int
    document_id: int
    document_page_id: int
    pdf_page: int | None
    bbox_pixel: list[int] | None
    text: str
    gt_text: str | None
    gt_source: str  # native_word_overlap | manual_confirmed | none
    ref_sim: float | None
    category: str
    n_native_words: int = 0
    #: bbox_pixel, umgerechnet in Pixelkoordinaten (siehe coords.py)
    bbox_px: list[float] | None = None
    #: Masse des Bildes, auf das sich bbox_pixel bezieht (ocr_results)
    ocr_width: int | None = None
    ocr_height: int | None = None
    #: Winkel, mit dem DIESE Box beim OCR-Lauf begradigt wurde (bboxes.
    #: deskew_angle). Nicht DocumentPage.deskew_angle! Letzterer wurde
    #: z. T. nachtraeglich gemessen, waehrend das OCR ohne Deskew lief.
    deskew_angle: float | None = None


def _pdftotext() -> str:
    """Pfad zu pdftotext -- Projekt-bundled (Windows) oder im PATH (Linux)."""
    local = ROOT / "poppler-25.12.0" / "Library" / "bin" / "pdftotext.exe"
    if local.exists():
        return str(local)
    return "pdftotext"


def extract_native_words(
    pdf_path: Path, page_number: int
) -> tuple[list[NativeWord], float, float]:
    """Liefert native Wortboxen einer Seite in PDF-Punkt-Koordinaten.

    Rueckgabe: (Woerter, Seitenbreite_pt, Seitenhoehe_pt)
    """
    if not pdf_path.exists():
        return [], 0.0, 0.0

    import tempfile

    with tempfile.NamedTemporaryFile(suffix=".xml", delete=False) as tmp:
        out_path = Path(tmp.name)

    try:
        subprocess.run(
            [
                _pdftotext(),
                "-bbox",
                "-f",
                str(page_number),
                "-l",
                str(page_number),
                str(pdf_path),
                str(out_path),
            ],
            check=True,
            capture_output=True,
            timeout=120,
        )
        tree = ElementTree.parse(out_path)
    except (subprocess.SubprocessError, ElementTree.ParseError, OSError):
        return [], 0.0, 0.0
    finally:
        out_path.unlink(missing_ok=True)

    ns = {"x": "http://www.w3.org/1999/xhtml"}
    page = tree.find(".//x:page", ns)
    if page is None:
        return [], 0.0, 0.0

    width = float(page.get("width", 0))
    height = float(page.get("height", 0))

    words: list[NativeWord] = []
    for w in tree.findall(".//x:word", ns):
        text = (w.text or "").strip()
        if not text:
            continue
        try:
            words.append(
                NativeWord(
                    text=text,
                    x1=float(w.get("xMin", 0)),
                    y1=float(w.get("yMin", 0)),
                    x2=float(w.get("xMax", 0)),
                    y2=float(w.get("yMax", 0)),
                )
            )
        except ValueError:
            continue
    return words, width, height


def overlap_words(
    words: list[NativeWord],
    box_px: list[int] | str | None,
    scale_x: float,
    scale_y: float,
    min_ratio: float = 0.35,
) -> list[NativeWord]:
    """Native Woerter, die sich ausreichend mit der BBox ueberlappen.

    Kriterium: Flaechenschnitt / kleinere Flaeche >= ``min_ratio``.

    ``box_px`` muss **bereits Pixelkoordinaten** im Raum des OCR-Bildes
    sein -- nicht ``bboxes.bbox_pixel``! Letzteres liegt auf dem 0-1000-Raster
    und muss vorher ueber :func:`scripts.poc_textverify.coords.bbox_to_pixels`
    umgerechnet werden (siehe dort die Begruendung).

    ``box_px`` wird akzeptet als Liste/Tupel ``[x1,y1,x2,y2]`` oder als
    JSON-String in dieser Form.
    """
    if isinstance(box_px, str):
        try:
            box_px = json.loads(box_px)
        except (ValueError, TypeError):
            return []
    if not box_px or len(box_px) != 4:
        return []
    bx1, by1, bx2, by2 = (float(v) for v in box_px)
    bw = max(bx2 - bx1, 1.0)
    bh = max(by2 - by1, 1.0)

    hits: list[NativeWord] = []
    for w in words:
        # PDF-Punkt -> Pixel (PDFTop is oben, wie PIL/BBox)
        wx1, wy1 = w.x1 * scale_x, w.y1 * scale_y
        wx2, wy2 = w.x2 * scale_x, w.y2 * scale_y
        iw = max(0.0, min(wx2, bx2) - max(wx1, bx1))
        ih = max(0.0, min(wy2, by2) - max(wy1, by1))
        inter = iw * ih
        if inter <= 0:
            continue
        w_area = (wx2 - wx1) * (wy2 - wy1)
        if inter / max(min(w_area, bw * bh), 1.0) >= min_ratio:
            hits.append(w)
    return hits


def _connect() -> sqlite3.Connection:
    db_path = Path(
        settings.sqlite_path if hasattr(settings, "sqlite_path") else "rotary_archiv.db"
    )
    if not db_path.exists():
        db_path = ROOT / "rotary_archiv.db"
    con = sqlite3.connect(db_path)
    con.row_factory = sqlite3.Row
    return con


def build_native_samples(con: sqlite3.Connection) -> list[Sample]:
    """Datensaetze aus dem born-digital Dokument (geometrische Ground Truth).

    Bekannte Grenze: die Referenz besteht aus **allen** nativen Woertern, die
    sich mit der BBox ueberlappen, in Lesereihenfolge verkettet. Bei sehr
    breiten Boxen, die mehrere Spalten erfassen (Seite 94: Haupttext *und*
    Marginalspalte), mischt sich so fremder Text ein und die Aehnlichkeit
    faellt zu Unrecht ab. Betroffen ist 1 von 357 Boxen; als Massstab dient
    die Spalte ``n_native_words`` -- ein zweistelliger Wert ist ein Hinweis
    auf eine zu breite Box, nicht auf einen Erkennungsfehler.
    """
    doc = con.execute(
        "select id, filename, file_path from documents where id=?",
        (NATIVE_DOCUMENT_ID,),
    ).fetchone()
    if doc is None:
        print(f"WARN: Dokument {NATIVE_DOCUMENT_ID} nicht gefunden")
        return []
    pdf_path = Path(doc["file_path"].replace("\\", "/"))
    if not pdf_path.is_absolute():
        pdf_path = ROOT / pdf_path

    # BBoxen des LLM-generierten OCR-Laufs. Der Massstab weiter unten
    # braucht ausschliesslich die Masse DIESES Bildes (o.image_width/height).
    rows = con.execute(
        "select b.id, b.text, b.bbox_pixel, b.deskew_angle, "
        "o.document_page_id, o.image_width, o.image_height, p.page_number "
        "from bboxes b "
        "join ocr_results o on o.id = b.ocr_result_id "
        "join document_pages p on p.id = o.document_page_id "
        "where o.document_id=? and o.source='OLLAMA_VISION' and b.box_type='ocr' "
        "order by p.page_number, b.id",
        (NATIVE_DOCUMENT_ID,),
    ).fetchall()

    samples: list[Sample] = []
    page_cache: dict[int, tuple[list[NativeWord], float, float]] = {}

    for r in rows:
        page_no = r["page_number"]
        if page_no not in page_cache:
            page_cache[page_no] = extract_native_words(pdf_path, page_no)
        words, pt_w, pt_h = page_cache[page_no]

        # WICHTIG: bbox_pixel liegt im Koordinatenraum des OLLAMA_VISION-Bildes,
        # nicht im PDF_NATIVE-Raum. Die beiden haben grundverschiedene
        # Aufloesungen (Seite 1: 1000x734 vs. 2574x1890), also NIE die
        # NATIVE-Bildmasse fuer den Massstab nehmen.
        #
        # Zusaetzlich: bbox_pixel ist KEIN Pixelmass, sondern liegt auf dem
        # 0-1000-Raster -- erst bbox_to_pixels() liefert Pixel (coords.py).
        img_w, img_h = r["image_width"], r["image_height"]

        bbox_px: list[float] | None = None
        if not words or not pt_w or not img_w or not img_h:
            gt_text, gt_source, n_hits, hit_words = None, "none", 0, []
            ref_sim = None
        else:
            scale_x = img_w / pt_w
            scale_y = (img_h or 0) / pt_h if pt_h else scale_x
            bbox_px = bbox_to_pixels(json.loads(r["bbox_pixel"]), img_w, img_h)
            hit_words = overlap_words(words, bbox_px, scale_x, scale_y)
            if hit_words:
                gt_text = " ".join(w.text for w in hit_words)
                gt_source = "native_word_overlap"
                n_hits = len(hit_words)
                ref_sim = agreement(r["text"] or "", gt_text, spaced=True)
            else:
                gt_text, gt_source, n_hits, ref_sim = None, "none", 0, None

        samples.append(
            Sample(
                bbox_id=r["id"],
                document_id=NATIVE_DOCUMENT_ID,
                document_page_id=r["document_page_id"],
                pdf_page=page_no,
                bbox_pixel=json.loads(r["bbox_pixel"]) if r["bbox_pixel"] else None,
                text=r["text"] or "",
                gt_text=gt_text,
                gt_source=gt_source,
                ref_sim=ref_sim,
                category=classify(r["text"] or "", ref_sim),
                n_native_words=n_hits,
                bbox_px=[round(v, 2) for v in bbox_px] if bbox_px else None,
                ocr_width=img_w,
                ocr_height=img_h,
                deskew_angle=r["deskew_angle"],
            )
        )
    return samples


def build_scan_samples(con: sqlite3.Connection) -> list[Sample]:
    """**Alle** OCR-BBoxen der gescannten Dokumente, nicht nur die bestaetigten.

    Warum alle Boxen: der Runner stellt Seiten zusammen und zeichnet sie in
    die Overlay-Ansicht. Lagen nur ``confirmed``-Boxen im Datensatz, zeigte
    die Anzeige jeweils nur den geprueften Anteil einer Seite -- Seite 43
    hat in der Datenbank 18 Boxen, im Datensatz waren es 2. Die Folge war
    die Fehlinterpretation, das LLM erkenne dort fast nichts: ein Artefakt
    der Auswahl, nicht der Erkennung. Erst mit dem vollstaendigen
    Boxbestand lassen sich Seiten auch repraesentativ auswaehlen.

    Ground Truth entsteht ausschliesslich bei ``review_status='confirmed'``
    (von Hand geprueft). ``auto_confirmed`` wird **nicht** verwendet: der
    Status stammt aus zwei Quellen und ist aus der Datenbank nicht
    unterscheidbar -- ``bbox_ocr.py`` setzt ihn, wenn Tesseract und
    LLM-Text uebereinstimmen (fuer unsere Pruefung zirkulaer),
    ``job_processor.py``, wenn ein LLM-Sichtlauf die Box freigibt.

    ``rejected`` bekommt eine eigene Kategorie: als problematisch markiert,
    aber ohne korrigierten Text -- fuer die Kalibrierung ebenfalls
    unbrauchbar, fuer die Anzeige aber interessant.
    """
    placeholders = ",".join("?" * len(SCAN_DOCUMENT_IDS))
    rows = con.execute(
        f"select b.id, b.text, b.bbox_pixel, b.deskew_angle, b.review_status, "
        f"o.document_id, o.document_page_id, "
        f"o.image_width, o.image_height, p.page_number "
        f"from bboxes b "
        f"join ocr_results o on o.id = b.ocr_result_id "
        f"join document_pages p on p.id = o.document_page_id "
        f"where b.box_type='ocr' and o.source='OLLAMA_VISION' "
        f"and o.document_id in ({placeholders}) "
        f"order by o.document_id, p.page_number, b.id",
        SCAN_DOCUMENT_IDS,
    ).fetchall()

    samples: list[Sample] = []
    for r in rows:
        text = r["text"] or ""
        status = r["review_status"]
        gt = status == "confirmed"

        if is_placeholder(text):
            category = "placeholder"
        elif gt:
            category = "ok_known_correct"
        elif status == "rejected":
            category = "rejected"
        else:
            category = "no_gt"

        bbox_px = None
        if r["bbox_pixel"] and r["image_width"] and r["image_height"]:
            try:
                bbox_px = [
                    round(v, 2)
                    for v in bbox_to_pixels(
                        json.loads(r["bbox_pixel"]),
                        r["image_width"],
                        r["image_height"],
                    )
                ]
            except ValueError:
                bbox_px = None
        samples.append(
            Sample(
                bbox_id=r["id"],
                document_id=r["document_id"],
                document_page_id=r["document_page_id"],
                pdf_page=r["page_number"],
                bbox_pixel=json.loads(r["bbox_pixel"]) if r["bbox_pixel"] else None,
                text=text,
                gt_text=text if gt else None,
                gt_source="manual_confirmed" if gt else "none",
                ref_sim=1.0 if gt else None,
                category=category,
                bbox_px=bbox_px,
                ocr_width=r["image_width"],
                ocr_height=r["image_height"],
                deskew_angle=r["deskew_angle"],
            )
        )
    return samples


def build_page_texts(con: sqlite3.Connection) -> dict[int, str]:
    """Vollstaendiger Seitentext des LLM je Seite (``ocr_results.text``).

    Noetig, um die **ganze Seite als eine Box** pruefen zu koennen: die
    Summe der Boxentexte deckt nur ab, was das LLM auch eingekastelt hat.
    Die Differenz zum Tesserakt-Lesefluss auf der ganzen Seite ist genau
    der Teil, den keine BBox abdeckt -- die Situation, die bei sehr
    sparsamen Seiten wie 69 auftritt.

    Ergebnis landet in :data:`PAGE_TEXT_PATH` (gitignored).
    """
    placeholders = ",".join("?" * len(SCAN_DOCUMENT_IDS))
    rows = con.execute(
        f"select document_page_id, text from ocr_results "
        f"where source='OLLAMA_VISION' and document_id in ({placeholders}) "
        f"order by id",
        SCAN_DOCUMENT_IDS,
    ).fetchall()
    page_texts = {r["document_page_id"]: r["text"] or "" for r in rows}

    native = con.execute(
        "select document_page_id, text from ocr_results "
        "where source='OLLAMA_VISION' and document_id=? order by id",
        (NATIVE_DOCUMENT_ID,),
    ).fetchall()
    page_texts.update({r["document_page_id"]: r["text"] or "" for r in native})
    return page_texts


def main() -> int:
    con = _connect()
    print("Baue Datensaetze ...")

    native = build_native_samples(con)
    print(f"  born-digital (Dokument {NATIVE_DOCUMENT_ID}): {len(native)} Boxen")

    scans = build_scan_samples(con)
    n_gt = sum(1 for s in scans if s.gt_source == "manual_confirmed")
    print(
        f"  Scans (Doks {','.join(str(d) for d in SCAN_DOCUMENT_IDS)}): "
        f"{len(scans)} Boxen, davon {n_gt} manuell bestaetigt (Ground Truth)"
    )

    page_texts = build_page_texts(con)
    print(f"  Seitentexte des LLM:                {len(page_texts)} Seiten")

    # Dokumentpfade als eigene Tabelle im Datensatz, damit der Runner ohne
    # Datenbank auskommt (die DB selbst liegt nicht im Repo).
    all_samples = native + scans
    documents: dict[str, str] = {}
    for did in sorted({s.document_id for s in all_samples}):
        row = con.execute(
            "select file_path from documents where id=?", (did,)
        ).fetchone()
        if row and row["file_path"]:
            documents[str(did)] = row["file_path"].replace("\\", "/")
    con.close()

    # Zwei Ziele, zwei Dateien:
    #
    # dataset.json  = Ground-Truth-Fixpunkt. Nur Proben mit gt_text, damit
    #                 die Auswertung reproduzierbar bleibt, wenn sich die
    #                 Datenbank aendert. Wird eingecheckt (rund 2 MB).
    # boxes.json    = der *vollstaendige* Boxbestand aller Seiten, damit
    #                 die Overlay-Ansicht und die Seitenwahl den echten
    #                 Zustand zeigen. Reiner Cache aus der DB, weshalb er
    #                 gitignored bleibt (rund 6 MB).
    #
    # Beide entstehen im selben Lauf und sind deshalb konsistent; der
    # Runner nimmt boxes.json, falls vorhanden, sonst dataset.json.
    gt_samples = [s for s in all_samples if s.gt_text is not None]

    stats_gt: dict[str, int] = {}
    for s in gt_samples:
        stats_gt[s.category] = stats_gt.get(s.category, 0) + 1
    stats_all: dict[str, int] = {}
    for s in all_samples:
        stats_all[s.category] = stats_all.get(s.category, 0) + 1

    # Seitenpool: die Auswahl der Testseiten muss sich auf den *echten*
    # Boxbestand stuetzen, deshalb hier und nicht nur ueber die GT-Proben.
    pages: dict[int, int] = {}
    for s in all_samples:
        pages[s.document_page_id] = s.document_id
    per_doc: dict[str, int] = {}
    for doc_id in pages.values():
        key = str(doc_id)
        per_doc[key] = per_doc.get(key, 0) + 1

    common = {
        "poc": "textverify",
        "phase": 0,
        "description": "Ground-Truth-Datensatz fuer pixelgenaue OCR-Nachpruefung",
        "sources": {
            "native_word_overlap": (
                "PDF-Textlayer von ll_heft_13.pdf, geometrisch per "
                "pdftotext -bbox ueberlappungsbasiert zugeordnet"
            ),
            "manual_confirmed": (
                "Manuell im Review bestaetigte BBoxen der gescannten "
                "Rotary-Protokolle (bekannt korrekt -> Negativekontrolle)"
            ),
            "none": (
                "Box ohne Ground Truth. Kategorie 'no_gt' = noch nicht "
                "geprueft, 'rejected' = als falsch markiert, aber ohne "
                "korrigierten Text. auto_confirmed wird NICHT als GT "
                "verwendet (zirkulaer bzw. LLM-prueft-sich-selbst)"
            ),
        },
        "coordinates": {
            "bbox_pixel": "0-1000-Raster je Achse, NICHT Pixel",
            "bbox_px": (
                "bbox_pixel / 1000 * (ocr_results.image_width, image_height), "
                "siehe scripts/poc_textverify/coords.py"
            ),
            "ocr_width/ocr_height": (
                "Masse des Bildes, das das OCR-LLM sah; bbox_px liegt hierin"
            ),
            "deskew_angle": (
                "bboxes.deskew_angle = tatsaechlich beim OCR angewandter "
                "Winkel. NICHT DocumentPage.deskew_angle verwenden -- der "
                "wurde z. T. nachtraeglich gemessen (siehe wordloc.py)"
            ),
        },
        "documents": documents,
        "scan_document_ids": list(SCAN_DOCUMENT_IDS),
        "native_document_id": NATIVE_DOCUMENT_ID,
    }

    payload = {
        **common,
        "kind": "ground_truth",
        "note": (
            "Nur Proben mit gt_text. Vollstaendiger Boxbestand aller "
            "Seiten in boxes.json (gitignored, aus der DB regenerierbar)."
        ),
        "n_samples": len(gt_samples),
        "stats": stats_gt,
        "samples": [asdict(s) for s in gt_samples],
    }

    boxes_payload = {
        **common,
        "kind": "all_boxes",
        "note": (
            "Alle OLLAMA_VISION-Boxen der Dokumente "
            f"{','.join(str(d) for d in SCAN_DOCUMENT_IDS)} und {NATIVE_DOCUMENT_ID} "
            "-- Grundlage der Overlay-Ansicht und der Seitenwahl. "
            "Cache aus der Datenbank, nicht eingecheckt."
        ),
        "n_samples": len(all_samples),
        "n_pages": len(pages),
        "pages_per_document": per_doc,
        "stats": stats_all,
        "samples": [asdict(s) for s in all_samples],
    }

    OUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    OUT_PATH.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    BOXES_PATH.write_text(
        json.dumps(boxes_payload, ensure_ascii=False), encoding="utf-8"
    )
    # Seitentexte separat: nicht Teil der Ground Truth, nicht eingecheckt.
    PAGE_TEXT_PATH.write_text(
        json.dumps(page_texts, ensure_ascii=False), encoding="utf-8"
    )

    def mb(path: Path, note: str) -> str:
        return f"    {path.name:<16} {path.stat().st_size / 1048576:>5.1f} MB  {note}"

    print(f"\nGeschrieben: {OUT_PATH.parent}")
    print(mb(OUT_PATH, "Ground-Truth-Fixpunkt (eingecheckt)"))
    print(mb(BOXES_PATH, "vollstaendiger Boxbestand (gitignored)"))
    print(mb(PAGE_TEXT_PATH, "Seitentexte des LLM (gitignored)"))

    print(f"\nGround Truth ({len(gt_samples)} Proben):")
    for k in sorted(stats_gt, key=lambda x: -stats_gt[x]):
        print(f"  {k:>22}: {stats_gt[k]:>4}")

    print(f"\nBoxbestand ({len(all_samples)} Boxen auf {len(pages)} Seiten):")
    for k in sorted(stats_all, key=lambda x: -stats_all[x]):
        print(f"  {k:>22}: {stats_all[k]:>4}")

    print(f"\nSeitenpool ({len(pages)} Seiten):")
    print(f"  {'Dok':>5} {'Seiten':>7} {'Anteil':>8}")
    for doc in sorted(per_doc, key=lambda d: -per_doc[d]):
        print(f"  {doc:>5} {per_doc[doc]:>7} {per_doc[doc] / len(pages) * 100:>7.1f}%")
    return 0


if __name__ == "__main__":
    if not sys.stdout.encoding or sys.stdout.encoding.lower() != "utf-8":
        sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8")
    raise SystemExit(main())
