"""Keep upload membership on the original workspace-scoped document."""

import sqlalchemy as sa
from alembic import op

revision = "0019"
down_revision = "0018"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("documents", sa.Column("batch_id", sa.String(40), nullable=True))
    op.create_index("ix_documents_batch", "documents", ["tenant_id", "workspace_id", "batch_id"])
    op.create_index("ix_jobs_document_time", "jobs", ["document_id", "created_at", "id"])


def downgrade() -> None:
    op.drop_index("ix_jobs_document_time", table_name="jobs")
    op.drop_index("ix_documents_batch", table_name="documents")
    op.drop_column("documents", "batch_id")
