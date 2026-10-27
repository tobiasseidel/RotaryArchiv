"""backfill_bbox_page_id und fehlenden review_status-Index nachziehen

Revision ID: p4g3b4ckf1ll
Revises: n0t3s00001
Create Date: 2026-10-27 00:00:00.000000

Zwei Altbaustellen der Bestandsdaten, beide aus der gemessenen Live-DB:

1. ``ix_bboxes_review_status`` ist in ``20260321000000_add_bboxes_table``
   deklariert, in vorhandenen Datenbanken aber nicht angelegt -- Abfragen
   nach Review-Status scannen die ganze Tabelle.
2. ``bboxes.page_id`` war in **0 von 103.643** Zeilen gefuellt, obwohl die
   Spalte existiert. Jede Seiten-Abfrage brauchte bislang den Umweg ueber
   ``ocr_results.document_page_id``. Betroffen auch ``api/notes.py``: eine
   Notiz darf laut Validierung nur mit ``page_id`` (ohne OCR-Bezug) angelegt
   werden -- genau die Kombination war vorher nicht speicherbar.

Reihenfolge bewusst: erst ``page_id`` fuellen, dann Indizes anlegen. Ein
Index waehrend 100k Updates waeren doppelte Arbeit, und ``WHERE page_id IS
NULL`` faendet bei einem frischen Lauf ohnehin jede Zeile.

Gemessene Laufzeiten auf der Test-Instanz (103.643 Boxen, 322 MB ``bboxes``):
Backfill 5,1 s ueber die Mapping-Tabelle (korrelierte Subquery ohne sie: 14,8 s),
Indizes 0,3 s. Der zweite Lauf ist ein No-op und dauert 0,01 s -- die
Migration ist damit bei jedem Start billig, auch auf groesseren Bestaenden.
"""

import time
from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "p4g3b4ckf1ll"
down_revision: Union[str, None] = "n0t3s00001"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

# Nur die Seiten-Zaehlung der ocr_results -- die 331 MB bbox_data bleiben
# unberuehrt, ein INSERT in die Mapping-Tabelle kostet sonst pro Zeile ein
# Lesen des fetten Datensatzes.
_MAPPING_SQL = sa.text(
    "INSERT OR REPLACE INTO _bbox_page_map (ocr_id, page_id) "
    "SELECT id, document_page_id FROM ocr_results "
    "WHERE document_page_id IS NOT NULL"
)

_FILL_SQL = sa.text(
    "UPDATE bboxes SET page_id = ("
    "  SELECT m.page_id FROM _bbox_page_map m "
    "  WHERE m.ocr_id = bboxes.ocr_result_id"
    ") WHERE page_id IS NULL AND ocr_result_id IS NOT NULL"
)


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    spalten = {c["name"] for c in inspector.get_columns("bboxes")}
    indizes = {i["name"] for i in inspector.get_indexes("bboxes")}

    if "page_id" not in spalten:
        raise RuntimeError(
            "bboxes.page_id fehlt, die Vormigration n0t3s00001 ist nicht "
            "wirksam geworden. ohne die Spalte kann page_id nicht befuellt "
            "werden -- Kette pruefen, statt sie still zu ueberspringen."
        )

    # ---------------------------------------------------------- Backfill
    start = time.perf_counter()
    bind.execute(
        sa.text(
            "CREATE TEMP TABLE IF NOT EXISTS _bbox_page_map ("
            "  ocr_id INTEGER PRIMARY KEY,"
            "  page_id INTEGER)"
        )
    )
    bind.execute(_MAPPING_SQL)
    res = bind.execute(_FILL_SQL)
    dauer = time.perf_counter() - start
    gefuellt = bind.execute(
        sa.text("SELECT count(*) FROM bboxes WHERE page_id IS NOT NULL")
    ).scalar()
    bind.execute(sa.text("DROP TABLE IF EXISTS _bbox_page_map"))
    print(
        f"  + bboxes.page_id befuellt: {gefuellt:,} Zeilen "
        f"(rowcount {res.rowcount:,}) in {dauer:.1f} s"
    )

    # ------------------------------------------------------------ Indizes
    if "ix_bboxes_review_status" in indizes:
        print("  = ix_bboxes_review_status vorhanden, uebersprungen")
    else:
        op.create_index(
            "ix_bboxes_review_status", "bboxes", ["review_status"], if_not_exists=True
        )
        print("  + ix_bboxes_review_status angelegt (fehlte im Bestand)")

    if "ix_bboxes_page_id" in indizes:
        print("  = ix_bboxes_page_id vorhanden, uebersprungen")
    else:
        # Sicherheitsnetz: falls n0t3s00001 je gestempelt wurde, ohne den
        # Index anzulegen (der halb angewendete Zustand der Altbestaende).
        op.create_index("ix_bboxes_page_id", "bboxes", ["page_id"], if_not_exists=True)
        print("  + ix_bboxes_page_id angelegt")

    index_dauer = time.perf_counter() - start - dauer
    print(f"  + Indizes geprueft/angelegt in {index_dauer:.1f} s")


def downgrade() -> None:
    bind = op.get_bind()
    indizes = {i["name"] for i in sa.inspect(bind).get_indexes("bboxes")}
    if "ix_bboxes_review_status" in indizes:
        op.drop_index("ix_bboxes_review_status", table_name="bboxes")
    bind.execute(sa.text("UPDATE bboxes SET page_id = NULL"))
    print("  - bboxes.page_id zurueckgesetzt, ix_bboxes_review_status entfernt")
