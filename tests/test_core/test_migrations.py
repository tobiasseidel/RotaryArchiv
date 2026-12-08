"""Alembic-Kette: frischer Anlauf, halb angewendeter Altbestand, Idempotenz.

Grundlage dieser Tests ist ein beobachteter Defekt (27.10.2026): die
Migration ``n0t3s00001`` war auf SQLite nie ausfuehrbar -- auf der
Bestands-Instanz scheiterte sie an ``duplicate column name: shared``, auf
einer frischen Datenbank an ``No support for ALTER of constraints``. Weil
``main.py`` den Fehler nur als Warnung loggte, blieb die Kette auf
``a1b2c3d4e5f6`` stehen und **alle** spaeteren Migrationen blieben
wirkungslos, ohne dass es aufgefallen waere.

Die Tests bauen genau diese beiden Zustaende nach und pruefen, dass die
Kette sie ueberwindet.
"""

import asyncio
import json
from pathlib import Path
import sqlite3

from fastapi.responses import JSONResponse
import pytest

from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from src.rotary_archiv.config import settings
from src.rotary_archiv.main import MIGRATION_STATUS, health

PROJEKT = Path(__file__).resolve().parents[2]


@pytest.fixture
def mig(tmp_path, monkeypatch):
    """Temporaere Datenbank + alembic-Config; die Live-DB bleibt unberuehrt."""
    db = tmp_path / "migration_test.db"
    monkeypatch.setattr(settings, "sqlite_path", str(db))

    cfg = Config(str(PROJEKT / "alembic.ini"))
    cfg.set_main_option("script_location", str(PROJEKT / "alembic"))
    return cfg, db


def _head(cfg) -> str:
    return ScriptDirectory.from_config(cfg).get_current_head()


def _verbindung(db):
    con = sqlite3.connect(db)
    con.row_factory = sqlite3.Row
    return con


def _schema(db) -> dict:
    """Spalten je Tabelle und alle Indexnamen der Datenbank."""
    with _verbindung(db) as con:
        spalten = {}
        for (tabelle,) in con.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        ).fetchall():
            spalten[tabelle] = {
                r["name"]: r for r in con.execute(f'PRAGMA table_info("{tabelle}")')
            }
        indizes = {
            r["name"]
            for r in con.execute(
                "SELECT name FROM sqlite_master WHERE type='index'"
            ).fetchall()
        }
    return {"spalten": spalten, "indizes": indizes}


def _version(db) -> str | None:
    with _verbindung(db) as con:
        row = con.execute("SELECT version_num FROM alembic_version").fetchone()
    return row["version_num"] if row else None


def _einfuegen(con, tabelle: str, **werte) -> None:
    """Zeile einfügen, ohne Pflichtspalten im Test erraten zu müssen.

    Alle ``NOT NULL``-Spalten ohne Server-Default, die nicht angegeben sind,
    bekommen einen Platzhalter -- so überlebt der Test spätere
    Schemaergänzungen, ohne dass jemand Spalten nachtragen muss.
    """
    pflicht = [
        zeile[1]
        for zeile in con.execute(f'PRAGMA table_info("{tabelle}")')
        if zeile[3] == 1 and zeile[4] is None and zeile[1] != "id"
    ]
    for name in pflicht:
        werte.setdefault(name, "test")
    spalten = ", ".join(f'"{name}"' for name in werte)
    platzhalter = ", ".join("?" for _ in werte)
    con.execute(
        f"INSERT INTO {tabelle} ({spalten}) VALUES ({platzhalter})",
        tuple(werte.values()),
    )


def _beobachteter_altbestand(cfg, db) -> None:
    """Kette bis zur Blockade laufen und den Ist-Zustand der Live-DB nachbauen.

    Beobachtet auf der Bestands-Instanz: ``shared`` und ``page_id`` existieren
    (ohne Inline-FK, ohne Index), ``ix_bboxes_review_status`` fehlt,
    ``ocr_result_id`` ist NOT NULL, ``alembic_version`` steht trotzdem noch
    auf ``a1b2c3d4e5f6``.
    """
    command.upgrade(cfg, "a1b2c3d4e5f6")
    with _verbindung(db) as con:
        con.execute("ALTER TABLE bboxes ADD COLUMN shared BOOLEAN NOT NULL DEFAULT 0")
        con.execute("ALTER TABLE bboxes ADD COLUMN page_id INTEGER")
        con.execute("DROP INDEX ix_bboxes_review_status")

        # ein Dokument mit einer Seite, einem OCR-Ergebnis und einer Box
        _einfuegen(
            con, "documents", id=1, filename="test.pdf", file_path="data/test.pdf"
        )
        _einfuegen(con, "document_pages", id=1, document_id=1, page_number=14)
        _einfuegen(
            con,
            "ocr_results",
            id=1,
            document_id=1,
            document_page_id=1,
            source="OLLAMA_VISION",
            text="Seiteninhalt",
        )
        _einfuegen(
            con,
            "bboxes",
            id=1,
            ocr_result_id=1,
            box_type="ocr",
            text="Rotary Club Dresden",
        )
        con.commit()


