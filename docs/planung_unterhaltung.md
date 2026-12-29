# Planungs-Unterhaltung: RotaryArchiv Projekt

Datum: Initiale Projektplanung
Teilnehmer: User & AI Assistant

## Situationsbeschreibung

Der Nutzer hat eine Sammlung an Unterlagen eines Rotary Clubs:
- **Zentral**: Meeting-Protokolle
- **Zusätzlich**: Fotos, Einladungen, Mitgliederlisten, Finanzberichte
- **Status**: Dokumente sind größtenteils eingescannt, aber Inhalt ist nicht erkannt und klassifiziert
- **Ziel**: Archiv aufarbeiten, zugänglich machen, Informationen findbar machen, Basis für Geschichtsaufarbeitung

## Projektziele

### Kernfunktionen des Tools:
1. **Sortieren** - Dokumente organisieren
2. **Klassifizieren** - Dokumente kategorisieren
3. **Indexieren** - Durchsuchbar machen
4. **Recherchieren** - Informationen finden
5. **Lesen** - Dokumente anzeigen
6. **Anmerken** - Annotationen hinzufügen
7. **Verknüpfen** - Beziehungen zwischen Dokumenten/Entitäten

### Outputs:
- Statische Website
- Broschüre
- Citizen-Science Projekt (langfristige Vision)
- Podcast/ähnliche Publikation (z.B. "100 Jahre später quasi-live nacherzählt")

## Architektur-Entscheidungen

### Datenmodell: Triple-Struktur (RDF)

**Entscheidung**: Hybrid-Ansatz mit PostgreSQL + Triple Store

**Vorteile**:
- Flexibilität: Neue Relationen ohne Schema-Änderung
- Wikidata-Kompatibilität: Direkte Anbindung möglich
- Semantische Suche: Graph-basierte Abfragen
- Erweiterbarkeit: Neue Entitäten einfach hinzufügbar

**Struktur**:
- **PostgreSQL**: Dokumente, OCR-Text, Metadaten, Datei-Pfade
- **Triple Store (RDF)**: Alle Relationen als Subjekt-Prädikat-Objekt

### Technologie-Stack

**Backend**:
- Python 3.11+
- FastAPI (REST API + SPARQL Endpoint)
- PostgreSQL 15+ (Dokumente, Metadaten)
- Apache Jena/Fuseki (Docker) für Triple Store
- Alembic für Datenbank-Migrationen

**OCR-Pipeline**:
- **Parallel**: Tesseract UND Ollama Vision gleichzeitig
- **Vergleich**: Ergebnisse vergleichen/kombinieren
- **Korrektur**: Ollama GPT zur Fehlersuche
- **Annotation-Support**: Ollama GPT für Annotation-Suche

**NLP & Entity Extraction**:
- spaCy für Named Entity Recognition
- Halb-automatische Vorschläge mit Multi-Select

**Wikidata-Integration**:
- Automatische Suche bei neuen Entitäten
- Verknüpfung mit Wikidata-Objekten
- Import relevanter Informationen
- **Wichtig**: Keine automatischen Pushes ohne Bestätigung

### Entitäten-Typen

1. **Personen**
2. **Orte**
3. **Organisationen** (Rotary Clubs etc.)
4. **Themen**
5. **Treffen/Events** (Arten von Treffen)
6. **Vortragsthemen und Vortragende**
7. **Zeitgeschehen** (Informationen aus dem Tagesgeschehen)
8. **Stadtgeschichte**

### Workflow

**Status-basiert** (später evtl. fluider):
1. `uploaded` - Dokument hochgeladen
2. `ocr_pending` - OCR wartet
3. `ocr_done` - OCR abgeschlossen
4. `classified` - Klassifiziert
5. `annotated` - Annotiert
6. `published` - Veröffentlicht (später evtl. nicht klar von annotated getrennt)

**Prozess**:
- Jedes Dokument kann individuell durchlaufen
- Flexibler Workflow pro Dokument

### API-Design

**Hybrid-Ansatz**:
- **REST API** für CRUD-Operationen
- **SPARQL Endpoint** für komplexe Graph-Queries

**Endpoints**:
- `/api/documents` - Dokumente verwalten
- `/api/entities` - Entitäten verwalten
- `/api/triples` - Triples verwalten
- `/api/search` - Volltextsuche
- `/sparql` - SPARQL Queries

