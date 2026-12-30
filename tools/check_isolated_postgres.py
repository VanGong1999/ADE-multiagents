"""Run PostgreSQL checks in disposable, socket-only clusters (ADR 0006)."""

from __future__ import annotations

import argparse
import os
import shutil
import signal
import subprocess
import sys
import tempfile
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BIN = Path(
    os.environ.get(
        "OMNIOCR_TEST_PG_BIN", ROOT / ".tools/pg/venv/lib/python3.12/site-packages/pgserver/pginstall/bin"
    )
)


def _bin() -> Path:
    return Path(os.environ.get("OMNIOCR_TEST_PG_BIN", BIN))


def clean_env() -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith(("PG", "OMNIOCR_"))}
    env["OMNIOCR_PG_BIN"] = str(_bin())
    env["OMNIOCR_TEST_PG_BIN"] = str(_bin())
    env["OMNIOCR_PRIVATE_TMP"] = "1"
    return env


@contextmanager
def isolated_cluster(
    *, during_outage: Callable[[], None] | None = None
) -> Iterator[tuple[str, Callable[[], None]]]:
    """Only the cluster created here can be interrupted. No caller-supplied DSN or data directory."""
    if not all((_bin() / name).is_file() for name in ("pg_ctl", "psql", "postgres", "initdb")):
        raise SystemExit("Missing project PostgreSQL binaries (ADR 0006)")
    env = clean_env()
    parent = Path(env.get("TMPDIR") or ROOT / "var").resolve()
    parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="ade-pg-", dir=parent) as temp:
        root = Path(temp)
        controller = root / "ops/pg/pg_ctl.sh"
        controller.parent.mkdir(parents=True)
        shutil.copy2(ROOT / "ops/pg/pg_ctl.sh", controller)
        socket = root / "var/pg/sock"
        if len(os.fsencode(socket / ".s.PGSQL.5432")) >= 104:
            raise SystemExit("Set TMPDIR to a shorter private path for PostgreSQL sockets")
        dsn = f"postgresql+psycopg://omniocr_owner@/omniocr?host={socket}"

        def start() -> None:
            run = subprocess.run([controller, "start"], env=env, capture_output=True, text=True, timeout=90)
            if run.returncode:
                raise RuntimeError("Isolated PostgreSQL startup failed: " + run.stderr[:500])
            if run.stdout.strip() != dsn:
                raise RuntimeError("Unexpected test database location")

        def crash_restart() -> None:
            data = root / "var/pg/data"
            if not (data / "postmaster.pid").is_file() or data.resolve() != data:
                raise RuntimeError("Private test cluster is not running")
            subprocess.run(
                [_bin() / "pg_ctl", "-D", data, "-m", "immediate", "-w", "stop"],
                env=env,
                check=True,
                capture_output=True,
                timeout=75,
            )
            try:
                if during_outage:
                    during_outage()
            finally:
                start()

        try:
            start()
            yield dsn, crash_restart
        finally:
            subprocess.run([controller, "stop"], env=env, check=True, timeout=75)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--suite", choices=("agent", "contract", "integration", "security", "recovery"))
    parser.add_argument(
        "--case",
        choices=(
            "publication",
            "handoff",
            "takeover",
            "local_cpu",
            "batch",
            "joint",
            "watermark",
            "stream",
            "failover",
        ),
        help="One isolated recovery case",
    )
    parser.add_argument("--bin-dir", type=Path, default=BIN, help="PostgreSQL 16 executable directory")
    args = parser.parse_args()
    binaries = args.bin_dir.resolve()
    if binaries != BIN.resolve():
        version = subprocess.check_output(
            [binaries / "postgres", "--version"], env=clean_env(), text=True, timeout=10
        )
        if not version.startswith("postgres (PostgreSQL) 16."):
            raise SystemExit("Expected PostgreSQL 16 (ADR 0006)")
        os.environ["OMNIOCR_TEST_PG_BIN"] = str(binaries)
    if args.case and args.suite != "recovery":
        parser.error("--case requires --suite recovery")
    signal.signal(signal.SIGTERM, signal.default_int_handler)
    env = clean_env()
    base = [sys.executable, "-m", "pytest", "-q", "--tb=short"]
    if args.suite == "recovery":
        env["OMNIOCR_PG_DRILL"] = "1"
        if args.case == "failover":
            return subprocess.run(
                [*base, "-s", "tests/integration/test_failover_pg.py"], cwd=ROOT, env=env
            ).returncode
        if args.case in ("joint", "watermark", "stream"):
            return subprocess.run(
                [*base, "tests/integration/test_service_restart_pg.py", "-k", args.case],
                cwd=ROOT,
                env=env,
            ).returncode
        focus = ["-k", args.case or "not local_cpu"]
        return subprocess.run(
            [*base, "tests/integration/test_isolated_ade_pg.py", *focus], cwd=ROOT, env=env
        ).returncode
    paths = [f"tests/{args.suite}"] if args.suite else []
    with isolated_cluster() as (dsn, _):
        env["OMNIOCR_PG_DSN"] = dsn
        return subprocess.run([*base, "-m", "pg and not live", *paths], cwd=ROOT, env=env).returncode


if __name__ == "__main__":
    raise SystemExit(main())
