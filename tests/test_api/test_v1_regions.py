"""Tests für den public Regions-Endpoint /api/v1/documents/{id}/pages/{n}/regions."""

from unittest.mock import patch

from fastapi.testclient import TestClient
import pytest

from src.rotary_archiv.api.auth import get_current_user
from src.rotary_archiv.main import app
from src.rotary_archiv.services.page_regions_service import (
    PageRegionsNotFoundError,
)

client = TestClient(app)

_URL = "/api/v1/documents/1/pages/2/regions"


@pytest.fixture(autouse=True)
def _auth():
    """Der v1-Router verlangt seit der Abschaltung der Besucher-Seite eine
    Anmeldung (Router-Dependency in main.py) -- die Tests pruefen den
    Endpoint-Inhalt, deshalb wird nur die Anmeldung uebersprungen."""
    app.dependency_overrides[get_current_user] = lambda: None
    try:
        yield
    finally:
        app.dependency_overrides.pop(get_current_user, None)


_SAMPLE = {
    "page_id": 11,
    "page_number": 2,
    "document_id": 1,
    "image_url": "/scans/1/2.png",
    "counts": {"text": 1, "note": 0, "story": 0, "entity": 0},
    "regions": [
        {
            "id": "t1:0",
            "kind": "text",
            "bbox": [0.1, 0.2, 0.5, 0.25],
            "text": "Sitzungsbeginn",
            "label": None,
            "author": None,
            "person_slug": None,
            "story_slug": None,
            "story_title": None,
        }
    ],
}


@pytest.mark.api
@pytest.mark.unit
class TestPageRegionsEndpoint:
    def test_returns_regions(self):
        with patch(
            "src.rotary_archiv.api.v1.page_regions_service.get_page_regions",
            return_value=_SAMPLE,
        ) as mock_get:
            response = client.get(_URL)

        assert response.status_code == 200
        data = response.json()
        assert data["page_number"] == 2
        assert data["image_url"] == "/scans/1/2.png"
        assert data["regions"][0]["kind"] == "text"
        assert data["counts"]["text"] == 1
        # Service wird mit den Query-Parametern aufgerufen
        assert mock_get.call_args.kwargs == {"unit_id": 1, "page_number": 2}

    def test_not_found_maps_to_404(self):
        with patch(
            "src.rotary_archiv.api.v1.page_regions_service.get_page_regions",
            side_effect=PageRegionsNotFoundError(1, 2),
        ):
            response = client.get(_URL)

        assert response.status_code == 404

    def test_no_internal_fields_in_schema(self):
        """Das Response-Modell kennt keine Review-/Engine-Felder."""
        with patch(
            "src.rotary_archiv.api.v1.page_regions_service.get_page_regions",
            return_value=_SAMPLE,
        ):
            response = client.get(_URL)

        region = response.json()["regions"][0]
        for forbidden in (
            "review_status",
            "reviewed_by",
            "ocr_results",
            "differences",
            "bbox_pixel",
        ):
            assert forbidden not in region

    def test_invalid_page_number_is_validation_error(self):
        response = client.get("/api/v1/documents/1/pages/xyz/regions")
        assert response.status_code == 422
