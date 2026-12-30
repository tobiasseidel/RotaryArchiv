"""add_revoked_tokens: persistent widerrufene Session-Tokens

Revision ID: addrevokedtok01
Revises: w0rdg30m3try
Create Date: 2026-12-29 00:00:00.000000

Der Logout-Widerruf lag bisher nur im RAM: nach einem Neustart waren alte
Tokens bis zu ihrem Ablauf wieder gueltig. Diese Tabelle speichert nur den
SHA-256-Hash des Tokens mit seinem Ablaufzeitpunkt. Sie wird nur bei
Logout beschrieben; die Lesepruefung ist ein Primary-Key-Lookup.
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "addrevokedtok01"
down_revision: str | None = "w0rdg30m3try"
branch_labels: Sequence[str] | None = None
depends_on: Sequence[str] | None = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if "revoked_tokens" in inspector.get_table_names():
        return
    op.create_table(
        "revoked_tokens",
        sa.Column("token_hash", sa.String(length=64), primary_key=True),
        sa.Column("expires_at", sa.DateTime(), nullable=False),
    )
    op.create_index("ix_revoked_tokens_expires_at", "revoked_tokens", ["expires_at"])


def downgrade() -> None:
    op.drop_index("ix_revoked_tokens_expires_at", table_name="revoked_tokens")
    op.drop_table("revoked_tokens")
