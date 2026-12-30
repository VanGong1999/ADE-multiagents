"""Distinguish a lost server from a rejected query without forwarding database text."""

import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.exc import OperationalError
from sqlalchemy.exc import TimeoutError as PoolTimeout

from omniocr.api.errors import database_unavailable, install
from omniocr.cli.main import main


@pytest.mark.parametrize(
    "code,expected",
    [
        ("08006", True),
        ("57P01", True),
        ("57P02", True),
        ("57P03", True),
        ("53300", True),
        ("42501", False),
        ("40001", False),
        ("42601", False),
    ],
)
def test_connection_errors_only(code, expected):
    class Origin(Exception):
        sqlstate = code

    assert database_unavailable(OperationalError("private query", None, Origin())) is expected


@pytest.mark.parametrize("method", ["GET", "POST"])
def test_pool_exhaustion_never_advises_resubmitting_an_unconfirmed_write(method):
    app = FastAPI()
    install(app)

    @app.api_route("/data", methods=[method])
    def query():
        raise PoolTimeout("private connection string")

    with TestClient(app) as client:
        r = client.request(method, "/data")
        assert r.status_code == 503 and r.headers["Retry-After"] == "2"
        assert r.json()["code"] == "DATABASE_UNAVAILABLE"
        assert r.json()["retryable"] == (method == "GET")
        assert "private" not in r.text


def test_pg_role_cannot_fall_back_to_sqlite(monkeypatch, tmp_path, capsys):
    monkeypatch.delenv("OMNIOCR_DSN", raising=False)
    assert main(["serve", "--var", str(tmp_path), "--pg-app-role", "omniocr_app"]) == 2
    assert json.loads(capsys.readouterr().out) == {"error": "POSTGRES_DSN_REQUIRED"}
    assert not (tmp_path / "omniocr.db").exists()
