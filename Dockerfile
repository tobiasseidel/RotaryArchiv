FROM python:3.11-slim

# Poppler für PDF-zu-Bild-Konvertierung, Tesseract für die automatischen
# Daten-Laeufe (Wort-Geometrie braucht hOCR ueber alle Seiten) und die
# Tesseract-OCR-Engine -- ohne das Binary bliebe die Geometrie auf der
# NAS dauerhaft offen, weil keine Seite je markiert wird.
RUN apt-get update && apt-get install -y --no-install-recommends \
    poppler-utils \
    tesseract-ocr \
    tesseract-ocr-deu \
    tesseract-ocr-eng \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

RUN mkdir -p /app/data/documents

CMD ["uvicorn", "src.rotary_archiv.main:app", "--host", "0.0.0.0", "--port", "8000"]
