"""Workspace administration and OIDC SSO (FR-22.1-22.3, FR-22.6).

Revision ID: 0016
Revises: 0015
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0016"
down_revision = "0015"
branch_labels = None
depends_on = None

APP_ROLE = "omniocr_app"
RLS_TABLES = ["workspace_members", "oidc_identities", "oidc_login_states", "sso_sessions"]


def upgrade() -> None:
    with op.batch_alter_table("workspaces") as b:
        b.add_column(sa.Column("slug", sa.String(length=64), nullable=True))
        b.add_column(sa.Column("policy", sa.JSON(), nullable=True))
        b.add_column(sa.Column("policy_version", sa.Integer(), nullable=False, server_default="0"))
        b.create_unique_constraint("uq_workspaces_tenant_slug", ["tenant_id", "slug"])
    with op.batch_alter_table("api_keys") as b:
        b.add_column(sa.Column("bound_workspace_id", sa.String(length=40), nullable=True))
    with op.batch_alter_table("audit_events") as b:
        b.add_column(sa.Column("scope_workspace_id", sa.String(length=40), nullable=True))
    op.create_table(
        "workspace_members",
        sa.Column("id", sa.String(length=40), primary_key=True),
        sa.Column("tenant_id", sa.String(length=40), nullable=False),
        sa.Column("workspace_id", sa.String(length=40), nullable=False),
        sa.Column("principal_id", sa.String(length=40), nullable=False),
        sa.Column("roles", sa.JSON(), nullable=True),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("granted_by", sa.String(length=40), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("tenant_id", "workspace_id", "principal_id"),
        sa.ForeignKeyConstraint(["tenant_id", "workspace_id"], ["workspaces.tenant_id", "workspaces.id"]),
        sa.ForeignKeyConstraint(["tenant_id", "principal_id"], ["principals.tenant_id", "principals.id"]),
    )
    op.create_table(
        "oidc_identities",
        sa.Column("id", sa.String(length=40), primary_key=True),
        sa.Column("tenant_id", sa.String(length=40), nullable=False),
        sa.Column("issuer", sa.String(length=300), nullable=False),
        sa.Column("subject", sa.String(length=255), nullable=False),
        sa.Column("principal_id", sa.String(length=40), nullable=False),
        sa.Column("linked_by", sa.String(length=40), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("tenant_id", "issuer", "subject"),
        sa.ForeignKeyConstraint(["tenant_id", "principal_id"], ["principals.tenant_id", "principals.id"]),
    )
    op.create_table(
        "oidc_login_states",
        sa.Column("id", sa.String(length=64), primary_key=True),
        sa.Column("tenant_id", sa.String(length=40), nullable=False),
        sa.Column("browser_hash", sa.String(length=64), nullable=False),
        sa.Column("nonce_hash", sa.String(length=64), nullable=False),
        sa.Column("code_verifier", sa.String(length=128), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_table(
        "sso_sessions",
        sa.Column("id", sa.String(length=40), primary_key=True),
        sa.Column("tenant_id", sa.String(length=40), nullable=False),
        sa.Column("principal_id", sa.String(length=40), nullable=False),
        sa.Column("secret_hash", sa.String(length=64), nullable=False),
        sa.Column("csrf_hash", sa.String(length=64), nullable=False),
        sa.Column("issuer", sa.String(length=300), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["tenant_id", "principal_id"], ["principals.tenant_id", "principals.id"]),
    )
    if op.get_bind().dialect.name != "postgresql":
        return
    for t in RLS_TABLES:
        op.execute(f"ALTER TABLE {t} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {t} FORCE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY tenant_isolation ON {t} "
            f"USING (tenant_id = current_setting('app.tenant_id', true)) "
            f"WITH CHECK (tenant_id = current_setting('app.tenant_id', true))"
        )
        op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {t} TO {APP_ROLE}")


def downgrade() -> None:
    for t in ("sso_sessions", "oidc_login_states", "oidc_identities", "workspace_members"):
        op.drop_table(t)
    with op.batch_alter_table("audit_events") as b:
        b.drop_column("scope_workspace_id")
    with op.batch_alter_table("api_keys") as b:
        b.drop_column("bound_workspace_id")
    with op.batch_alter_table("workspaces") as b:
        b.drop_constraint("uq_workspaces_tenant_slug", type_="unique")
        b.drop_column("policy_version")
        b.drop_column("policy")
        b.drop_column("slug")
