from __future__ import annotations

from datetime import timedelta
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, IntegrityError

from omniocr.domain.ids import TenantScope, new_id
from omniocr.identity.service import AuthError, IdentityService, authorize
from omniocr.storage.artifacts import ArtifactStore
from omniocr.storage.db import Database, is_pg
from omniocr.storage.models import Artifact, Document, Workspace
from omniocr.storage.repo import Repo, TenantViolation

pytestmark = pytest.mark.security


def _scopes(db: Database) -> tuple[TenantScope, TenantScope]:
    ids = IdentityService(db)
    a, b = ids.bootstrap("tenant-a"), ids.bootstrap("tenant-b")
    return ids.authenticate(a.api_key), ids.authenticate(b.api_key)


def test_repo_never_returns_other_tenant_rows(db: Database, tmp_path: Path) -> None:
    sa, sb = _scopes(db)
    store = ArtifactStore(tmp_path / "art")
    with db.tenant_session(sa) as s:
        art = store.put_bytes(
            Repo(s, sa), b"%PDF-a", kind="source", media_type="application/pdf", visible=True
        )
        art_id = art.id
    with db.tenant_session(sb) as s:
        repo = Repo(s, sb)
        assert repo.get(Artifact, art_id) is None
        with pytest.raises(FileNotFoundError):
            store.read(repo, art_id)
    with db.tenant_session(sa) as s:
        _, data = store.read(Repo(s, sa), art_id)
        assert data == b"%PDF-a"


def test_repo_rejects_writes_for_other_tenant(db: Database) -> None:
    sa, sb = _scopes(db)
    with db.tenant_session(sa) as s, pytest.raises(TenantViolation):
        Repo(s, sa).add(Workspace(id=new_id("ws"), tenant_id=sb.tenant_id, name="x"))


def test_composite_fk_blocks_cross_tenant_parent(db: Database, tmp_path: Path) -> None:
    sa, sb = _scopes(db)
    store = ArtifactStore(tmp_path / "art")
    with db.tenant_session(sa) as s:
        art_id = store.put_bytes(Repo(s, sa), b"x", kind="source", media_type="application/pdf").id
    with pytest.raises((IntegrityError, DBAPIError)), db.tenant_session(sb) as s:
        s.add(
            Document(
                id=new_id("doc"),
                tenant_id=sb.tenant_id,
                workspace_id=sb.workspace_id,
                source_artifact_id=art_id,
                filename="f",
                media_type="application/pdf",
                sha256="0" * 64,
            )
        )
        s.flush()


@pytest.mark.pg
def test_pg_rls_hides_rows_even_with_raw_sql(db: Database) -> None:
    if not is_pg(db.engine):
        pytest.skip("RLS check is PostgreSQL-only")
    sa, sb = _scopes(db)
    with db.tenant_session(sb) as s:
        rows = s.execute(text("SELECT tenant_id FROM workspaces")).scalars().all()
        assert set(rows) == {sb.tenant_id}
        assert (
            s.execute(
                text("SELECT count(*) FROM api_keys WHERE tenant_id = :t"), {"t": sa.tenant_id}
            ).scalar()
            == 0
        )
    with pytest.raises(DBAPIError), db.tenant_session(sb) as s:
        s.execute(
            text("INSERT INTO workspaces (id, tenant_id, name, created_at) VALUES ('w', :t, 'x', now())"),
            {"t": sa.tenant_id},
        )
    with db.tenant_session(sb) as s:
        role = s.execute(
            text("SELECT rolbypassrls OR rolsuper FROM pg_roles WHERE rolname = current_user")
        ).scalar()
        assert role is False


def test_api_key_lifecycle(db: Database) -> None:
    ids = IdentityService(db)
    boot = ids.bootstrap("t")
    admin = ids.authenticate(boot.api_key)
    viewer_id = ids.create_principal(admin, "v", {"viewer"})
    key = ids.create_api_key(admin, viewer_id, ttl=timedelta(hours=1))
    viewer = ids.authenticate(key)
    assert viewer.roles == frozenset({"viewer"})
    with pytest.raises(AuthError):
        authorize(viewer, "jobs:create")
    with pytest.raises(AuthError):
        ids.create_principal(viewer, "x", {"admin"})
    new = ids.rotate(admin, key)
    with pytest.raises(AuthError):
        ids.authenticate(key)
    assert ids.authenticate(new).principal_id == viewer_id
    ids.revoke(admin, new)
    with pytest.raises(AuthError):
        ids.authenticate(new)
    expired = ids.create_api_key(admin, viewer_id, ttl=timedelta(seconds=-1))
    with pytest.raises(AuthError):
        ids.authenticate(expired)
    for bad in ["", "ok.x.y", f"ok.{boot.tenant_id}.nope.secret", boot.api_key + "x"]:
        with pytest.raises(AuthError):
            ids.authenticate(bad)


def test_key_from_other_tenant_cannot_be_replayed_with_swapped_tenant(db: Database) -> None:
    ids = IdentityService(db)
    a, b = ids.bootstrap("a"), ids.bootstrap("b")
    _, ta, prefix, secret = a.api_key.split(".")
    with pytest.raises(AuthError):
        ids.authenticate(f"ok.{b.tenant_id}.{prefix}.{secret}")


def test_plaintext_key_not_stored(db: Database) -> None:
    ids = IdentityService(db)
    boot = ids.bootstrap("t")
    scope = ids.authenticate(boot.api_key)
    secret = boot.api_key.split(".")[-1]
    with db.tenant_session(scope) as s:
        dump = " ".join(str(r) for r in s.execute(text("SELECT * FROM api_keys")).all())
    assert secret not in dump
