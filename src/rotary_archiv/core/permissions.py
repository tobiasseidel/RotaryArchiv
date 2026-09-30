"""
Zentrale Rollen- und Berechtigungskonfiguration.
Leichte Änderbarkeit: Hier die Berechtigungen pro Aktion hinterlegen.
"""

from typing import ClassVar


class Permissions:
    """
    Definiert welche Rollen welche Aktionen ausführen dürfen.
    Jede Rolle ist eine Liste von erlaubten Rollen-Strings.

    Rollen-Hierarchie (implizit): admin > editor > viewer

    Änderung: Einträge in den Listen anpassen.
    """

    # ─── Auth (jeder Auth-Nutzer) ──────────────────────────────────────────
    AUTH_ME_READ: ClassVar[list[str]] = ["admin", "editor", "viewer"]
    AUTH_ME_UPDATE: ClassVar[list[str]] = ["admin", "editor", "viewer"]

    # ─── Benutzerverwaltung (nur Admin) ────────────────────────────────────
    USER_LIST: ClassVar[list[str]] = ["admin"]
    USER_CREATE: ClassVar[list[str]] = ["admin"]
    USER_UPDATE: ClassVar[list[str]] = ["admin"]
    USER_DELETE: ClassVar[list[str]] = ["admin"]
    USER_RESET_PASSWORD: ClassVar[list[str]] = ["admin"]

    # ─── Dokumente ─────────────────────────────────────────────────────────
    DOCUMENT_VIEW: ClassVar[list[str]] = ["admin", "editor", "viewer"]
    DOCUMENT_CREATE: ClassVar[list[str]] = ["admin", "editor"]  # PDF hochladen
    DOCUMENT_UPDATE: ClassVar[list[str]] = ["admin", "editor"]  # Titel, Typ ändern
    DOCUMENT_DELETE: ClassVar[list[str]] = ["admin"]  # Nur Admin darf löschen

    # ─── OCR & Jobs ────────────────────────────────────────────────────────
    OCR_JOB_START: ClassVar[list[str]] = ["admin", "editor"]
    OCR_JOB_VIEW: ClassVar[list[str]] = ["admin", "editor", "viewer"]
    OCR_JOB_MANAGE: ClassVar[list[str]] = ["admin", "editor"]  # Queue, Priorität, Batch
    OCR_JOB_CANCEL: ClassVar[list[str]] = ["admin", "editor"]
    OCR_JOB_RESTART: ClassVar[list[str]] = ["admin", "editor"]

    # ─── Pages / Review ────────────────────────────────────────────────────
    PAGE_VIEW: ClassVar[list[str]] = ["admin", "editor", "viewer"]
    PAGE_REVIEW: ClassVar[list[str]] = ["admin", "editor"]  # BBox-Review / Korrektur
    PAGE_EXPORT: ClassVar[list[str]] = ["admin", "editor"]  # Deskew / PDF-Export
    PAGE_EXTRACT: ClassVar[list[str]] = ["admin", "editor"]

    # ─── Erschließung ──────────────────────────────────────────────────────
    ERSCHLIESSUNG_VIEW: ClassVar[list[str]] = ["admin", "editor", "viewer"]
    ERSCHLIESSUNG_EDIT: ClassVar[list[str]] = ["admin", "editor"]  # Entities bearbeiten
    ERSCHLIESSUNG_WIKIDATA: ClassVar[list[str]] = [
        "admin",
        "editor",
    ]  # Wikidata-Linking

    # ─── Stories ────────────────────────────────────────────────────────────
    STORY_VIEW: ClassVar[list[str]] = ["admin", "editor", "viewer"]
    STORY_CREATE: ClassVar[list[str]] = ["admin", "editor"]
    STORY_UPDATE: ClassVar[list[str]] = ["admin", "editor"]
    STORY_PUBLISH: ClassVar[list[str]] = ["admin"]  # Nur Admin darf veröffentlichen
    STORY_DELETE: ClassVar[list[str]] = ["admin"]

    # ─── Persönliche Notizen ───────────────────────────────────────────────
    NOTE_CREATE: ClassVar[list[str]] = [
        "admin",
        "editor",
        "viewer",
    ]  # Jeder darf Notizen machen
    NOTE_VIEW_OWN: ClassVar[list[str]] = ["admin", "editor", "viewer"]
    NOTE_UPDATE_OWN: ClassVar[list[str]] = ["admin", "editor", "viewer"]
    NOTE_DELETE_OWN: ClassVar[list[str]] = ["admin", "editor", "viewer"]
    NOTE_SHARE_OWN: ClassVar[list[str]] = ["admin", "editor", "viewer"]
    NOTE_VIEW_SHARED: ClassVar[list[str]] = [
        "admin",
        "editor",
    ]  # Geteilte Notizen lesen
    NOTE_VIEW_ALL: ClassVar[list[str]] = ["admin"]  # Alle Notizen lesen

    # ─── Quality ────────────────────────────────────────────────────────────
    QUALITY_VIEW: ClassVar[list[str]] = ["admin", "editor", "viewer"]
    QUALITY_CONFIG: ClassVar[list[str]] = ["admin"]
    QUALITY_MANAGE: ClassVar[list[str]] = ["admin", "editor"]

    # ─── Settings ───────────────────────────────────────────────────────────
    SETTINGS_VIEW: ClassVar[list[str]] = ["admin"]
    SETTINGS_UPDATE: ClassVar[list[str]] = ["admin"]


def has_permission(user_role: str, allowed_roles: list[str]) -> bool:
    """Prüft ob eine Rolle in der erlaubten Liste ist."""
    return user_role in allowed_roles
