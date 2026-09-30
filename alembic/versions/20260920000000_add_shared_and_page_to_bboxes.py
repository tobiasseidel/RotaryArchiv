"""add_shared_and_page_to_bboxes

Revision ID: n0t3s00001
Revises: a1b2c3d4e5f6
Create Date: 2026-09-20 00:00:00.000000

"""
from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "n0t3s00001"
down_revision: Union[str, None] = "a1b2c3d4e5f6"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # shared-Flag für persönliche Notizen
    op.add_column(
        "bboxes",
        sa.Column("shared", sa.Boolean(), nullable=False, server_default="0"),
    )
    # page_id für Notizen ohne OCR-Bezug
    op.add_column(
        "bboxes",
        sa.Column(
            "page_id",
            sa.Integer(),
            sa.ForeignKey("document_pages.id", ondelete="SET NULL"),
            nullable=True,
        ),
    )
    op.create_index("ix_bboxes_page_id", "bboxes", ["page_id"])

    # ocr_result_id nullable machen (war NOT NULL)
    op.alter_column(
        "bboxes",
        "ocr_result_id",
        existing_type=sa.Integer(),
        nullable=True,
    )


def downgrade() -> None:
    op.drop_index("ix_bboxes_page_id", table_name="bboxes")
    op.drop_column("bboxes", "page_id")
    op.drop_column("bboxes", "shared")
    op.alter_column(
        "bboxes",
        "ocr_result_id",
        existing_type=sa.Integer(),
        nullable=False,
    )