class TestFrischeDatenbank:
    """Der Zustand jeder neuen Installation -- vorher dauerhaft gescheitert."""

    def test_kette_erreicht_head(self, mig):
        cfg, db = mig
        command.upgrade(cfg, "head")

        assert db.exists()
        assert _version(db) == _head(cfg)

    def test_schema_ist_vollstaendig(self, mig):
        cfg, db = mig
        command.upgrade(cfg, "head")

        s = _schema(db)
        assert "shared" in s["spalten"]["bboxes"]
        assert "page_id" in s["spalten"]["bboxes"]
        assert "ix_bboxes_page_id" in s["indizes"]
        assert "ix_bboxes_review_status" in s["indizes"]
        assert s["spalten"]["bboxes"]["ocr_result_id"]["notnull"] == 0


class TestBeobachteterAltbestand:
    """Der Ist-Zustand der Bestands-Instanz -- vorher mit duplicate column gescheitert."""

    def test_kette_erreicht_head_obwohl_spalten_schon_da_sind(self, mig):
        cfg, db = mig
        _beobachteter_altbestand(cfg, db)

        assert _version(db) == "a1b2c3d4e5f6"
        command.upgrade(cfg, "head")

        assert _version(db) == _head(cfg)

    def test_indizes_und_nullability_werden_repariert(self, mig):
        cfg, db = mig
        _beobachteter_altbestand(cfg, db)
        command.upgrade(cfg, "head")

        s = _schema(db)
        assert "ix_bboxes_page_id" in s["indizes"]
        assert "ix_bboxes_review_status" in s["indizes"]
        assert s["spalten"]["bboxes"]["ocr_result_id"]["notnull"] == 0

    def test_bestandsdaten_ueberleben_den_tabellenumbau(self, mig):
        cfg, db = mig
        _beobachteter_altbestand(cfg, db)
        command.upgrade(cfg, "head")

        with _verbindung(db) as con:
            box = con.execute("SELECT * FROM bboxes WHERE id = 1").fetchone()
        assert box["text"] == "Rotary Club Dresden"
        assert box["box_type"] == "ocr"
        assert box["shared"] == 0

    def test_page_id_wird_aus_dem_ocr_ergebnis_gefuellt(self, mig):
        cfg, db = mig
        _beobachteter_altbestand(cfg, db)
        command.upgrade(cfg, "head")

        with _verbindung(db) as con:
            box = con.execute("SELECT page_id FROM bboxes WHERE id = 1").fetchone()
        assert box["page_id"] == 1

    def test_notiz_ohne_ocr_bezug_ist_speicherbar(self, mig):
        """Vorher unmoeglich: ocr_result_id war NOT NULL, die Validierung in
        api/notes.py verlangt aber genau die Kombination page_id ohne
        ocr_result_id."""
        cfg, db = mig
        _beobachteter_altbestand(cfg, db)
        command.upgrade(cfg, "head")

        with _verbindung(db) as con:
            _einfuegen(
                con,
                "bboxes",
                box_type="note",
                note_text="nur Seite",
                note_author="tester",
                page_id=1,
            )
            con.commit()
            row = con.execute(
                "SELECT note_text, page_id, ocr_result_id FROM bboxes "
                "WHERE box_type = 'note'"
            ).fetchone()
        assert row["note_text"] == "nur Seite"
        assert row["page_id"] == 1
        assert row["ocr_result_id"] is None


class TestWortTabelle:
    """Schema der durchsuchbaren Wort-Zeilen (Schritt 2)."""

    def test_tabelle_marke_und_indizes_sind_da(self, mig):
        cfg, db = mig
        command.upgrade(cfg, "head")

        s = _schema(db)
        assert "words" in s["spalten"]
        assert set(s["spalten"]["words"]) >= {
            "id",
            "bbox_id",
            "page_id",
            "ord",
            "text",
            "normalized",
        }
        assert "words_extracted_at" in s["spalten"]["bboxes"]
        assert {"ix_words_normalized", "ix_words_bbox_id", "ix_words_page_id"} <= s[
            "indizes"
        ]

    def test_downgrade_nimmt_tabelle_und_marke_weg(self, mig):
        cfg, db = mig
        command.upgrade(cfg, "head")

        command.downgrade(cfg, "p4g3b4ckf1ll")

        s = _schema(db)
        assert "words" not in s["spalten"]
        assert "words_extracted_at" not in s["spalten"]["bboxes"]
        assert _version(db) == "p4g3b4ckf1ll"


