"""add_word_geometry: Wortpositionen + Schriftgroesse in ``words``

Revision ID: w0rdg30m3try
Revises: w0rd57ab1e
Create Date: 2026-12-07 00:00:00.000000

Der Geometrie-Lauf (``python -m src.rotary_archiv.ocr.word_geometry``)
braucht ein Ziel fuer Position und Schriftgroesse je Wort. Gemessen hat
sich die Variante mit den Spalten auf ``words`` gegenueber einer eigenen
Tabelle: die Suche liest Treffer ohnehin als Wort-Zeile, ein Join waere
nur fuer dieselbe Auskunft doppelt, und die Lebensdauer ist an die Zeile
gebunden -- ein Neuaufbau des Backfills legt die Geometrie mit derselben
Zeile still, statt verwaiste Zeilen zu hinterlassen.

Sechs Spalten, alle nullable -- bestehende Zeilen bleiben gueltig:

* ``x1``/``y1``/``x2``/``y2``: Rechteck des zugeordneten Tesseract-Wortes
  im 0-1000-Raster der Seite (dasselbe Raster wie ``bboxes.bbox_pixel``).
* ``font_size``: Schriftgroesse der Zeile in Punkten, aus hOCR ``x_size``
  bei 200 dpi umgerechnet.
* ``tess_conf``: Tesseract-Konfidenz des zugeordneten Wortes (0-100).

Dazu die Fortschrittsmarke ``bboxes.words_geometry_at`` -- dieselbe
Konstruktion wie ``words_extracted_at``: ``WHERE words_geometry_at IS
NULL`` ist die einzige Frage, die sich der Lauf vor jeder Seite stellt.

**Nur Schema, keine Daten.** Der Lauf selbst ist eigenstaendig, wieder-
holbar und unterbrechbar und wird wie der Wort-Backfill nach dem Deploy
gestartet.

Alle Schritte pruefen den Bestand, bevor sie anlegen -- dieselbe Regel wie
bei ``w0rd57ab1e``: eine Instanz, auf der die Spalten schon existieren,
laeuft ohne Fehler weiter.
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "w0rdg30m3try"
down_revision: str | None = "w0rd57ab1e"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Spalte: (Name, Typ)
WORDS_SPALTEN = (
    ("x1", sa.Integer()),
    ("y1", sa.Integer()),
    ("x2", sa.Integer()),
    ("y2", sa.Integer()),
    ("font_size", sa.Float()),
    ("tess_conf", sa.Integer()),
)

MARKEN_SPALTE = "words_geometry_at"


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)

    # ---------------------------------------------------- Fortschrittsmarke
    spalten = {c["name"] for c in inspector.get_columns("bboxes")}
    if MARKEN_SPALTE in spalten:
        print(f"  = bboxes.{MARKEN_SPALTE} vorhanden, uebersprungen")
    else:
        op.add_column(
            "bboxes",
            sa.Column(MARKEN_SPALTE, sa.DateTime(), nullable=True),
        )
        print(f"  + bboxes.{MARKEN_SPALTE} angelegt")

    # ------------------------------------------------------- Wort-Spalten
    vorhanden = {c["name"] for c in inspector.get_columns("words")}
    for name, typ in WORDS_SPALTEN:
        if name in vorhanden:
            print(f"  = words.{name} vorhanden, uebersprungen")
        else:
            op.add_column("words", sa.Column(name, typ, nullable=True))
            print(f"  + words.{name} angelegt")


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)

    vorhanden = {c["name"] for c in inspector.get_columns("words")}
    for name, _typ in WORDS_SPALTEN:
        if name in vorhanden:
            op.drop_column("words", name)
            print(f"  - words.{name} entfernt")

    if {c["name"] for c in inspector.get_columns("bboxes")} >= {MARKEN_SPALTE}:
        op.drop_column("bboxes", MARKEN_SPALTE)
        print(f"  - bboxes.{MARKEN_SPALTE} entfernt")
