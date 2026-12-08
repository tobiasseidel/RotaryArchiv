"""Automatische Daten-Laeufe: Pruefung, Reihenfolge, Sperre, Intervall.

Die Routine ist der Ersatz fuer die Konsolenbefehle auf einer Instanz
ohne Konsole. Getestet wird hier die Kette selbst -- die beiden Laeufe
sind durch ihre eigenen Tests abgedeckt und werden hier ersetzt, damit
der Test ohne Tesseract und ohne PDF auskommt.
"""

import asyncio

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from src.rotary_archiv.config import settings
from src.rotary_archiv.core import datenlauf as datenlauf_modul
from src.rotary_archiv.core.database import Base
from src.rotary_archiv.core.models import BBox, DocumentPage
from src.rotary_archiv.main import MIGRATION_STATUS, start_datenlauf


@pytest.fixture
def session_factory(tmp_path):
    """Temporaere Datenbank mit dem Modell-Schema; die Live-DB bleibt unberuehrt."""
    engine = create_engine(f"sqlite:///{tmp_path / 'datenlauf.db'}")
    Base.metadata.create_all(engine)
    yield sessionmaker(bind=engine)
    engine.dispose()


def _offene_box(session_factory, *, mit_geometrie_marke: bool = False):
    """Eine Seite mit einer Box, die noch auf den Backfill wartet."""
    with session_factory() as session:
        session.add(DocumentPage(id=1, document_id=1, page_number=1, file_type="pdf"))
        session.add(
            BBox(
                id=11,
                box_type="ocr",
                text="Rotary",
                page_id=1,
                bbox_pixel=[100, 100, 500, 300],
                words_geometry_at=(
                    __import__("datetime").datetime.now()
                    if mit_geometrie_marke
                    else None
                ),
            )
        )
        session.commit()


def _fake_backfill(aufgerufen):
    def backfill(session_factory, **kwargs):
        aufgerufen.append("backfill")
        return {"boxen": 1, "woerter": 2, "verworfene_tokens": 0, "dauer_s": 0.0}

    return backfill


def _fake_geometrie(aufgerufen, *, tesseract_ok=True):
    def geometrie(session_factory, *, worker=1):
        aufgerufen.append("geometrie")
        return {
            "offen": 1,
            "seiten": 1,
            "fehler": 0,
            "woerter_gesamt": 2,
            "ohne_zuordnung": 0,
            "dauer_s": 0.0,
        }

    return geometrie


@pytest.mark.unit
class TestPruefung:
    def test_leere_datenbank_ist_noop(self, session_factory, monkeypatch):
        """Nichts offen: weder Backfill noch Geometrie werden ueberhaupt gestartet."""
        aufgerufen: list[str] = []
        monkeypatch.setattr(
            "src.rotary_archiv.ocr.word_backfill.backfill",
            _fake_backfill(aufgerufen),
        )
        monkeypatch.setattr(
            "src.rotary_archiv.ocr.word_geometry.geometrie",
            _fake_geometrie(aufgerufen),
        )

        erg = datenlauf_modul.datenlauf(session_factory)

        assert (erg["boxen_offen"], erg["seiten_offen"]) == (0, 0)
        assert erg["backfill"] is None
        assert erg["geometrie"] is None
        assert aufgerufen == []

    def test_offene_boxen_und_seiten_werden_gezaehlt(self, session_factory):
        _offene_box(session_factory)

        boxen, seiten = datenlauf_modul._offen(session_factory)

        assert boxen == 1
        assert seiten == 1  # die Box ist ohne Marke und hat eine Seite

    def test_nur_geometrie_offen_wird_nicht_zurueckgefallen(self, session_factory):
        """Wortzeilen sind da, nur die Geometrie fehlt -- dann laeuft nur der Geometrie-Lauf."""
        _offene_box(session_factory, mit_geometrie_marke=False)
        from src.rotary_archiv.ocr.word_backfill import backfill

        backfill(session_factory)  # markiert words_extracted_at
        aufgerufen: list[str] = []
        monkeypatch_geometrie = _fake_geometrie(aufgerufen)
        # backfill ist jetzt ein Noop, deshalb wird er hier nicht gezaehlt
        with pytest.MonkeyPatch.context() as mp:
            mp.setattr(
                "src.rotary_archiv.ocr.word_geometry.geometrie", monkeypatch_geometrie
            )
            mp.setattr(datenlauf_modul, "tesseract_da", lambda: True)
            erg = datenlauf_modul.datenlauf(session_factory)

        assert erg["boxen_offen"] == 0
        assert erg["seiten_offen"] == 1
        assert aufgerufen == ["geometrie"]


