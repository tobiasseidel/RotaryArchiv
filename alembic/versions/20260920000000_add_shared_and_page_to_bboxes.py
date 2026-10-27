"""add_shared_and_page_to_bboxes

Revision ID: n0t3s00001
Revises: a1b2c3d4e5f6
Create Date: 2026-09-20 00:00:00.000000

Idempotent: Diese Migration war auf SQLite nie ausfuehrbar und hat die Kette
blockiert. Nachgemessen (27.10.2026):

* ``add_column`` mit **Inline-ForeignKey** scheitert bei SQLite mit
  ``NotImplementedError: No support for ALTER of constraints`` -- betraf
  ``page_id`` und damit **jede frische Installation**.
* Auf Instanzen, auf denen ``shared``/``page_id`` auf anderem Weg schon
  existierten, scheiterte die Migration mit
  ``sqlite3.OperationalError: duplicate column name: shared``.
* ``alter_column(nullable=...)`` erzeugt bei SQLite
  ``near "ALTER": syntax error``; das geht nur per ``batch_alter_table``.

Weil ``main.py`` den Fehler lediglich als Warnung loggte, blieb die Kette auf
``a1b2c3d4e5f6`` stecken und **alle** spaeteren Migrationen blieben wirkungslos.

Die Werte werden deshalb vor jedem Schritt aus dem Bestand gelesen (``PRAGMA
table_info``/``sqlite_master``) statt aus dem Modell. Bereits vorhandene
Elemente werden uebersprungen -- so laeuft die Migration auf frischen
Datenbanken, auf halb migrierten Datenbanken und auf Datenbanken, auf denen
sie bereits lief, jeweils zu Ende.
"""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "n0t3s00001"
down_revision: Union[str, None] = "a1b2c3d4e5f6"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _spalten(tabelle: str) -> dict:
    """Spalten der Tabelle laut Datenbestand (nicht laut Modell)."""
    return {c["name"]: c for c in sa.inspect(op.get_bind()).get_columns(tabelle)}


def _indizes(tabelle: str) -> set:
    """Indizes der Tabelle laut Datenbestand."""
    return {i["name"] for i in sa.inspect(op.get_bind()).get_indexes(tabelle)}


def upgrade() -> None:
    spalten = _spalten("bboxes")
    indizes = _indizes("bboxes")

    # shared-Flag für persönliche Notizen
    if "shared" in spalten:
        print("  = bboxes.shared vorhanden, uebersprungen")
    else:
        op.add_column(
            "bboxes",
            sa.Column("shared", sa.Boolean(), nullable=False, server_default="0"),
        )
        print("  + bboxes.shared angelegt")

    # page_id für Notizen ohne OCR-Bezug
    if "page_id" in spalten:
        print("  = bboxes.page_id vorhanden, uebersprungen")
    else:
        # bewusst OHNE ForeignKey: SQLite verweigert das Anlegen einer Spalte
        # mit Inline-Constraint (NotImplementedError, s. Moduldocstring).
        # Die Beziehung steht weiterhin im Modell (BBox.page) -- SQLite
        # erzwingt Foreign Keys ohnehin nur mit PRAGMA foreign_keys=ON, das
        # in dieser Anwendung nirgends gesetzt wird.
        op.add_column("bboxes", sa.Column("page_id", sa.Integer(), nullable=True))
        print("  + bboxes.page_id angelegt (ohne Inline-FK, SQLite kann das nicht)")

    if "ix_bboxes_page_id" in indizes:
        print("  = ix_bboxes_page_id vorhanden, uebersprungen")
    else:
        op.create_index("ix_bboxes_page_id", "bboxes", ["page_id"], if_not_exists=True)
        print("  + ix_bboxes_page_id angelegt")

    if spalten.get("ocr_result_id", {}).get("nullable", True):
        print("  = bboxes.ocr_result_id ist bereits nullable, uebersprungen")
    else:
        # ALTER TABLE ... DROP NOT NULL kann SQLite nicht (syntax error), nur
        # der Copy-and-Move-Umbau ueber batch_alter_table. Gemessen auf der
        # Test-Instanz: 103.643 Zeilen / 322 MB in 5,3 s; Spalten, Indizes,
        # Foreign Keys und Zeilen bleiben erhalten.
        print("  ~ bboxes.ocr_result_id wird nullable (Tabellenumbau, einmalig)")
        with op.batch_alter_table("bboxes") as batch_op:
            batch_op.alter_column(
                "ocr_result_id", existing_type=sa.Integer(), nullable=True
            )
        print("  ~ Tabellenumbau abgeschlossen")


def downgrade() -> None:
    spalten = _spalten("bboxes")
    indizes = _indizes("bboxes")

    if "ix_bboxes_page_id" in indizes:
        op.drop_index("ix_bboxes_page_id", table_name="bboxes")
    if "page_id" in spalten:
        op.drop_column("bboxes", "page_id")
    if "shared" in spalten:
        op.drop_column("bboxes", "shared")

    if not spalten.get("ocr_result_id", {}).get("nullable", True):
        return
    leer = (
        op.get_bind()
        .execute(sa.text("SELECT count(*) FROM bboxes WHERE ocr_result_id IS NULL"))
        .scalar()
    )
    if leer:
        print(
            f"  ! bboxes.ocr_result_id bleibt nullable: {leer} Zeilen ohne "
            "ocr_result_id, ein Tabellenumbau wuerde sie verlieren"
        )
        return
    with op.batch_alter_table("bboxes") as batch_op:
        batch_op.alter_column(
            "ocr_result_id", existing_type=sa.Integer(), nullable=False
        )
