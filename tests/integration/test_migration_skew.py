"""FR-35.4: version migration, recovery and rollback on SQLite (the PG path runs the same alembic chain
under tests/integration/test_migrations.py with the pg marker).

* down one revision and back up keeps existing jobs and results readable;
* the whole chain downgrades to empty and upgrades again;
* a database ahead of the code (code rolled back after a newer migration) refuses to start and is not
  touched; the documented rollback is restoring the pre-upgrade backup, which serves again."""

from __future__ import annotations

import shutil
import sqlite3

import pytest
from alembic import command
from fastapi.testclient import TestClient
from sqlalchemy import inspect, text
from tests.conftest import _make_app

from omniocr.api.app import create_app
from omniocr.app_context import build_context
from omniocr.data_factory.synth import generate
from omniocr.storage.db import SchemaSkewError, _config, make_engine, schema_status

pytestmark = pytest.mark.integration


def _dsn(var) -> str:  # type: ignore[no-untyped-def]
    return f"sqlite:///{var / 'omniocr.db'}"


def _result(ctx, key: str, job_id: str):  # type: ignore[no-untyped-def]
    with TestClient(create_app(ctx), raise_server_exceptions=False) as c:
        return c.get(f"/api/v1/jobs/{job_id}/result", headers={"Authorization": f"Bearer {key}"})


def _one_job(tmp_path):  # type: ignore[no-untyped-def]
    var = tmp_path / "var"
    app = _make_app(build_context(var))
    res = app.submit(generate(11), "mig")
    app.ctx.runner().run_until_idle()
    before = _result(app.ctx, app.a.api_key, res.job_id)
    assert before.status_code == 200
    app.ctx.db.dispose()
    return var, app, res.job_id, before.json()


def test_downgrade_one_step_and_upgrade_keeps_results(tmp_path) -> None:  # type: ignore[no-untyped-def]
    var, app, job_id, before = _one_job(tmp_path)
    head = schema_status(_dsn(var))["head"]
    command.downgrade(_config(_dsn(var)), "-1")
    st = schema_status(_dsn(var))
    assert st["state"] == "behind" and st["current"] != [head]
    ctx = build_context(var)
    assert schema_status(_dsn(var))["state"] == "current"
    after = _result(ctx, app.a.api_key, job_id)
    assert after.status_code == 200 and after.json()["document"] == before["document"]
    ctx.db.dispose()


def test_full_chain_downgrades_to_empty_and_back(tmp_path) -> None:  # type: ignore[no-untyped-def]
    dsn = _dsn(tmp_path)
    build_context(tmp_path).db.dispose()
    command.downgrade(_config(dsn), "base")
    eng = make_engine(dsn)
    assert set(inspect(eng).get_table_names()) <= {"alembic_version"}
    eng.dispose()
    assert schema_status(dsn)["state"] == "empty"
    command.upgrade(_config(dsn), "head")
    assert schema_status(dsn)["state"] == "current"


@pytest.mark.pg
def test_pg_chain_round_trip_and_ahead_refusal(tmp_path) -> None:  # type: ignore[no-untyped-def]
    from tests.conftest import _pg_db

    for db in _pg_db():
        dsn = db.dsn
        db.dispose()
        command.downgrade(_config(dsn), "base")
        assert schema_status(dsn)["state"] == "empty"
        command.upgrade(_config(dsn), "head")
        assert schema_status(dsn)["state"] == "current"
        eng = make_engine(dsn)
        with eng.begin() as conn:
            conn.execute(text("UPDATE alembic_version SET version_num = '9001_future'"))
        eng.dispose()
        with pytest.raises(SchemaSkewError):
            build_context(tmp_path / "var", dsn=dsn, app_role="omniocr_app")
        assert schema_status(dsn)["current"] == ["9001_future"]


def test_newer_schema_refuses_start_and_backup_restore_rolls_back(tmp_path) -> None:  # type: ignore[no-untyped-def]
    var, app, job_id, before = _one_job(tmp_path)
    backup = tmp_path / "backup"
    backup.mkdir()
    with sqlite3.connect(var / "omniocr.db") as src, sqlite3.connect(backup / "omniocr.db") as dst:
        src.backup(dst)
    shutil.copytree(var / "artifacts", backup / "artifacts")

    eng = make_engine(_dsn(var))
    with eng.begin() as conn:  # a newer release migrated this database
        conn.execute(text("UPDATE alembic_version SET version_num = '9001_future'"))
        conn.execute(text("CREATE TABLE future_feature (id INTEGER PRIMARY KEY)"))
    eng.dispose()
    with pytest.raises(SchemaSkewError) as e:
        build_context(var)
    assert e.value.code == "SCHEMA_AHEAD"
    st = schema_status(_dsn(var))
    assert st["state"] == "ahead" and st["current"] == ["9001_future"]
    eng = make_engine(_dsn(var))
    assert "future_feature" in inspect(eng).get_table_names()
    eng.dispose()

    (var / "omniocr.db").unlink()
    for suffix in ("-wal", "-shm"):
        (var / f"omniocr.db{suffix}").unlink(missing_ok=True)
    shutil.copy2(backup / "omniocr.db", var / "omniocr.db")
    ctx = build_context(var)
    restored = _result(ctx, app.a.api_key, job_id)
    assert restored.status_code == 200 and restored.json()["document"] == before["document"]
    with TestClient(create_app(ctx), raise_server_exceptions=False) as c:
        assert c.get("/api/v1/health/ready").status_code == 200
    ctx.db.dispose()


@pytest.mark.parametrize("workbench", [False, True])
def test_both_published_review_schemas_upgrade(tmp_path, workbench: bool) -> None:  # type: ignore[no-untyped-def]
    dsn = _dsn(tmp_path)
    config = _config(dsn)
    command.upgrade(config, "0020" if workbench else "0021")
    if workbench:
        with sqlite3.connect(tmp_path / "omniocr.db") as conn:
            conn.execute("ALTER TABLE review_decisions DROP COLUMN note")
            conn.execute("ALTER TABLE review_items ADD COLUMN number_index VARCHAR(16)")
    command.upgrade(config, "head")
    assert schema_status(dsn)["state"] == "current"
    with sqlite3.connect(tmp_path / "omniocr.db") as conn:
        conn.execute("SELECT note FROM review_decisions")
        conn.execute("SELECT number_index FROM review_items")
        conn.execute("SELECT id FROM contract_ballots")
