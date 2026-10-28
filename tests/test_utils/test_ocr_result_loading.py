"""Tests für ocr_result_loading - Bündelung der „beste OCRResult"-Abfrage.

Der Zweck der Bündelung ist nicht Bequemlichkeit, sondern Gleichheit: der
Volltextsuchendpunkt liefert bis zu 500 Trefferseiten und rief bislang für
jede eine eigene Abfrage ab -- 509 SELECTs, gemessen 1,5 s. Die gebündelte
Fassung muss **dasselbe Ergebnis** liefern, sonst tauscht der Fix still-
schweigend die Fundstellen, auf die der Viewer nachher zoomt.

Deshalb der Kern-Test hier: Ergebnis je Seite einzeln gegen Ergebnis
gebündelt -- und zwar über alle Rangstufen hinweg.
"""

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from src.rotary_archiv.core.models import Base, OCRResult, OCRSource
from src.rotary_archiv.utils.ocr_result_loading import (
    best_ocr_results_with_bbox_for_pages,
    get_best_ocr_result_with_bbox_for_page,
)


@pytest.fixture(scope="function")
def db_session():
    """In-memory SQLite DB für jeden Test."""
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine)()
    yield session
    session.close()


def _ocr(db, page_id, source, created_at, bbox_data):
    """OCRResult anlegen; `created_at` explizit, weil die Rangfolge danach sortiert."""
    ergebnis = OCRResult(
        document_id=1,
        document_page_id=page_id,
        source=source,
        text="Text",
        bbox_data=bbox_data,
    )
    db.add(ergebnis)
    db.flush()
    # Direkt setzen: der Server-Default würde sonst jetzt() nehmen und die
    # Altersrangfolge zufällig machen.
    from sqlalchemy import text as sql_text

    db.execute(
        sql_text("UPDATE ocr_results SET created_at = :wann WHERE id = :id"),
        {"wann": created_at, "id": ergebnis.id},
    )
    db.commit()
    return ergebnis


# ─── Tests ──────────────────────────────────────────────────────────────────


