"""
Konfiguration für RotaryArchiv
"""

from pydantic import AliasChoices, Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Application Settings"""

    # Database
    postgres_host: str = "localhost"
    postgres_port: int = 5432
    postgres_db: str = "rotary_archiv"
    postgres_user: str = "rotary_user"
    postgres_password: str = "change_me"

    # Triple Store (Fuseki oder lokale Datei)
    fuseki_host: str = "localhost"
    fuseki_port: int = 3030
    fuseki_dataset: str = "rotary_archiv"
    # Pfad zu einer Turtle-Datei für persistenten lokalen Triplestore (wenn nicht Fuseki).
    # Bei None: nur In-Memory (Daten gehen bei Neustart verloren).
    triplestore_path: str | None = "./data/triplestore.ttl"

    # File Storage
    documents_path: str = "./data/documents"
    image_cache_path: str = "./data/image_cache"
    image_cache_sizes: str = "64,128,256,512"
    image_cache_max_source_bytes: int = 20 * 1024 * 1024
    scans_path: str = (
        "/app/scans"  # Pfad zu extrahierten Seiten-Bildern (Docker-Volume)
    )

    # OCR
    tesseract_cmd: str = "tesseract"
    poppler_path: str | None = (
        None  # Pfad zu Poppler (z.B. "./poppler/bin" oder "C:/poppler/bin")
    )
    pdf_extraction_dpi: int = 200  # DPI für PDF-zu-Bild-Konvertierung (niedriger = schneller, weniger Speicher)
    pdf_extraction_batch_size: int = 50  # Anzahl Seiten pro Batch für große PDFs
    debug_save_bbox_crops: bool = False  # Speichere ausgeschnittene BBoxes für Debugging (z.B. .env: DEBUG_SAVE_BBOX_CROPS=true)
    debug_bbox_crops_path: str = "./data/debug/bbox_crops"  # Pfad für Debug-BBox-Bilder
    tesseract_enabled: bool = (
        False  # Tesseract OCR einbeziehen (z.B. .env: TESSERACT_ENABLED=true)
    )
    ollama_base_url: str = Field(
        default="http://localhost:11434",
        validation_alias=AliasChoices("ollama_base_url", "ollama_api_base"),
    )
    ollama_api_token: str = Field(
        default="",
        validation_alias=AliasChoices("ollama_api_token", "ollama_token"),
    )
    ollama_vision_model: str = "deepseek-ocr:latest"  # Standard: deepseek-ocr:latest, kann über .env überschrieben werden
    ollama_gpt_model: str = (
        "gpt-oss:20b"  # Standard: gpt-oss:20b, kann über .env überschrieben werden
    )
    ollama_timeout_seconds: int = 3600  # Timeout für Ollama-Requests in Sekunden (Standard: 60 Minuten, für Background-Jobs)

    # Wikidata
    wikidata_api_url: str = "https://www.wikidata.org/w/api.php"
    wikidata_sparql_url: str = "https://query.wikidata.org/sparql"

    # FastAPI
    api_host: str = "0.0.0.0"
    api_port: int = 8000
    debug: bool = True
    # Öffentliche Basis-URL (z. B. ``https://archiv.example.org``) -- wird in
    # die CORS-Whitelist aufgenommen. Leer = nur localhost-Entwicklung.
    public_origin: str = ""
    # True: ausschließlich HTTPS akzeptieren. Das Session-Cookie bekommt dann
    # ``secure``, und Klartext-Anfragen werden auf https weitergeleitet.
    # Voraussetzung: ein Reverse Proxy davor, der ``X-Forwarded-Proto: https``
    # setzt. Ohne TLS dahinter ist die Instanz damit unerreichbar -- Absicht.
    https_only: bool = False
    # ``/docs``, ``/redoc``, ``/openapi.json``: None = folgt ``debug``
    # (Entwicklung an, Produktivbetrieb aus), True/False erzwingt den Wert.
    api_docs: bool | None = None

    # Quality Metrics - Dichte-Schwellenwerte (Zeichen/1000px)
    density_green_min: float = 3.5  # Ab diesem Wert: grün (optimal)
    density_green_max: float = 6.0  # Bis zu diesem Wert: grün (optimal)
    density_orange_min: float = 2.0  # Ab diesem Wert: orange (akzeptabel)
    density_orange_max: float = 10.0  # Bis zu diesem Wert: orange (akzeptabel)
    # < density_orange_min oder > density_orange_max: rot (problematisch)

    # OCR-Sichtung (LLM) - Fallback wenn keine DB-Settings
    auto_sight_black_pc_min: float = 18
    auto_sight_black_pc_max: float = 35
    auto_sight_threshold: float = 0.85

    # Mehrstufige Re-Erkennung persistente Regionen
    re_recognize_coverage_threshold: float = (
        0.85  # Abbruch wenn coverage_ratio >= Schwellwert
    )
    re_recognize_max_stages: int = 4  # Maximale Anzahl Stufen (0..3)
    re_recognize_dpi_stage1: int = 300  # DPI für Stufe 1 (höhere Auflösung)
    # Resize-Limits für Ollama Vision beim Re-Recognize (Stufe 3: größeres Bild ans Modell).
    # Warum Resize: Das Vision-Modell (z. B. DeepSeek-OCR) hat ein begrenztes Context-Window (z. B. 8K).
    # Große Bilder werden als Base64 gesendet; zu viele Pixel führen zu Fehlern oder Timeout.
    # Daher werden Bilder oberhalb bestimmter Dimensionen/Dateigröße verkleinert.
    # Trade-off: Kleineres Bild = weniger Detail, schlechtere Erkennung bei feiner Schrift.
    # Größeres Bild = bessere Erkennung, aber höheres Risiko für Context-Limit-Fehler und mehr Speicher/Latenz.
    # max_size = maximale Kantenlänge in Pixel (Breite und Höhe); max_size_mb = maximale Dateigröße in MB.
    # Überschreitung einer der Grenzen löst Verkleinerung (LANCZOS) aus.
    # Für Re-Recognize können höhere Limits gewählt werden (z. B. 1500 px, 4 MB), um mehr Detail zu senden.
    re_recognize_ollama_max_size: int = 1500  # max. Kantenlänge Pixel für Re-Recognize
    re_recognize_ollama_max_size_mb: float = 4.0  # max. Dateigröße MB für Re-Recognize
    # Korrekturfaktor X-Richtung: Ollama/Vision liefert oft zu schmale Boxen (z. B. 1/0.7 ≈ 1.43).
    re_recognize_bbox_x_stretch: float = 1.0 / 0.7

    sqlite_path: str = "./rotary_archiv.db"  # Pfad zur SQLite-DB

    # Uploads: harte Obergrenze, damit ein einzelner Request nicht den
    # Speicher sprengt. Muss zum client_max_body_size der Proxys passen
    # (nginx-frontend.conf und NPM: 512m).
    max_upload_bytes: int = 512 * 1024 * 1024

    # Gleichzeitige Preview-Renderings (PDF -> Bild). Eigener kleiner
    # Threadpool, damit viele Seiten-Thumbnails nicht den allgemeinen
    # FastAPI-Threadpool belegen und /auth/me & Co. haengen bleiben.
    preview_render_workers: int = 2

    # Reverse-Proxy-Vertrauen fuer X-Forwarded-For/Proto: nur Verbindungen
    # von diesen Adressen duerfen Client-IP-Header setzen. Standard sind
    # Loopback und die Docker-Brueckennetze (dort laufen NPM und der innere
    # nginx). Direkte LAN-Clients auf Port 8085 sind NICHT vertrauenswuerdig
    # und koennen die Rate-Limit-IP damit nicht faelschen.
    trusted_proxies: str = "127.0.0.1,::1,172.16.0.0/12"

    # Automatische Daten-Laeufe (Wort-Backfill + Wort-Geometrie).
    #
    # Die Produktiv-Instanz wird mit Portainer aus git gezogen und hat keine
    # Konsole, auf der man `python -m ...` tippen koennte. Deshalb zieht
    # dieselbe Routine wie die Alembic-Migrationen beim Start nach, was
    # offen ist, und prueft danach im Intervall nach (neue Boxen vom
    # Worker). Beide Laeufe sind zustandsagnostisch: sie stoppen selbst,
    # wenn nichts offen ist, und sind beliebig oft ausfuehrbar.
    auto_backfill: bool = True  # .env: AUTO_BACKFILL=false
    auto_backfill_interval_min: int = (
        30  # 0 = nur beim Container-Start pruefen, nicht periodisch
    )
    auto_backfill_worker: int = 0  # 0 = min(4, CPU-Kerne), wie der CLI-Default

    @property
    def database_url(self) -> str:
        """Database Connection URL (PostgreSQL oder SQLite)"""
        # Fallback zu SQLite wenn PostgreSQL nicht verfügbar
        use_sqlite = self.postgres_host == "sqlite" or not self.postgres_host
        if use_sqlite:
            return f"sqlite:///{self.sqlite_path}"
        return (
            f"postgresql://{self.postgres_user}:{self.postgres_password}"
            f"@{self.postgres_host}:{self.postgres_port}/{self.postgres_db}"
        )

    @property
    def ollama_headers(self) -> dict[str, str]:
        """HTTP-Header für Ollama-API-Anfragen (inkl. Bearer-Token wenn gesetzt)."""
        headers: dict[str, str] = {}
        if self.ollama_api_token:
            headers["Authorization"] = f"Bearer {self.ollama_api_token}"
        return headers

    @property
    def ollama_chat_endpoint(self) -> str:
        """Gibt den vollständigen Chat-Endpoint zurück.

        Erkennt automatisch OpenAI-kompatible Proxies (LiteLLM etc.)
        anhand der base_url:
        - Ends mit /v1 → OpenAI-Format (/chat/completions)
        - Sonst → Ollama-Format (/api/chat)
        """
        base = self.ollama_base_url.rstrip("/")
        if base.endswith("/v1"):
            return f"{base}/chat/completions"
        return f"{base}/api/chat"

    @property
    def is_openai_compatible(self) -> bool:
        """Prüft ob die base_url auf einen OpenAI-kompatiblen Proxy zeigt."""
        return self.ollama_base_url.rstrip("/").endswith("/v1")

    @staticmethod
    def extract_chat_content(data: dict) -> str:
        """Extrahiert die Content-Antwort aus einem Chat-Response.

        Unterstützt sowohl OpenAI-Format (choices[0].message.content)
        als auch Ollama-Format (message.content).
        """
        # OpenAI-Format: choices[0].message.content
        if data.get("choices"):
            choice = data["choices"][0]
            message = choice.get("message") or choice.get("delta") or {}
            return message.get("content") or ""
        # Ollama-Format: message.content
        if "message" in data:
            return (data.get("message") or {}).get("content") or ""
        return ""

    @property
    def fuseki_url(self) -> str:
        """Fuseki SPARQL Endpoint URL"""
        return f"http://{self.fuseki_host}:{self.fuseki_port}/{self.fuseki_dataset}"

    @property
    def ocr_engines_enabled(self) -> list[str]:
        """Liste der für BBox-OCR aktivierten Engines (aus tesseract_enabled abgeleitet)."""
        engines: list[str] = ["ollama_vision"]
        if self.tesseract_enabled:
            engines.insert(0, "tesseract")
        return engines

    model_config = SettingsConfigDict(
        env_file=".env",
        case_sensitive=False,
        extra="ignore",
    )


settings = Settings()
