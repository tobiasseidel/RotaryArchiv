"""add_words_table: durchsuchbare Wort-Zeilen + Fortschrittsmarke

Revision ID: w0rd57ab1e
Revises: p4g3b4ckf1ll
Create Date: 2026-10-28 00:00:00.000000

Die Bestands-Abfrage "welche Seiten enthalten Wort X?" liest heute alle
103.643 ``bboxes.text`` und filtert in Python: 188 ms, und sie skaliert mit
der Zahl der Boxen. Gemessen auf einer Temp-DB mit demselben Inhalt: 0,05 bis
0,10 ms ueber einen Index. Deshalb die Wort-Zeilen als eigene Tabelle.

**Nur Schema, keine Daten.** Der Aufbau der 2,86 Mio Wort-Zeilen ist ein
eigenes, wiederholbares und unterbrechbares Kommando mit Fortschrittsausgabe
(``python -m src.rotary_archiv.ocr.word_backfill``) -- nicht Teil des
App-Starts. Die Spalte ``bboxes.words_extracted_at`` ist die Fortschrittsmarke
dafuer.

Wort-Geometrie (x/y/Breite/Hoehe je Wort) fehlt **bewusst**: die braucht
Tesseract-Laeufe ueber alle Seiten (gemessen: 3,2 s je Seite, rund 50 Minuten
mit vier Workern) und gehoert in eine zweite, getrennte Stufe.

Alle Schritte pruefen den Bestand, bevor sie anlegen -- dieselbe Regel wie bei
``n0t3s00001``: eine Instanz, auf der die Tabelle schon existiert, laeuft ohne
Fehler weiter.
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "w0rd57ab1e"
down_revision: str | None = "p4g3b4ckf1ll"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABELLE = "words"

INDIZEN = (
    ("ix_words_normalized", ["normalized"]),
    ("ix_words_bbox_id", ["bbox_id"]),
    ("ix_words_page_id", ["page_id"]),
)


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)

    # ---------------------------------------------------- Fortschrittsmarke
    spalten = {c["name"] for c in inspector.get_columns("bboxes")}
    if "words_extracted_at" in spalten:
        print("  = bboxes.words_extracted_at vorhanden, uebersprungen")
    else:
        op.add_column(
            "bboxes",
            sa.Column("words_extracted_at", sa.DateTime(), nullable=True),
        )
        print("  + bboxes.words_extracted_at angelegt")

    # ---------------------------------------------------------- Wort-Tabelle
    if inspector.has_table(TABELLE):
        print(f"  = {TABELLE} vorhanden, uebersprungen")
    else:
        op.create_table(
            TABELLE,
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("bbox_id", sa.Integer(), nullable=False),
            sa.Column("page_id", sa.Integer(), nullable=True),
            sa.Column("ord", sa.Integer(), nullable=False),
            sa.Column("text", sa.Text(), nullable=False),
            sa.Column("normalized", sa.Text(), nullable=False),
            sa.ForeignKeyConstraint(["bbox_id"], ["bboxes.id"], ondelete="CASCADE"),
            sa.ForeignKeyConstraint(
                ["page_id"], ["document_pages.id"], ondelete="SET NULL"
            ),
            sa.PrimaryKeyConstraint("id"),
        )
        print("  + words angelegt (leer -- Daten liefert der Backfill)")

    vorhanden = {i["name"] for i in inspector.get_indexes(TABELLE)}
    for name, spalten_ in INDIZEN:
        if name in vorhanden:
            print(f"  = {name} vorhanden, uebersprungen")
        else:
            op.create_index(name, TABELLE, spalten_, if_not_exists=True)
            print(f"  + {name} angelegt")


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)

    if inspector.has_table(TABELLE):
        op.drop_table(TABELLE)
        print(f"  - {TABELLE} entfernt")

    if {c["name"] for c in inspector.get_columns("bboxes")} >= {"words_extracted_at"}:
        op.drop_column("bboxes", "words_extracted_at")
        print("  - bboxes.words_extracted_at entfernt")
