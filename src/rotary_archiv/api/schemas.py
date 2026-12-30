"""
Pydantic Schemas für API Requests/Responses
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field, field_validator

from src.rotary_archiv.core.models import (
    DocumentStatus,
    DocumentType,
    OCRJobStatus,
    OCRSource,
)


# OCR Schemas
class BBoxItem(BaseModel):
    """Einzelne Bounding Box"""

    text: str
    bbox: list[float] = Field(
        description="Relative Koordinaten [x_min, y_min, x_max, y_max] (0.0-1.0)"
    )
    bbox_pixel: list[int] = Field(description="Pixel-Koordinaten [x1, y1, x2, y2]")
    # Review-Felder (optional)
    review_status: str | None = Field(
        default="pending",
        description="Review-Status: pending, auto_confirmed, confirmed, rejected, ignored, ocr_done",
    )
    reviewed_at: datetime | None = Field(
        default=None, description="Zeitpunkt der Review"
    )
    reviewed_by: str | None = Field(default=None, description="User-ID des Reviewers")
    ocr_results: dict[str, Any] | None = Field(
        default=None,
        description="OCR-Ergebnisse von verschiedenen Modellen: {'ollama': {...}, 'tesseract': {...}, 'llm_sight': {...}}",
    )
    llm_sight_reviews: list[dict[str, Any]] | None = Field(
        default=None,
        description="Liste aller KI-Review-Prüfungen (jede Prüfung ein Eintrag mit at, outcome, changes_summary, ...)",
    )
    differences: list[dict[str, Any]] | None = Field(
        default=None, description="Liste von Unterschieden zwischen OCR-Ergebnissen"
    )
    # Box-Typ und Notiz (optional)
    box_type: str | None = Field(
        default=None,
        description="Typ: ocr, ignore_region, note",
    )
    note_author: str | None = Field(default=None, description="Autor der Notiz")
    note_text: str | None = Field(default=None, description="Text der Notiz")
    note_created_at: str | None = Field(
        default=None, description="Erstellungszeitpunkt der Notiz (ISO)"
    )
    persistent_multibox_region: bool | None = Field(
        default=None,
        description="True wenn diese Box eine persistente Multibox-Region (äußere +X-Box) ist",
    )


class OCRResultResponse(BaseModel):
    """Schema für OCRResult-Response"""

    id: int
    document_id: int
    document_page_id: int | None = None
    source: OCRSource
    engine_version: str | None = None
    text: str
    confidence: float | None = None
    confidence_details: dict[str, Any] | None = None
    processing_time_ms: int | None = None
    language: str | None = None
    error_message: str | None = None
    created_at: datetime
    # BBox-Felder
    bbox_data: list[BBoxItem] | None = None
    image_width: int | None = None
    image_height: int | None = None

    class Config:
        from_attributes = True


class OCRJobResponse(BaseModel):
    """Schema für OCRJob-Response"""

    id: int
    document_id: int
    document_page_id: int | None = None
    job_type: str = Field(
        default="ocr", description="Job-Typ: 'ocr' oder 'bbox_review'"
    )
    status: OCRJobStatus
    language: str
    use_correction: bool
    priority: int = Field(
        default=0, description="Priorität (niedrigere Zahl = höhere Priorität)"
    )
    progress: float
    current_step: str | None = None
    error_message: str | None = None
    created_at: datetime
    started_at: datetime | None = None
    completed_at: datetime | None = None

    class Config:
        from_attributes = True


class OCRJobCreate(BaseModel):
    """Schema für OCRJob-Erstellung"""

    job_type: str = Field(
        default="ocr",
        description="Job-Typ: ocr, bbox_review, llm_sight, quality, content_analysis, boundary_analysis, unit_content_analysis, ...",
    )
    language: str = Field(
        default="deu+eng",
        description="Sprache (wird ignoriert, Ollama erkennt automatisch)",
    )
    use_correction: bool = Field(
        default=False, description="Wird ignoriert (keine Korrektur mehr)"
    )


# Queue-Status: gemeinsames Statuspaket für Job-Queue (ein Request statt vieler)
class QueueStatusJobItem(BaseModel):
    """Job-Eintrag im Queue-Status mit page_number."""

    id: int
    document_id: int
    document_page_id: int | None = None
    page_number: int | None = Field(
        default=None, description="Seitenzahl aus DocumentPage"
    )
    job_type: str = Field(default="ocr", description="'ocr' oder 'bbox_review'")
    status: OCRJobStatus
    language: str
    use_correction: bool
    priority: int = 0
    progress: float
    current_step: str | None = None
    error_message: str | None = None
    created_at: datetime
    started_at: datetime | None = None
    completed_at: datetime | None = None


class QueueStatusDocumentItem(BaseModel):
    """Dokument mit Jobs für Queue-Status."""

    id: int
    filename: str
    title: str | None = None
    status: DocumentStatus
    file_type: str
    jobs: list[QueueStatusJobItem] = Field(default_factory=list)


class QueueStatusResponse(BaseModel):
    """Gemeinsames Statuspaket: Dokumente inkl. Jobs mit page_number."""

    documents: list[QueueStatusDocumentItem] = Field(default_factory=list)


# Batch-Job-Management Schemas
class JobBatchRequest(BaseModel):
    """Request für Batch-Job-Aktionen"""

    job_ids: list[int] = Field(description="Liste von Job-IDs")
    action: str = Field(
        description="Aktion: 'cancel' | 'restart' | 'pause' | 'resume' | 'archive' | 'delete'"
    )


class JobBatchError(BaseModel):
    """Fehler für einen einzelnen Job in Batch-Operation"""

    job_id: int
    reason: str


class JobBatchResponse(BaseModel):
    """Response für Batch-Job-Aktionen"""

    updated: int = Field(description="Anzahl erfolgreich aktualisierter Jobs")
    errors: list[JobBatchError] = Field(
        default_factory=list, description="Liste von Fehlern pro Job"
    )


# Document Schemas
class DocumentBase(BaseModel):
    """Base Schema für Dokument"""

    filename: str
    document_type: DocumentType | None = None
    title: str | None = None
    date: datetime | None = None


class DocumentCreate(DocumentBase):
    """Schema für Dokument-Erstellung"""

    pass


class DocumentUpdate(BaseModel):
    """Schema für Dokument-Update"""

    document_type: DocumentType | None = None
    title: str | None = None
    date: datetime | None = None
    status: DocumentStatus | None = None


class DocumentListEntry(BaseModel):
    """Minimales Schema für Dokument-Listen (z. B. Dropdown), ohne OCR-Inhalt."""

    id: int
    filename: str
    title: str | None = None
    status: DocumentStatus

    class Config:
        from_attributes = True


class DocumentResponse(DocumentBase):
    """Schema für Dokument-Response"""

    id: int
    # Interner Pfad wird bewusst NICHT ausgeliefert (Pfad-Disclosure).
    file_type: str
    file_size: int | None = None
    parent_document_id: int | None = None
    is_composite: int | None = None
    page_number: int | None = None
    ocr_text: str | None = None  # Legacy, deprecated
    status: DocumentStatus
    created_at: datetime
    updated_at: datetime
    # Relationships werden optional hinzugefügt wenn benötigt
    ocr_results: list[OCRResultResponse] | None = None

    class Config:
        from_attributes = True


class DocumentUnitSuggestionResponse(BaseModel):
    """Schema für einen Einheiten-Vorschlag (aus Grenzen-Analyse)."""

    id: int
    document_id: int
    page_ids: list[int]
    belongs_with_next: bool
    source_job_id: int | None
    created_at: datetime

    class Config:
        from_attributes = True


class DocumentUnitCreate(BaseModel):
    """Body zum manuellen Anlegen einer Einheit."""

    page_ids: list[int] = Field(
        ..., min_length=1, description="Seiten-IDs in Reihenfolge"
    )
    belongs_with_next: bool = Field(
        default=False,
        description="Gehört mit nächster Seite zusammen",
    )
    is_public: bool = Field(
        default=False, description="Für öffentliches Archiv freigegeben"
    )
    document_type: DocumentType | None = Field(
        default=None, description="Art des logischen Dokuments"
    )
    title: str | None = Field(default=None, description="Titel")
    date: datetime | None = Field(default=None, description="Datum")


class DocumentUnitUpdate(BaseModel):
    """Body zum Bearbeiten einer Einheit (alle Felder optional)."""

    page_ids: list[int] | None = Field(None, min_length=1)
    belongs_with_next: bool | None = None
    is_public: bool | None = Field(
        default=None, description="Für öffentliches Archiv freigegeben"
    )
    document_type: DocumentType | None = None
    title: str | None = None
    date: datetime | None = None
    summary: str | None = None
    persons: list[dict[str, Any]] | None = None
    topic: str | None = None
    place: str | None = None
    event_date: str | None = None
    extracted_phrases: list[str] | None = None
    extracted_names: list[str] | None = None


class DocumentUnitResponse(BaseModel):
    """Schema für Content-Analyse-Einheit (eine oder mehrere zusammenhängende Seiten)"""

    id: int
    document_id: int
    page_ids: list[int]
    belongs_with_next: bool
    is_public: bool = Field(
        default=False, description="Für öffentliches Archiv freigegeben"
    )
    document_type: DocumentType | None = None
    title: str | None = None
    date: datetime | None = None
    summary: str | None
    persons: list[dict[str, Any]]  # [{"name": "...", "role": "..."}]
    topic: str | None
    place: str | None
    event_date: str | None
    extracted_phrases: list[str]
    extracted_names: list[str]
    created_at: datetime
    updated_at: datetime

    @field_validator("persons", "extracted_phrases", "extracted_names", mode="before")
    @classmethod
    def default_list(cls, v: Any) -> list:
        return v if isinstance(v, list) else []

    class Config:
        from_attributes = True


class UnassignedPageItem(BaseModel):
    """Seite eines Dokuments, die noch keiner Einheit zugeordnet ist (für manuelle Grenzen)."""

    page_id: int
    page_number: int
    full_text: str = Field(description="BBox-Text der Seite in Lesereihenfolge")


class ComposedUnitOverviewItem(BaseModel):
    """Eine zusammengesetzte Einheit für die Dokumenten-Übersicht inkl. full_text."""

    id: int
    document_id: int
    page_ids: list[int]
    page_numbers: list[int] = Field(
        description="Seitenzahlen (1-basiert) aus DocumentPage"
    )
    full_text: str = Field(description="Zusammengesetzter BBox-Text in Lesereihenfolge")
    belongs_with_next: bool
    is_public: bool = Field(
        default=False, description="Für öffentliches Archiv freigegeben"
    )
    document_type: DocumentType | None = None
    title: str | None = None
    date: datetime | None = None
    summary: str | None
    persons: list[dict[str, Any]]
    topic: str | None
    place: str | None
    event_date: str | None
    extracted_phrases: list[str]
    extracted_names: list[str]
    created_at: datetime
    updated_at: datetime

    class Config:
        from_attributes = True


# Public Schemas
class DocumentPagePublic(BaseModel):
    """Oeffentliches Schema fuer eine Seite mit image_url."""

    page_number: int
    image_url: str | None  # None wenn noch nicht extrahiert


# Page Inspect Schema
class PageListEntry(BaseModel):
    """Eintrag der Admin-Seitenliste (alle PDF-Seiten, nicht nur Units)."""

    id: int
    document_id: int
    document_title: str = ""
    document_filename: str = ""
    page_number: int | None = None
    file_type: str = ""
    is_extracted: bool = False
    has_ocr: bool = False
    has_bbox: bool = False
    ocr_count: int = 0
    last_ocr_at: datetime | None = None
    unit_ids: list[int] = []
    assigned: bool = False
    preview_url: str = ""
    created_at: datetime | None = None

    class Config:
        from_attributes = True


class PageListResponse(BaseModel):
    """Paginierte Liste aller Seiten (Admin Page Viewer)."""

    total: int
    limit: int
    offset: int
    pages: list[PageListEntry]


class PageSearchHit(BaseModel):
    """Ein Volltext-Treffer auf einer Seite (Suchkontext des Viewers).

    region_id ist die Admin-Region-ID (b<idx>), damit der Viewer die
    Fundstelle auswählen und draufzoomen kann; None, wenn der Treffer
    nur im Volltext steht (z.B. Phrase über Boxgrenzen).
    """

    page_id: int
    region_id: str | None = None
    snippet: str = ""


class PageSearchPage(PageListEntry):
    """Seiteneintrag des Suchkontexts mit Trefferanzahl."""

    hit_count: int = 0


class PageSearchResponse(BaseModel):
    """Volltext-Treffer pro Seite für ctx=search im Admin Page Viewer."""

    q: str
    total_pages: int  # Seiten mit Treffer gesamt
    total_hits: int  # Treffer im gelieferten Ausschnitt
    truncated: bool = False  # total_pages > gelieferte Seiten
    pages: list[PageSearchPage]
    hits: list[PageSearchHit]
    # Welcher Weg beschritten wurde: "index" (Worttabelle, ganze Woerter aus
    # bboxes.text) oder "ilike" (Teilstring ueber ocr_results.text, solange
    # die Worttabelle leer ist). Bewusst im Response, weil die zwei Wege
    # verschiedene Quellen durchsuchen -- eine Trefferzahl ohne Herkunft laesst
    # sich nicht beurteilen.
    quelle: str = "unbekannt"
    schluessel: list[str] = []  # normalisierte Suchschluessel des Indexwegs
    # Wie die Anfrage zerlegt wurde: "wort" (ein Wort), "und" (mehrere Woerter,
    # seitenweit), "gruppe" (Anfuehrungszeichen, benachbart) oder "oder"
    # (ODER/|). Steht bewusst im Response, weil derselbe Begriff je nach
    # Zerlegung eine andere Seitenmenge liefert -- und der Benutzer sehen
    # muss, welche Regel gegriffen hat.
    modus: str = "wort"


class PageViewerRegion(BaseModel):
    """Eine Box im Admin Page Viewer (normalisiert auf 0..1)."""

    id: str
    source: str  # bbox_data | bbox | entity
    index: int | None = None  # bbox_index für die Review-API
    kind: str  # text | ignore | note | story | entity
    bbox: list[float]  # [x1, y1, x2, y2], y von oben
    text: str | None = None
    status: str | None = None  # review_status (nur bbox_data)
    box_type: str | None = None
    note_author: str | None = None
    note_text: str | None = None
    persistent: bool = False
    label: str | None = None
    author: str | None = None
    story_slug: str | None = None
    story_title: str | None = None
    person_slug: str | None = None

    class Config:
        from_attributes = True


class PageViewerResponse(BaseModel):
    """Seitenbild + alle Boxen inkl. Review-Status (Admin Page Viewer)."""

    page_id: int
    document_id: int
    document_title: str = ""
    page_number: int | None = None
    image_url: str
    image_width: int = 0
    image_height: int = 0
    deskew_angle: float | None = None
    source: str | None = None  # OCR-Quelle
    ocr_count: int = 0
    total_boxes: int = 0  # Boxen in bbox_data
    rendered: int = 0  # tatsächlich dargestellte Regionen
    dropped: int = 0  # verworfene Geometrien (Halluzinationen)
    truncated: bool = False
    kind_counts: dict[str, int] = {}
    status_counts: dict[str, int] = {}
    regions: list[PageViewerRegion]


class PageInspectResponse(BaseModel):
    """Schema für Page Inspect View mit Bounding Boxes"""

    page_id: int
    document_id: int
    page_number: int
    image_url: str = Field(description="URL zum Seitenbild")
    image_width: int = Field(description="Bildbreite in Pixeln")
    image_height: int = Field(description="Bildhöhe in Pixeln")
    deskew_angle: float | None = Field(
        None, description="Deskew-Winkel in Grad (None = nicht gemessen)"
    )
    ocr_results: list[OCRResultResponse] = Field(
        description="OCR-Ergebnisse mit Bounding Boxes"
    )

    class Config:
        from_attributes = True


# Story Schemas
class NoteRef(BaseModel):
    """Minimale Notiz-Referenz für Story-Detail."""

    id: int
    note_text: str | None = None
    note_author: str | None = None
    page_id: int | None = None
    document_id: int | None = None


class StoryResponse(BaseModel):
    """Schema für Story in Listen (ohne Body und Notes)."""

    id: int
    slug: str
    title: str
    teaser: str | None = None
    epoch: str | None = None
    image_url: str | None = None
    is_published: bool = False
    is_featured: bool = False
    created_by: str | None = None
    created_at: datetime
    updated_at: datetime

    class Config:
        from_attributes = True


class StoryDetail(StoryResponse):
    """Schema für Story-Detail mit Body und verknüpften Notes."""

    body: str | None = None
    notes: list[NoteRef] = Field(default_factory=list)


class StoryCreate(BaseModel):
    """Schema für Story-Erstellung (Admin)."""

    slug: str
    title: str
    teaser: str | None = None
    body: str | None = None
    epoch: str | None = None
    image_url: str | None = None
    is_published: bool = False
    is_featured: bool = False
    created_by: str | None = None
    note_ids: list[int] = []  # BBox-IDs die dieser Story zugeordnet werden


class StoryUpdate(BaseModel):
    """Schema für Story-Update (Admin, alle Felder optional)."""

    slug: str | None = None
    title: str | None = None
    teaser: str | None = None
    body: str | None = None
    epoch: str | None = None
    image_url: str | None = None
    is_published: bool | None = None
    is_featured: bool | None = None
    note_ids: list[
        int
    ] | None = None  # None = keine Änderung, [] = alle entfernen, [...] = setzen


# ─── Auth Schemas ─────────────────────────────────────────────────────────────


class UserResponse(BaseModel):
    """Benutzer-Response (ohne Passwort)"""

    id: int
    username: str
    display_name: str
    role: str
    is_active: bool
    created_at: datetime

    class Config:
        from_attributes = True


class LoginRequest(BaseModel):
    """Login-Request"""

    username: str = Field(..., min_length=1, max_length=100)
    password: str = Field(..., min_length=1, max_length=200)


class LoginResponse(BaseModel):
    """Login-Response"""

    access_token: str
    token_type: str = "bearer"
    user: UserResponse


class UserCreate(BaseModel):
    """Neuen Benutzer erstellen"""

    username: str = Field(..., min_length=3, max_length=100)
    display_name: str = Field(..., min_length=1, max_length=255)
    password: str = Field(..., min_length=8, max_length=200)
    role: str = Field(default="viewer", pattern="^(admin|editor|viewer)$")


class UserUpdate(BaseModel):
    """Benutzer aktualisieren"""

    display_name: str | None = Field(default=None, min_length=1, max_length=255)
    role: str | None = Field(default=None, pattern="^(admin|editor|viewer)$")
    is_active: bool | None = None
    password: str | None = Field(default=None, min_length=8, max_length=200)


class PasswordReset(BaseModel):
    """Passwort eines Benutzers zurücksetzen (Admin).

    Als Body statt als Query-Parameter: ein Passwort gehoert nicht in die
    URL -- die steht sonst in Browser-Historie und Server-Logs. Vorher
    verlangte der Endpunkt `password` als Query und das Frontend schickte
    einen JSON-Body, was konsequent 422 ergab (Button "Passwort
    zurücksetzen" funktionierte nie).
    """

    password: str = Field(..., min_length=8, max_length=200)


class ProfileUpdate(BaseModel):
    """Eigenes Profil aktualisieren"""

    display_name: str | None = Field(default=None, min_length=1, max_length=255)
    current_password: str | None = Field(default=None, max_length=200)
    new_password: str | None = Field(default=None, min_length=8, max_length=200)


# NOTE: Folgende Schemas sind vorerst nicht verwendet (für später):
# - Entity Schemas (Entity, EntityCreate, EntityResponse, etc.)
# - Annotation Schemas (Annotation, AnnotationCreate, AnnotationResponse, etc.)
# - Triple Schemas (TripleCreate, TripleResponse)
# - Search Schemas (SearchRequest, SearchResponse)
# - Wikidata Schemas (WikidataSearchRequest, WikidataMatchRequest)
# - OCRReview Schemas (OCRReviewCreate, OCRReviewResponse)
