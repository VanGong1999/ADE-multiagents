"""Per-page classification, printed label, render geometry/decode record and render checkpoint (FR-02).

Revision ID: 0007
Revises: 0006
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("pages") as batch:
        batch.add_column(sa.Column("page_class", sa.String(length=16), nullable=True))
        batch.add_column(sa.Column("printed_label", sa.String(length=64), nullable=True))
        batch.add_column(sa.Column("content_class", sa.String(length=16), nullable=True))
        batch.add_column(sa.Column("render_meta", sa.JSON(), nullable=True))
        batch.add_column(sa.Column("render_source_sha256", sa.String(length=64), nullable=True))
        batch.add_column(sa.Column("checkpointed_at", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("pages") as batch:
        for c in (
            "checkpointed_at",
            "render_source_sha256",
            "render_meta",
            "content_class",
            "printed_label",
            "page_class",
        ):
            batch.drop_column(c)
