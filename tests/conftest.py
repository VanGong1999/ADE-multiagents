from __future__ import annotations

import io
import json
import os
import secrets
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from omniocr.app_context import AppContext, build_context
from omniocr.config import active_approval
from omniocr.data_factory.synth import SynthDoc, generate
from omniocr.domain.ids import TenantScope
from omniocr.identity.service import IdentityService
from omniocr.storage.db import Database, migrate


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    pg_dsn = os.environ.get("OMNIOCR_PG_DSN")
    for item in items:
        live = item.get_closest_marker("live")
        if live is not None:
            approval_id = live.kwargs.get("approval") or (live.args[0] if live.args else None)
            if not approval_id or active_approval(str(approval_id)) is None:
                item.add_marker(pytest.mark.skip(reason=f"live: no active approval file for {approval_id}"))
        if item.get_closest_marker("pg") is not None and not pg_dsn:
            item.add_marker(pytest.mark.skip(reason="pg: OMNIOCR_PG_DSN not set"))


def _sqlite_db(tmp: Path) -> Database:
    dsn = f"sqlite:///{tmp / 'omniocr.db'}"
    migrate(dsn)
    return Database(dsn)


def _pg_db() -> Iterator[Database]:
    base = os.environ["OMNIOCR_PG_DSN"]
    name = f"omniocr_test_{secrets.token_hex(4)}"
    admin = create_engine(base, isolation_level="AUTOCOMMIT")
    with admin.connect() as c:
        c.execute(text(f"CREATE DATABASE {name}"))
    try:
        dsn = make_url(base).set(database=name).render_as_string(hide_password=False)
        migrate(dsn)
        db = Database(dsn, app_role="omniocr_app")
        try:
            yield db
        finally:
            db.dispose()
    finally:
        with admin.connect() as c:
            c.execute(text(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)"))
        admin.dispose()


@pytest.fixture(params=["sqlite", pytest.param("pg", marks=pytest.mark.pg)])
def db(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[Database]:
    if request.param == "sqlite":
        d = _sqlite_db(tmp_path)
        yield d
        d.dispose()
    else:
        yield from _pg_db()


@pytest.fixture
def sqlite_db(tmp_path: Path) -> Iterator[Database]:
    d = _sqlite_db(tmp_path)
    yield d
    d.dispose()


# ---------------------------------------------------------------- application fixtures


CONTRACT_FIELDS = [
    {"name": "contract_no", "aliases": ["合同编号"], "type": "identifier", "critical": True},
    {"name": "amount", "aliases": ["金额"], "type": "amount", "critical": True},
    {"name": "date", "aliases": ["签订日期"], "type": "date"},
]


@dataclass
class Tenant:
    scope: TenantScope
    api_key: str


@dataclass
class App:
    ctx: AppContext
    a: Tenant
    b: Tenant

    def register(self, doc: SynthDoc) -> None:
        (self.ctx.fixture_dir / f"{doc.sha256}.json").write_text(
            json.dumps(doc.ground_truth, ensure_ascii=False), encoding="utf-8"
        )

    def submit(
        self,
        doc: SynthDoc,
        key: str | None = None,
        tenant: Tenant | None = None,
        options: dict | None = None,
        filename: str = "contract.pdf",
    ):
        self.register(doc)
        t = tenant or self.a
        return self.ctx.intake.submit(
            t.scope,
            filename,
            io.BytesIO(doc.pdf),
            key,
            {"fields": CONTRACT_FIELDS} if options is None else options,
        )


def _make_app(ctx: AppContext) -> App:
    ids = IdentityService(ctx.db)
    tenants = []
    for name in ("tenant-a", "tenant-b"):
        boot = ids.bootstrap(name)
        admin = ids.authenticate(boot.api_key)
        op = ids.create_principal(admin, f"{name}-operator", {"operator", "reviewer"})
        key = ids.create_api_key(admin, op)
        tenants.append(Tenant(ids.authenticate(key), key))
    return App(ctx, tenants[0], tenants[1])


@pytest.fixture
def app(tmp_path: Path) -> Iterator[App]:
    ctx = build_context(tmp_path / "var")
    yield _make_app(ctx)
    ctx.db.dispose()


@pytest.fixture(params=["sqlite", pytest.param("pg", marks=pytest.mark.pg)])
def app_any(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[App]:
    if request.param == "sqlite":
        ctx = build_context(tmp_path / "var")
        yield _make_app(ctx)
        ctx.db.dispose()
        return
    for db in _pg_db():
        ctx = build_context(tmp_path / "var", dsn=db.dsn, app_role="omniocr_app")
        yield _make_app(ctx)
        ctx.db.dispose()


@pytest.fixture
def synth() -> SynthDoc:
    return generate(42, pages=2)