class TestWortGeometrie:
    """Schema der Geometrie-Stufe: Position + Schriftgroesse je Wort."""

    def test_spalten_und_marke_sind_da(self, mig):
        cfg, db = mig
        command.upgrade(cfg, "head")

        s = _schema(db)
        assert set(s["spalten"]["words"]) >= {
            "x1",
            "y1",
            "x2",
            "y2",
            "font_size",
            "tess_conf",
        }
        assert "words_geometry_at" in s["spalten"]["bboxes"]

    def test_bestandszeilen_ueberleben_den_spaltenzusatz(self, mig):
        """Eine Instanz mit bereits aufgebauten Wortzeilen bekommt die
        Spalten nachtraeglich -- die Zeilen bleiben gueltig, die Geometrie
        steht auf NULL, bis der eigene Lauf sie fuellt."""
        cfg, db = mig
        command.upgrade(cfg, "w0rd57ab1e")
        with _verbindung(db) as con:
            _einfuegen(
                con, "documents", id=1, filename="test.pdf", file_path="data/test.pdf"
            )
            _einfuegen(con, "document_pages", id=1, document_id=1, page_number=14)
            _einfuegen(
                con,
                "ocr_results",
                id=1,
                document_id=1,
                document_page_id=1,
                source="OLLAMA_VISION",
                text="Seiteninhalt",
            )
            _einfuegen(
                con, "bboxes", id=1, ocr_result_id=1, box_type="ocr", text="Rotary"
            )
            _einfuegen(
                con,
                "words",
                bbox_id=1,
                page_id=1,
                ord=0,
                text="Rotary",
                normalized="rotary",
            )
            con.commit()

        command.upgrade(cfg, "head")

        with _verbindung(db) as con:
            zeile = con.execute(
                "SELECT text, x1, font_size, tess_conf FROM words WHERE id = 1"
            ).fetchone()
        assert zeile["text"] == "Rotary"
        assert zeile["x1"] is None
        assert zeile["font_size"] is None
        assert zeile["tess_conf"] is None

    def test_downgrade_nimmt_spalten_und_marke_weg(self, mig):
        cfg, db = mig
        command.upgrade(cfg, "head")

        command.downgrade(cfg, "w0rd57ab1e")

        s = _schema(db)
        assert not {"x1", "y1", "x2", "y2", "font_size", "tess_conf"} & set(
            s["spalten"]["words"]
        )
        assert "words_geometry_at" not in s["spalten"]["bboxes"]
        assert _version(db) == "w0rd57ab1e"


class TestIdempotenz:
    """Ein zweiter Lauf darf weder Fehler werfen noch Daten anfassen."""

    def test_doppelter_lauf_ist_ein_noop(self, mig):
        cfg, db = mig
        _beobachteter_altbestand(cfg, db)
        command.upgrade(cfg, "head")
        stand = _schema(db)

        command.upgrade(cfg, "head")

        assert _version(db) == _head(cfg)
        assert _schema(db)["indizes"] == stand["indizes"]
        with _verbindung(db) as con:
            n = con.execute("SELECT count(*) FROM bboxes").fetchone()[0]
        assert n == 1


class TestHealthMeldetDenMigrationszustand:
    """/health ist der einzige Ort, an dem man einen steckenden
    Migrationslauf sieht -- vorher wurde der Fehler nur als Warnung
    geloggt und war damit unsichtbar."""

    def test_ok_status(self, monkeypatch):
        monkeypatch.setitem(MIGRATION_STATUS, "ok", True)
        monkeypatch.setitem(MIGRATION_STATUS, "applied", "p4g3b4ckf1ll")

        antwort = asyncio.run(health())

        assert antwort["status"] == "ok"
        assert antwort["migrations"]["applied"] == "p4g3b4ckf1ll"

    def test_migrationsfehler_gibt_503_mit_grund(self, monkeypatch):
        monkeypatch.setitem(MIGRATION_STATUS, "ok", False)
        monkeypatch.setitem(
            MIGRATION_STATUS,
            "error",
            "OperationalError: duplicate column name: shared",
        )

        antwort = asyncio.run(health())

        assert isinstance(antwort, JSONResponse)
        assert antwort.status_code == 503
        payload = json.loads(antwort.body)
        assert payload["status"] == "degraded"
        assert "duplicate column" in payload["migrations"]["error"]
