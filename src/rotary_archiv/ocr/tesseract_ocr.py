"""
Tesseract OCR Wrapper für Text-Extraktion aus Bildern
"""

import logging
from pathlib import Path
import time

try:
    from PIL import Image
    import pytesseract

    TESSERACT_AVAILABLE = True
except ImportError:
    TESSERACT_AVAILABLE = False
    pytesseract = None
    Image = None

from src.rotary_archiv.config import settings

logger = logging.getLogger(__name__)


class TesseractOCR:
    """Tesseract OCR Wrapper"""

    def __init__(self):
        """Initialisiere Tesseract OCR"""
        if not TESSERACT_AVAILABLE:
            logger.warning(
                "pytesseract oder PIL nicht verfügbar. Tesseract OCR wird nicht funktionieren."
            )
            return

        # Setze Tesseract-Pfad falls konfiguriert
        if settings.tesseract_cmd and settings.tesseract_cmd != "tesseract":
            pytesseract.pytesseract.tesseract_cmd = settings.tesseract_cmd

    def extract_text_from_image(
        self, image_path: str | Path, language: str = "deu+eng"
    ) -> dict:
        """
        Extrahiere Text aus Bild mit Tesseract OCR

        Args:
            image_path: Pfad zur Bilddatei
            language: Sprache für OCR (Standard: "deu+eng")

        Returns:
            Dict mit:
            - text: Extrahierter Text
            - confidence: Durchschnittliche Confidence (0-100)
            - processing_time_ms: Verarbeitungszeit in Millisekunden
            - error: Fehlermeldung (falls vorhanden)
        """
        if not TESSERACT_AVAILABLE:
            return {
                "text": "",
                "confidence": None,
                "processing_time_ms": 0,
                "error": "Tesseract OCR nicht verfügbar. Bitte pytesseract installieren.",
            }

        image_path_obj = Path(image_path)
        if not image_path_obj.exists():
            return {
                "text": "",
                "confidence": None,
                "processing_time_ms": 0,
                "error": f"Bilddatei nicht gefunden: {image_path}",
            }

        try:
            start_time = time.time()

            # Lade Bild
            image = Image.open(image_path_obj)

            # OCR mit Tesseract
            # Verwende --psm 6 für einheitlichen Textblock (gut für einzelne BBoxes)
            custom_config = r"--psm 6 -l " + language

            # Extrahiere Text
            text = pytesseract.image_to_string(image, config=custom_config)

            # Extrahiere Confidence-Daten
            data = pytesseract.image_to_data(
                image, config=custom_config, output_type=pytesseract.Output.DICT
            )

            # Berechne durchschnittliche Confidence
            confidences = [
                int(conf) for conf in data["conf"] if int(conf) > 0
            ]  # Ignoriere -1 (keine Confidence)
            avg_confidence = (
                sum(confidences) / len(confidences) if confidences else None
            )

            processing_time_ms = int((time.time() - start_time) * 1000)

            return {
                "text": text.strip(),
                "confidence": avg_confidence / 100.0
                if avg_confidence
                else None,  # Normalisiere zu 0-1
                "processing_time_ms": processing_time_ms,
                "error": None,
            }

        except Exception as e:
            logger.error(
                f"Fehler bei Tesseract OCR für {image_path}: {e}", exc_info=True
            )
            return {
                "text": "",
                "confidence": None,
                "processing_time_ms": 0,
                "error": str(e),
            }

    def extract_text_from_image_object(
        self, image: Image.Image, language: str = "deu+eng"
    ) -> dict:
        """
        Extrahiere Text aus PIL Image-Objekt mit Tesseract OCR

        Args:
            image: PIL Image-Objekt
            language: Sprache für OCR (Standard: "deu+eng")

        Returns:
            Dict mit text, confidence, processing_time_ms, error
        """
        if not TESSERACT_AVAILABLE:
            return {
                "text": "",
                "confidence": None,
                "processing_time_ms": 0,
                "error": "Tesseract OCR nicht verfügbar. Bitte pytesseract installieren.",
            }

        try:
            start_time = time.time()

            # OCR mit Tesseract
            custom_config = r"--psm 6 -l " + language

            # Extrahiere Text
            text = pytesseract.image_to_string(image, config=custom_config)

            # Extrahiere Confidence-Daten
            data = pytesseract.image_to_data(
                image, config=custom_config, output_type=pytesseract.Output.DICT
            )

            # Berechne durchschnittliche Confidence
            confidences = [int(conf) for conf in data["conf"] if int(conf) > 0]
            avg_confidence = (
                sum(confidences) / len(confidences) if confidences else None
            )

            processing_time_ms = int((time.time() - start_time) * 1000)

            return {
                "text": text.strip(),
                "confidence": avg_confidence / 100.0 if avg_confidence else None,
                "processing_time_ms": processing_time_ms,
                "error": None,
            }

        except Exception as e:
            logger.error(f"Fehler bei Tesseract OCR: {e}", exc_info=True)
            return {
                "text": "",
                "confidence": None,
                "processing_time_ms": 0,
                "error": str(e),
            }

    def extract_words(
        self, image: Image.Image, language: str = "deu+eng", psm: int = 6
    ) -> dict:
        """
        Extrahiere Einzelwörter samt Pixelboxen aus einem PIL-Image.

        Ergänzt die vorhandenen Methoden, die nur Text und Mittelwert
        zurückgeben - die Wortkoordinaten aus ``image_to_data()`` wurden
        bisher verworfen.

        Args:
            image: PIL Image-Objekt
            language: Sprache für OCR (Standard: "deu+eng")
            psm: Tesseract Page Segmentation Mode. 6 entspricht den
                vorhandenen Methoden (einheitlicher Textblock), 3 ist für
                ganze Seiten mit Spaltenumbrüchen geeigneter.

        Returns:
            Dict mit:
            - words: Liste von {"text", "conf", "box", "block", "par", "line"}
                in Pixelkoordinaten des übergebenen Bildes,
                ``box = [x1, y1, x2, y2]``
            - confidence: Durchschnittliche Confidence der Wörter (0-1),
                None wenn kein Wort mit Confidence gefunden wurde
            - n_words: Anzahl der Wörter
            - processing_time_ms: Verarbeitungszeit in Millisekunden
            - error: Fehlermeldung (falls vorhanden)

        Hinweis zur Skala: Tesseract liefert ``conf`` als 0-100. Wie im Rest
        dieser Klasse wird hier auf 0-1 normalisiert, damit ``words[*]["conf"]``
        und ``confidence`` direkt vergleichbar sind.
        """
        if not TESSERACT_AVAILABLE:
            return {
                "words": [],
                "confidence": None,
                "n_words": 0,
                "processing_time_ms": 0,
                "error": "Tesseract OCR nicht verfügbar. Bitte pytesseract installieren.",
            }

        try:
            start_time = time.time()

            custom_config = f"--psm {psm} -l {language}"
            data = pytesseract.image_to_data(
                image, config=custom_config, output_type=pytesseract.Output.DICT
            )

            words: list[dict] = []
            confidences: list[float] = []
            for i, raw_text in enumerate(data["text"]):
                # Level 5 = Wort; alles andere (Zeile, Block) hat conf -1
                if int(data["level"][i]) != 5:
                    continue
                text = str(raw_text).strip()
                if not text:
                    continue

                conf = int(data["conf"][i])
                if conf < 0:
                    continue
                conf_norm = conf / 100.0

                left, top = int(data["left"][i]), int(data["top"][i])
                width, height = int(data["width"][i]), int(data["height"][i])
                if width <= 0 or height <= 0:
                    continue

                words.append(
                    {
                        "text": text,
                        "conf": conf_norm,
                        "box": [left, top, left + width, top + height],
                        "block": int(data["block_num"][i]),
                        "par": int(data["par_num"][i]),
                        "line": int(data["line_num"][i]),
                    }
                )
                confidences.append(conf_norm)

            processing_time_ms = int((time.time() - start_time) * 1000)

            return {
                "words": words,
                "confidence": (
                    sum(confidences) / len(confidences) if confidences else None
                ),
                "n_words": len(words),
                "processing_time_ms": processing_time_ms,
                "error": None,
            }

        except Exception as e:
            logger.error(f"Fehler bei Tesseract Wortextraktion: {e}", exc_info=True)
            return {
                "words": [],
                "confidence": None,
                "n_words": 0,
                "processing_time_ms": 0,
                "error": str(e),
            }

    def extract_hocr(self, image: Image.Image, language: str = "deu+eng") -> dict:
        """
        Ein Tesseract-Lauf als hOCR-Dokument (Rohstring, ohne Auswertung).

        Der Geometrie-Lauf braucht aus **einem** Lauf zwei Auskuenfte: die
        Position jedes Wortes und die Schriftgroesse seiner Zeile (hOCR
        ``x_size``, pro Zeile, in Pixeln der Eingabe). Ein zweiter Lauf nur
        fuer die Groesse wuerde die Laufzeit verdoppeln -- gemessen 2,4 s je
        Seite, ueber alle 3.769 Seiten rund 2,5 Stunden mit einem Worker.

        Bewusst **ohne** ``--psm``-Flag: die Seitensegmentierung laeuft auf
        Automatik (Tesseract-Standard), exakt wie in den Messungen, die
        diese Funktion freigegeben haben. ``extract_words`` nutzt dagegen
        ``--psm 6`` -- die beiden Laeufe liefern unterschiedliche Boxen und
        sind nicht austauschbar.

        Args:
            image: PIL Image-Objekt
            language: Sprache fuer OCR (Standard: "deu+eng")

        Returns:
            Dict mit:
            - hocr: Rohes hOCR-Dokument als String (leer bei Fehler)
            - processing_time_ms: Verarbeitungszeit in Millisekunden
            - error: Fehlermeldung (falls vorhanden)
        """
        if not TESSERACT_AVAILABLE:
            return {
                "hocr": "",
                "processing_time_ms": 0,
                "error": "Tesseract OCR nicht verfügbar. Bitte pytesseract installieren.",
            }

        try:
            start_time = time.time()
            hocr = pytesseract.run_and_get_output(
                image, "hocr", lang=language, config=""
            )
            return {
                "hocr": hocr,
                "processing_time_ms": int((time.time() - start_time) * 1000),
                "error": None,
            }
        except Exception as e:
            logger.error(f"Fehler bei Tesseract hOCR-Lauf: {e}", exc_info=True)
            return {"hocr": "", "processing_time_ms": 0, "error": str(e)}