### Datei-Storage

- **Dateisystem**: `data/documents/` (nicht in Git)
- Metadaten in PostgreSQL
- Binärdaten bleiben im Filesystem

### Authentifizierung

- **Stand (Multi-User Phase 1 „Sicherheit")**: Session-Cookie-Login mit
  drei Rollen (`admin`/`editor`/`viewer`), Rechte-Matrix in
  `src/rotary_archiv/core/permissions.py`.
  - Alle Daten-Router verlangen eine Anmeldung (Router-Dependency in
    `main.py`); feingranulare Rollen-Checks (`require_permission(...)`)
    stehen pro Schreib-Endpunkt in den `api/*`-Dateien.
  - Ausnahmen bewusst öffentlich: `/auth/login`, `/auth/logout`,
    `/health` und – nur solange `DEBUG=True` – Swagger (`/docs`, siehe
    Härtung unten). **`/api/v1/*` und `/scans/*` gehören nicht mehr
    dazu** (siehe Härtung: der Live-Check zeigte, dass beide ohne Login
    Archivinhalt lieferten).
  - Benutzer werden vom Admin angelegt (`/admin/users`), kein
    Self-Service. `is_active=false` sperrt Login und bestehende Session
    sofort.
  - Abdeckungstest `tests/test_api/test_auth_schutz.py` prüft jede Route
    ohne Session – neue Endpunkte können nicht offen bleiben.
- **Nächste Phasen**: Nutzer-Symptome (Suchen, Notizen), dann
  Zusammenarbeit (geteilte Notizen, Zuweisungen).
- **Härtung für den Internet-Betrieb** (Code-Absicherung, umgesetzt):
  - **`AUTH_SECRET_KEY` ist Pflicht**: Ohne eigenen, mindestens
    16-zeiligen Zufallswert lehnt das Login im Produktivbetrieb
    (`DEBUG=False`) mit **503** ab – der im Repo dokumentierte
    Standardwert würde sonst jederzeit ein Admin-Token ermöglichen.
    Wert in der **Portainer-Stack-Umgebung** setzen (nicht in
    `.env.docker`, die liegt im Git), danach Container neu starten.
    Lokal in der Entwicklung (`DEBUG=True`) läuft es ohne Wert weiter,
    mit Warnung im Log.
  - **Token-Ablauf**: Der Zeitstempel im Session-Token wird jetzt
    ausgewertet (max. 7 Tage, wie das Cookie) – ein kopierter Token ist
    danach tot. **Logout widerruft serverseitig** (in-memory; nach einem
    Neustart der Instanz gelten alte Tokens bis zu ihrem Ablauf wieder).
  - **Rate-Limit auf `/auth/login`**: 5 Fehlversuche je Benutzername
    und je Client-IP in 15 Minuten, dann `429` mit `Retry-After`.
  - **`HTTPS_ONLY=True`** (env): Session-Cookie mit `secure`,
    Klartext-Anfragen werden `308` auf https weitergeleitet.
    Voraussetzung: der Reverse Proxy setzt `X-Forwarded-Proto: https`
    (unser nginx reicht es durch, `nginx-frontend.conf`). `/health`
    bleibt für den Container-Healthcheck per HTTP erreichbar.
    **Erst einschalten, wenn TLS läuft** – sonst ist die Instanz
    unerreichbar (Absicht).
  - **`/docs`, `/redoc`, `/openapi.json`** folgen `DEBUG`: im
    Produktivbetrieb automatisch aus (404), explizit steuerbar über
    `API_DOCS=true/false`.
  - **CORS**: `*` raus; nur noch localhost-Entwicklungsserver und
    `PUBLIC_ORIGIN`. Produktiv läuft das Frontend same-origin über den
    nginx-Proxy, dort braucht es kein CORS.
  - **`DEBUG`-Default auf `False`** in compose und `.env.docker` –
    `True` nur noch zum temporären Troubleshooting.
  - **Live-Check der öffentlichen Instanz** (`rotarydresdenarchiv.
    seidel.click`, nur lesend abgefragt): erfüllt waren die
    HTTPS-Weiterleitung (301), geschlossene Ports 8080/8085 (nur 443
    nach außen), `AUTH_SECRET_KEY` gesetzt (Probe-Login mit erfundenen
    Daten → 401 statt 503), `/docs`, `/redoc`, `/openapi.json` und
    `/health` nicht öffentlich, CORS ohne `*`, Login-Rate-Limit aktiv.
    **Zwei Lücken** zeigten sich und sind danach geschlossen:
    - **`/api/v1/*` war ohne Anmeldung erreichbar** – `GET
      `/api/v1/search?q=…` lieferte echte Dokumenttitel und -texte
      (200 ohne Cookie). Der v1-Router verlangt jetzt wie alle anderen
      Router die Anmeldung (`main.py`); die abgeschaltete Besucher-Seite
      braucht die öffentliche API ohnehin nicht mehr.
    - **`/scans/` war ohne Anmeldung konfiguriert** – nginx lieferte die
      Seiten-PNGs per Alias direkt aus dem Volume, die Adressen sind
      sequenziell (`/scans/3/1.png`) und damit ratbar. `nginx-
      frontend.conf` reicht `/scans/` jetzt ans Backend weiter, und der
      Mount (`AnmeldungStaticFiles`) prüft das Session-Cookie – dieselbe
      Anmeldungspflicht gilt damit auch für den LAN-Zugriff auf 8085.
      Der Frontend-Container bekommt das Scan-Volume nicht mehr
      (`docker-compose.yml`), `Cache-Control` ist jetzt `private`.
    - **Weiterhin am äußeren Proxy** (nicht im Code): HSTS-Header
      (`Strict-Transport-Security`) und die dortigen Server-Tokens.
      Unser nginx meldet mit `server_tokens off` keine Version mehr.
      Cookie-Flags und `HTTPS_ONLY` waren von außen nicht prüfbar
      (brauchen ein echtes Login); im Startup-Log sieht man, ob
      `DEBUG=False` und der Secret gesetzt sind.
  - **Was weiterhin außerhalb des Codes liegt**: TLS am Reverse Proxy,
    ein starkes Admin-Passwort (Default `admin/admin` existiert nur,
    falls die Instanz so angelegt wurde), und der Port 8085 sollte im
    Internet nicht direkt erreichbar sein (nginx 8080 genügt).
  - **Netzwerk-Entscheidung (Exponierung, bewusst so entschieden)**:
    Nach außen kommt **nur `FRONTEND_PORT`** – der nginx darin bündelt
    Vue-Statik und den Proxy für `/api`, `/auth` **und `/scans/`** auf
    das interne `backend:8000` (Docker-Netz, der Host-Port wird dafür
    nicht gebraucht; alle Frontend-Requests sind relative Pfade).
    `/scans/` läuft bewusst über das Backend, nicht über einen
    nginx-Alias auf das Volume – sonst wäre die Anmeldungspflicht
    wieder aushebelbar. Der Backend-Port `8085` bleibt **LAN-only**
    (Legacy-UI unter `http://NAS:8085`, weiterhin genutzt) und wird nie
    weitergeleitet.
    **Anbindung an den Reverse Proxy** (Deploy from Git in Portainer):
    Stack-Variable `EXTERNAL_NETWORK=<Name des Proxy-Netzwerks>` setzen –
    `docker-compose.yml` hängt `rotary_frontend` dann zusätzlich in
    diesem externen Netzwerk (neben dem Projekt-Netz für `backend`),
    der Proxy erreicht den Container unter `http://rotary_frontend:80`.
    Das Netz muss vorher existieren (Proxy-Stack zuerst), sonst bricht
    das Deployment mit „declared as external, but could not be found" ab.
    Die Variable ist Pflicht: Compose kann Netzwerk-Einträge nicht
    bedingt schalten, deshalb gibt es ohne sie eine klare Fehlermeldung
    beim Start statt eines still defekten Zustands.
    Der äußere Reverse Proxy hat genau ein Ziel (`NAS:FRONTEND_PORT`)
    und muss seinerseits `X-Forwarded-Proto: https` **und**
    `client_max_body_size 512m` setzen (nginx-Default 1 MB würde den
    PDF-Upload mit 413 abschneiden; dasselbe gilt intern in
    `nginx-frontend.conf`, zusammen mit `proxy_read_timeout 7200s` für
    den synchronen OCR-Endpunkt).
  - Tests: `tests/test_api/test_auth_haertung.py` (Secret-Pflicht,
    Ablauf/Widerruf, Rate-Limit, secure-Cookie, HTTPS-Weiterleitung),
    `tests/test_api/test_auth_schutz.py` (Abdeckungstest: jede Route
    ohne Session), `tests/test_api/test_scans_schutz.py` (Bilder nur mit
    Anmeldung).

### Konfiguration

- Minimal: Technische Einstellungen (Adresse, Port, Database)
- `.env` für Environment-Variablen
- `config.yaml` optional für komplexere Einstellungen

## Projekt-Struktur

```
RotaryArchiv/
├── .cursorrules              # Cursor AI Regeln
├── .env.example              # Config-Template
├── .gitignore
├── README.md                 # Projekt-Dokumentation
├── requirements.txt          # Python Dependencies
├── docker-compose.yml        # PostgreSQL + Fuseki
├── alembic.ini               # DB Migration Config
│
├── src/
│   └── rotary_archiv/
│       ├── __init__.py
│       ├── main.py           # FastAPI App
│       ├── config.py          # Configuration
│       │
│       ├── api/               # API Endpoints
│       │   ├── __init__.py
│       │   ├── documents.py
│       │   ├── entities.py
│       │   ├── triples.py
│       │   ├── search.py
│       │   └── wikidata.py
│       │
│       ├── core/              # Core Business Logic
│       │   ├── __init__.py
│       │   ├── models.py      # SQLAlchemy Models
│       │   ├── triplestore.py # Triple Store Interface
│       │   └── workflow.py    # Document Workflow
│       │
│       ├── ocr/               # OCR Pipeline
│       │   ├── __init__.py
│       │   ├── tesseract.py
│       │   ├── ollama_vision.py
│       │   ├── ollama_gpt.py
│       │   └── pipeline.py
│       │
│       ├── nlp/               # NLP & Entity Extraction
│       │   ├── __init__.py
│       │   ├── ner.py         # Named Entity Recognition
│       │   └── classification.py
│       │
│       ├── wikidata/          # Wikidata Integration
│       │   ├── __init__.py
│       │   ├── client.py
│       │   └── matcher.py
│       │
│       └── utils/
│           ├── __init__.py
│           └── file_handler.py
│
├── tests/
│   ├── __init__.py
│   ├── test_api/
│   ├── test_ocr/
│   └── test_wikidata/
│
├── alembic/                   # DB Migrations
│   └── versions/
│
├── data/                      # Dokumente (nicht in Git)
│   └── documents/
│
└── docs/                      # Dokumentation
    └── architecture.md
```

## Wichtige Entscheidungen

### Fuseki Setup
- **Entscheidung**: Docker (einfach genug)
- Alternative: RDFLib für Start, später Migration zu Fuseki

### OCR-Engines
- **Implementierung**: Mehrere OCR-Engines, am Objekt ausprobieren
- **Workflow**: Tesseract ODER Ollama Vision für ersten Schritt (parallel möglich)
- Dann: Ollama GPT zur Fehlersuche und Annotation-Support

### Wikidata-Workflow
1. Bei Identifikation von Personen/Orten/etc.: Prüfen ob internes Objekt existiert
2. Wenn nicht: Neues internes Objekt anlegen
3. Bei neuen Objekten: Wikidata-Suche
4. Wenn gefunden: Verknüpfen und relevante Informationen importieren
5. **Wichtig**: Nur Vorschläge, User muss bestätigen

### Testing & Quality
- pytest für Tests
- .cursorrules für effektiveres KI-Programmieren mit Cursor

## Nächste Schritte

1. ✅ Projekt-Struktur erstellt
2. ✅ Basis-Konfigurationsdateien erstellt
3. ⏭️ Code-Struktur implementieren
4. ⏭️ OCR-Pipeline implementieren
5. ⏭️ Triple-Store Integration
6. ⏭️ Wikidata-Integration
7. ⏭️ API-Endpoints implementieren

## Offene Fragen / Später zu klären

- Welche OCR-Engine performt am besten? (wird durch Tests geklärt)
- Wie genau soll der Export für statische Websites aussehen?
- Citizen-Science Features (langfristig)
- Podcast/Storytelling-Features (langfristig)
