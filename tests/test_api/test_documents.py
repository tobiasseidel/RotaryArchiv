"""
Tests für Documents API Endpoints
"""

import io
from types import SimpleNamespace
from unittest.mock import patch

from fastapi.testclient import TestClient
import pytest

from src.rotary_archiv.api.auth import get_current_user
from src.rotary_archiv.main import app

client = TestClient(app)


@pytest.fixture(autouse=True)
def _authenticated_user():
    """Documents-Endpunkte sind rollenbasiert geschützt (require_permission).

    Die Factory-Closures sind nicht per app.dependency_overrides erreichbar,
    deshalb wird die darunterliegende Auth-Abhängigkeit überschrieben.
    """
    fake_user = SimpleNamespace(
        id=0,
        username="test",
        role=SimpleNamespace(value="admin"),
        is_active=True,
    )
    app.dependency_overrides[get_current_user] = lambda: fake_user
    yield
    app.dependency_overrides.pop(get_current_user, None)


@pytest.mark.api
@pytest.mark.unit
class TestDocumentsAPI:
    """Tests für Documents API"""

    def test_list_documents_empty(self):
        """Test: Liste leerer Dokumente"""
        response = client.get("/api/documents")
        assert response.status_code == 200
        assert isinstance(response.json(), list)

    def test_upload_document_invalid(self):
        """Test: Upload ohne Datei schlägt fehl"""
        response = client.post("/api/documents")
        assert response.status_code == 422  # Validation Error

    def test_get_document_not_found(self):
        """Test: Abruf nicht-existenter Dokument-ID"""
        response = client.get("/api/documents/99999")
        assert response.status_code == 404

    def test_delete_document_not_found(self):
        """Test: Löschen nicht-existenter Dokument-ID"""
        response = client.delete("/api/documents/99999")
        assert response.status_code == 404

    @patch("src.rotary_archiv.api.documents.document_service")
    def test_upload_document_success(self, mock_service, tmp_path, monkeypatch):
        """Test: Erfolgreicher Dokument-Upload (gestreamt, mit PDF-Signatur)"""
        from datetime import datetime

        from src.rotary_archiv.api import documents as documents_api
        from src.rotary_archiv.core.models import Document, DocumentStatus

        ziel = tmp_path / "upload.pdf"
        monkeypatch.setattr(
            documents_api,
            "new_upload_path",
            lambda filename: (ziel, "data/documents/upload.pdf"),
        )

        mock_document = Document(
            id=1,
            filename="test.pdf",
            file_path="test/path/document.pdf",
            file_type="application/pdf",
            file_size=1024,
            status=DocumentStatus.UPLOADED,
        )
        mock_document.created_at = datetime.now()
        mock_document.updated_at = datetime.now()
        mock_service.create_document_from_path.return_value = mock_document

        # Upload Request mit gueltiger PDF-Signatur
        file_content = b"%PDF-1.4 fake pdf content"
        files = {"file": ("test.pdf", io.BytesIO(file_content), "application/pdf")}
        response = client.post("/api/documents", files=files)

        # Prüfe Response
        assert response.status_code in [200, 201]
        data = response.json()
        assert "id" in data or "document_id" in data
        # Interner Pfad wird nicht mehr ausgegeben.
        assert "file_path" not in data

    def test_upload_ohne_pdf_signatur_ist_400(self, tmp_path, monkeypatch):
        from src.rotary_archiv.api import documents as documents_api

        ziel = tmp_path / "upload.pdf"
        monkeypatch.setattr(
            documents_api,
            "new_upload_path",
            lambda filename: (ziel, "data/documents/upload.pdf"),
        )
        files = {"file": ("test.pdf", io.BytesIO(b"kein pdf"), "application/pdf")}
        response = client.post("/api/documents", files=files)
        assert response.status_code == 400
        assert not ziel.exists()

    def test_upload_zu_gross_ist_413(self, tmp_path, monkeypatch):
        from src.rotary_archiv.api import documents as documents_api
        from src.rotary_archiv.config import settings as app_settings

        ziel = tmp_path / "upload.pdf"
        monkeypatch.setattr(
            documents_api,
            "new_upload_path",
            lambda filename: (ziel, "data/documents/upload.pdf"),
        )
        monkeypatch.setattr(app_settings, "max_upload_bytes", 10)
        files = {
            "file": (
                "test.pdf",
                io.BytesIO(b"%PDF-1.4 " + b"x" * 100),
                "application/pdf",
            )
        }
        response = client.post("/api/documents", files=files)
        assert response.status_code == 413
        assert not ziel.exists()