class TestBundelung:
    def test_leere_seitenliste_ergibt_leeres_dict(self, db_session):
        assert best_ocr_results_with_bbox_for_pages(db_session, []) == {}

    def test_eine_seite_veraendert_nichts(self, db_session):
        """Die Bündelung ist eine Umformung, kein neues Verhalten."""
        _ocr(
            db_session,
            1,
            OCRSource.OLLAMA_VISION,
            "2026-01-01 10:00:00",
            [{"text": "a"}],
        )

        gebuendelt = best_ocr_results_with_bbox_for_pages(db_session, [1])
        einzeln = get_best_ocr_result_with_bbox_for_page(db_session, 1)

        assert gebuendelt[1].id == einzeln.id

    def test_beide_wege_lassen_dieselben_seiten_aus(self, db_session):
        """Seiten ohne echte bbox_data tauchen in keinem Weg auf.

        Achtung, hier lauert eine Falle: SQLAlchemy speichert `None` als das
        **Textliteral** `null`, nicht als SQL-NULL. `IS NOT NULL` läuft also
        durch. Beide Wege teilen denselben Filter, also ist die eigentliche
        Invariante nicht „beide sind leer", sondern „beide sind gleich" --
        was der Viewer braucht, damit `has_bbox` und der Box-Fokus
        dieselbe Seite meinen.
        """
        _ocr(db_session, 1, OCRSource.OLLAMA_VISION, "2026-01-01 10:00:00", None)
        _ocr(
            db_session,
            2,
            OCRSource.OLLAMA_VISION,
            "2026-01-01 10:00:00",
            [{"text": "a"}],
        )

        gebuendelt = set(best_ocr_results_with_bbox_for_pages(db_session, [1, 2]))

        for page_id in (1, 2):
            assert (page_id in gebuendelt) == (
                get_best_ocr_result_with_bbox_for_page(db_session, page_id) is not None
            )
        # Seite 2 hat echte Daten und muss dabei sein.
        assert 2 in gebuendelt

    def test_rangfolge_je_seite_identisch(self, db_session):
        """Der eigentliche Kernsatz: einzeln und gebündelt wählen dieselbe Box.

        Seite 1 hat alle drei Quellen, Seite 2 nur eine. Gebündelt darf die
        Sortierung (Seite, Quelle, Alter) die Auswahl je Seite nicht verschieben.
        """
        _ocr(db_session, 1, "tesseract", "2026-03-01 10:00:00", [{"text": "alt"}])
        _ocr(
            db_session,
            1,
            OCRSource.PDF_NATIVE,
            "2026-02-01 10:00:00",
            [{"text": "pdf"}],
        )
        _ocr(
            db_session,
            1,
            OCRSource.OLLAMA_VISION,
            "2026-01-01 10:00:00",
            [{"text": "llm"}],
        )
        _ocr(
            db_session,
            2,
            OCRSource.OLLAMA_VISION,
            "2026-01-01 10:00:00",
            [{"text": "x"}],
        )

        gebuendelt = best_ocr_results_with_bbox_for_pages(db_session, [1, 2])

        for page_id in (1, 2):
            assert (
                gebuendelt[page_id].id
                == get_best_ocr_result_with_bbox_for_page(db_session, page_id).id
            )
        # OLLAMA_VISION gewinnt trotz des ältesten Datums -- Priorität schlägt Alter.
        assert gebuendelt[1].source == OCRSource.OLLAMA_VISION

    def test_ohne_llm_gewinnt_pdf_native(self, db_session):
        _ocr(db_session, 1, "tesseract", "2026-03-01 10:00:00", [{"text": "alt"}])
        _ocr(
            db_session,
            1,
            OCRSource.PDF_NATIVE,
            "2026-02-01 10:00:00",
            [{"text": "pdf"}],
        )

        erg = best_ocr_results_with_bbox_for_pages(db_session, [1])

        assert erg[1].source == OCRSource.PDF_NATIVE

    def test_ohne_beiden_gewinnt_das_neueste(self, db_session):
        _ocr(db_session, 1, "tesseract", "2026-01-01 10:00:00", [{"text": "alt"}])
        _ocr(db_session, 1, "tesseract", "2026-03-01 10:00:00", [{"text": "neu"}])

        erg = best_ocr_results_with_bbox_for_pages(db_session, [1])

        assert erg[1].text == "Text"  # das neueste gewinnt
        assert erg[1].bbox_data == [{"text": "neu"}]

    def test_unbekannte_seiten_ergeben_nichts(self, db_session):
        _ocr(
            db_session,
            1,
            OCRSource.OLLAMA_VISION,
            "2026-01-01 10:00:00",
            [{"text": "a"}],
        )

        assert best_ocr_results_with_bbox_for_pages(db_session, [99, 100]) == {}

    def test_abfragezahl_waechst_nicht_mit_der_seitenzahl(self, db_session):
        """Der eigliche Grund: eine Abfrage, egal wie viele Seiten.

        Zuvor war es eine je Seite -- bei 500 Trefferseiten 500 SELECTs.
        """
        from sqlalchemy import event

        for page_id in range(1, 21):
            _ocr(
                db_session,
                page_id,
                OCRSource.OLLAMA_VISION,
                "2026-01-01 10:00:00",
                [{"text": "a"}],
            )

        bind = db_session.get_bind()
        zaehler = {"n": 0}

        def _mitzaehlen(*_a, **_k):
            zaehler["n"] += 1

        event.listen(bind, "before_cursor_execute", _mitzaehlen)
        try:
            erg = best_ocr_results_with_bbox_for_pages(db_session, list(range(1, 21)))
        finally:
            event.remove(bind, "before_cursor_execute", _mitzaehlen)

        assert len(erg) == 20
        assert zaehler["n"] == 1