@pytest.mark.unit
class TestReihenfolge:
    def test_backfill_laeuft_vor_der_geometrie(self, session_factory, monkeypatch):
        _offene_box(session_factory)
        aufgerufen: list[str] = []
        monkeypatch.setattr(
            "src.rotary_archiv.ocr.word_backfill.backfill",
            _fake_backfill(aufgerufen),
        )
        monkeypatch.setattr(
            "src.rotary_archiv.ocr.word_geometry.geometrie",
            _fake_geometrie(aufgerufen),
        )
        monkeypatch.setattr(datenlauf_modul, "tesseract_da", lambda: True)

        erg = datenlauf_modul.datenlauf(session_factory)

        assert aufgerufen == ["backfill", "geometrie"]
        assert erg["backfill"]["boxen"] == 1
        assert erg["geometrie"]["seiten"] == 1

    def test_tesseract_fehlt_geometrie_wird_uebersprungen(
        self, session_factory, monkeypatch
    ):
        """Ohne Binary kein Lauf mit Fehler pro Seite -- einmal loggen reicht."""
        _offene_box(session_factory)
        aufgerufen: list[str] = []
        monkeypatch.setattr(
            "src.rotary_archiv.ocr.word_backfill.backfill",
            _fake_backfill(aufgerufen),
        )
        monkeypatch.setattr(
            "src.rotary_archiv.ocr.word_geometry.geometrie",
            _fake_geometrie(aufgerufen),
        )
        monkeypatch.setattr(datenlauf_modul, "tesseract_da", lambda: False)

        erg = datenlauf_modul.datenlauf(session_factory)

        assert aufgerufen == ["backfill"]
        assert erg["geometrie"] is None
        assert erg["geometrie_uebersprungen"] == "tesseract"

    def test_backfill_fehler_stoppt_nicht_die_geometrie(
        self, session_factory, monkeypatch
    ):
        """Ein Fehlschlag ist ein Log-Eintrag, kein Abbruch der Routine."""
        _offene_box(session_factory)
        aufgerufen: list[str] = []

        def kaputt(session_factory, **kwargs):
            raise RuntimeError("Fenster nicht schreibbar")

        monkeypatch.setattr("src.rotary_archiv.ocr.word_backfill.backfill", kaputt)
        monkeypatch.setattr(
            "src.rotary_archiv.ocr.word_geometry.geometrie",
            _fake_geometrie(aufgerufen),
        )
        monkeypatch.setattr(datenlauf_modul, "tesseract_da", lambda: True)

        erg = datenlauf_modul.datenlauf(session_factory)

        assert aufgerufen == ["geometrie"]
        assert erg["backfill"] is None


@pytest.mark.unit
class TestSperreUndIntervall:
    def test_zweiter_durchlauf_waehrend_eines_laufs_wird_uebersprungen(
        self, monkeypatch
    ):
        aufgerufen: list[str] = []
        monkeypatch.setattr(
            datenlauf_modul, "datenlauf", lambda *a, **k: aufgerufen.append(1)
        )

        assert datenlauf_modul._sperre.acquire(blocking=False)
        try:
            datenlauf_modul._durchlauf_mit_sperre()
        finally:
            datenlauf_modul._sperre.release()
        assert aufgerufen == []  # Sperre war gehalten

        datenlauf_modul._durchlauf_mit_sperre()
        assert aufgerufen == [1]

    def test_fehler_im_durchlauf_bricht_die_routine_nicht_ab(self, monkeypatch):
        def kaputt():
            raise RuntimeError("Datenbank nicht erreichbar")

        monkeypatch.setattr(datenlauf_modul, "datenlauf", kaputt)
        datenlauf_modul._durchlauf_mit_sperre()  # wirft nicht

        assert not datenlauf_modul._sperre.locked()  # Sperre ist wieder frei

    def test_schleife_bei_intervall_null_endet_nach_einem_durchlauf(self, monkeypatch):
        aufgerufen: list[str] = []
        monkeypatch.setattr(
            datenlauf_modul, "_durchlauf_mit_sperre", lambda: aufgerufen.append(1)
        )
        monkeypatch.setattr(settings, "auto_backfill_interval_min", 0)

        asyncio.run(datenlauf_modul.schleife())

        assert aufgerufen == [1]


@pytest.mark.unit
class TestKonfiguration:
    def test_worker_default_ist_min_vier(self, monkeypatch):
        monkeypatch.setattr(settings, "auto_backfill_worker", 0)

        assert datenlauf_modul._worker_anzahl() == min(
            4, __import__("os").cpu_count() or 1
        )

    def test_worker_kann_festgelegt_werden(self, monkeypatch):
        monkeypatch.setattr(settings, "auto_backfill_worker", 2)

        assert datenlauf_modul._worker_anzahl() == 2


@pytest.mark.unit
class TestStartupHandler:
    """Der Handler in main.py entscheidet, ob ueberhaupt gestartet wird."""

    def test_starten_wird_aufgerufen(self, monkeypatch):
        aufgerufen: list[str] = []
        monkeypatch.setattr(settings, "auto_backfill", True)
        monkeypatch.setitem(MIGRATION_STATUS, "ok", True)
        monkeypatch.setattr(datenlauf_modul, "starten", lambda: aufgerufen.append(1))

        asyncio.run(start_datenlauf())

        assert aufgerufen == [1]

    def test_durchschaltbar_ohne_migration(self, monkeypatch):
        """AUTO_BACKFILL=false haelt die Laeufe an; ohne passendes Schema
        sind sie zum Scheitern verurteilt -- beides vor dem Start pruefen."""
        aufgerufen: list[str] = []
        monkeypatch.setattr(datenlauf_modul, "starten", lambda: aufgerufen.append(1))

        monkeypatch.setattr(settings, "auto_backfill", False)
        asyncio.run(start_datenlauf())
        assert aufgerufen == []

        monkeypatch.setattr(settings, "auto_backfill", True)
        monkeypatch.setitem(MIGRATION_STATUS, "ok", False)
        asyncio.run(start_datenlauf())
        assert aufgerufen == []  # erst die Migration, dann die Daten-Laeufe
