"""omniocr CLI: doctor, inspect, parse, doc <operation>, capabilities, serve,
dataset generate|build|validate|split, eval cer.

Exit codes: 0 ok, 2 invalid input or refused, 3 job ended failed/cancelled, 4 job not terminal,
5 not found, 6 lifecycle ledger not ready or refused. JSON goes to stdout; nothing else is printed there."""

from __future__ import annotations

import argparse
import fcntl
import ipaddress
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING, Any

from omniocr import __version__
from omniocr.config import PACKAGED_ROOT, REPO_ROOT, active_approval

if TYPE_CHECKING:
    from omniocr.app_context import AppContext
    from omniocr.domain.ids import TenantScope
    from omniocr.intake.service import SubmitResult
    from omniocr.storage.db import Database

_data_home = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share")
DEFAULT_VAR = Path(
    os.environ.get("OMNIOCR_VAR", _data_home / "omniocr" if REPO_ROOT == PACKAGED_ROOT else REPO_ROOT / "var")
)


def _print(obj: Any) -> None:
    sys.stdout.write(json.dumps(obj, ensure_ascii=False, indent=1) + "\n")


def cmd_doctor(args: argparse.Namespace) -> int:
    from omniocr.app_context import local_configuration

    checks: list[dict[str, Any]] = []

    def add(name: str, ok: bool, detail: Any, level: str = "error") -> None:
        checks.append({"check": name, "ok": ok, "level": "ok" if ok else level, "detail": detail})

    add("python", sys.version_info[:2] == (3, 12), sys.version.split()[0])
    try:
        prof, reg, providers = local_configuration(args.profile, Path(args.var))
        add("registry", True, {e.id: e.status.value for e in reg.engines})
        add("profile", True, {"name": prof.name, "scope": prof.scope.value, "engines": prof.engines})
        if "E01" in providers:
            basic = providers["E01"]
            add(
                "mineru4",
                basic.health().state.value == "ready",
                {"version": basic.version(), "weights": "verified", "backend": "ONNX CPU"},
            )
        if "E04" in providers:
            mobile = providers["E04"]
            add(
                "paddle_mobile",
                mobile.health().state.value == "ready",
                {
                    "version": mobile.version(),
                    "weights": "verified",
                    "backend": "CPU",
                },
            )
    except Exception as exc:
        add("profile", False, type(exc).__name__)
    tess = shutil.which("tesseract")
    if tess:
        ver = subprocess.run([tess, "--version"], capture_output=True, text=True, timeout=10, check=False)
        langs = subprocess.run(
            [tess, "--list-langs"], capture_output=True, text=True, timeout=10, check=False
        )
        add(
            "tesseract",
            True,
            {
                "version": (ver.stdout or ver.stderr).splitlines()[0],
                "langs": [x for x in langs.stdout.splitlines()[1:] if x],
            },
        )
    else:
        add("tesseract", False, "not installed", "warning")
    usage = shutil.disk_usage(DEFAULT_VAR if DEFAULT_VAR.exists() else REPO_ROOT)
    add("disk", usage.used / usage.total < 0.97, f"{usage.used / usage.total:.1%} used")
    for var in ("OMNIOCR_KEY_PEPPER", "OMNIOCR_STREAM_SECRET"):
        add(
            var,
            var in os.environ,
            "set" if var in os.environ else "using dev default (not for production)",
            "warning",
        )
    add(
        "deepseek_egress",
        True,
        "disabled (no approval A4)" if active_approval("A4") is None else "approval active",
    )
    failed = [c for c in checks if not c["ok"] and c["level"] == "error"]
    _print({"version": __version__, "checks": checks, "ok": not failed})
    return 1 if failed else 0


def cmd_verify_export(args: argparse.Namespace) -> int:
    import hashlib

    from omniocr.exports.service import ExportError, verify_zip

    try:
        with Path(args.file).open("rb") as archive:
            digest = hashlib.file_digest(archive, "sha256").hexdigest()
            if args.sha256 is not None and digest != args.sha256.lower():
                raise ExportError("EXPORT_DIGEST_MISMATCH", "ZIP checksum differs from the download receipt")
            archive.seek(0)
            manifest = verify_zip(archive)
    except FileNotFoundError:
        _print({"error": "FILE_NOT_FOUND"})
        return 5
    except (ExportError, OSError) as exc:
        _print({"error": getattr(exc, "code", "READ_ERROR"), "detail": str(exc)[:200]})
        return 2
    _print({"sha256": digest, "manifest": manifest})
    return 0


def cmd_ppocr_models(args: argparse.Namespace) -> int:
    from http.client import HTTPException

    from omniocr.engines.ppv5 import VERSION, MobileCPU
    from omniocr.engines.ppv5_worker import DIGESTS

    try:
        if args.fetch:
            from omniocr.engines.ppv5_setup import fetch_models

            fetch_models(args.directory)
        MobileCPU(args.directory)
    except (ValueError, OSError, HTTPException):
        _print(
            {
                "error": "PPOCR_SETUP_FAILED",
                "detail": "Check the ppocr extra, model files and disabled marker. No files overwritten.",
            }
        )
        return 2
    _print({"engine": "E10", "version": VERSION, "sha256": DIGESTS})
    return 0


def cmd_inspect(args: argparse.Namespace) -> int:
    from omniocr.intake.sandbox import SandboxError, run_worker
    from omniocr.intake.validate import MediaRejected, validate_media

    path = Path(args.file)
    try:
        if not path.is_file():
            raise FileNotFoundError()
        with path.open("rb") as source:
            media = validate_media(path.name, source.read(32))
        _print(
            {"file": path.name, "media_type": media, **run_worker(["inspect", str(path.resolve()), media])}
        )
        return 0
    except OSError:
        _print({"file": path.name, "error": "FILE_READ_ERROR"})
        return 2
    except (MediaRejected, SandboxError) as exc:
        _print({"file": path.name, "error": getattr(exc, "code", "ERROR"), "detail": str(exc)[:200]})
        return 2


class CliIdentityMissing(RuntimeError):
    pass


def _local_scope(db: Database, var: Path, *, initialize: bool = False) -> TenantScope:
    from sqlalchemy import select

    from omniocr.identity.service import AuthError, IdentityService
    from omniocr.storage.models import Tenant

    ids = IdentityService(db)
    key_file = var / "cli" / "api_key"
    key_file.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with (key_file.parent / "init.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if initialize:
            from omniocr.storage.db import migrate

            migrate(db.dsn)
        if key_file.exists():
            try:
                return ids.authenticate(key_file.read_text().strip())
            except AuthError as exc:
                raise CliIdentityMissing("stored CLI key is no longer valid") from exc
        with db.system_session() as s:
            if s.execute(select(Tenant.id).where(Tenant.name == "local-cli")).first() is not None:
                raise CliIdentityMissing(f"local-cli tenant exists but {key_file} is missing")

        installed = False

        def save_key(key: str) -> None:
            nonlocal installed
            with tempfile.NamedTemporaryFile(dir=key_file.parent, mode="w") as tmp:
                tmp.write(key)
                tmp.flush()
                os.fsync(tmp.fileno())
                os.link(tmp.name, key_file)
                installed = True

        try:
            boot = ids.bootstrap("local-cli", {"admin", "operator", "reviewer"}, save_key=save_key)
        except Exception:
            if installed:
                key_file.unlink()
            raise
        return ids.authenticate(boot.api_key)


def cmd_workspace_init(args: argparse.Namespace) -> int:
    from omniocr.storage.db import Database

    var = Path(args.var).resolve()
    if os.environ.get("OMNIOCR_DSN"):
        _print(
            {"error": "LOCAL_WORKSPACE_REQUIRED", "detail": "use a local data directory without OMNIOCR_DSN"}
        )
        return 2
    db = Database(f"sqlite:///{var / 'omniocr.db'}")
    try:
        scope = _local_scope(db, var, initialize=True)
        _print({"workspace_id": scope.workspace_id, "key_file": str(var / "cli" / "api_key")})
        return 0
    except CliIdentityMissing as exc:
        _print({"error": "CLI_IDENTITY_MISSING", "detail": str(exc)})
        return 2
    except OSError:
        _print(
            {
                "error": "WORKSPACE_IO_ERROR",
                "detail": "check access and free space in the workspace directory",
            }
        )
        return 2
    finally:
        db.dispose()


def _ready_for_operations(ctx: AppContext) -> bool:
    from omniocr.intake import lifecycle as lc

    status = lc.ledger_status(ctx.db, lc.DeletionLedger(lc.ledger_path(ctx.var_dir)))
    if status["ready"]:
        return True
    _print({"error": status["reason"]})
    ctx.db.dispose()
    return False


def cmd_parse(args: argparse.Namespace) -> int:
    from omniocr.app_context import build_context
    from omniocr.engines.ppv5 import MobileSetupError

    src = Path(args.file)
    try:
        ctx = build_context(Path(args.var), profile=args.profile, ppocr_models=args.ppocr_models)
    except MobileSetupError:
        _print(
            {
                "error": "PPOCR_SETUP_FAILED",
                "detail": "Use cpu profile, install omniocr[ppocr] and verify the local model directory.",
            }
        )
        return 2
    if not _ready_for_operations(ctx):
        return 6
    try:
        scope = _local_scope(ctx.db, ctx.var_dir)
    except CliIdentityMissing as exc:
        _print({"error": "CLI_IDENTITY_MISSING", "detail": str(exc)})
        ctx.db.dispose()
        return 2
    options: dict[str, Any] = {}
    if args.high_res_roi:
        options["high_res_roi"] = True
    if args.scan_recovery:
        options["scan_recovery"] = True
    if args.deskew:
        options["deskew"] = True
    if args.auto_orient:
        options["auto_orient"] = True
    if args.dpi is not None:
        options["dpi"] = args.dpi
    if args.languages:
        options["languages"] = args.languages
    if args.repair:
        options["repair"] = args.repair
    if args.native_text:
        options["native_text"] = args.native_text
    if args.page_language:
        pins: dict[str, str] = {}
        for spec in args.page_language:
            index, sep, lang = spec.partition("=")
            if not sep or index in pins:
                _print({"error": "INVALID_OPTIONS", "detail": "Use one INDEX=LANG per OCR page"})
                ctx.db.dispose()
                return 2
            pins[index] = lang
        options["page_languages"] = pins
    if args.auto_template:
        options["auto_template"] = True
    if args.template:
        options["schema"] = {"template": args.template}
    if args.fields:
        options["fields"] = json.loads(Path(args.fields).read_text(encoding="utf-8"))
    if args.mode:
        options["mode"] = args.mode
    if args.engine:
        options["engines"] = args.engine
    elif (
        args.ppocr_models is not None
        and not args.auto_orient
        and args.languages in (None, "auto", "chi_sim", "chi_sim+eng", "eng+chi_sim", "eng")
    ):
        # A model path is explicit opt-in. Leave non-CPU profiles, other
        # language packs and Tesseract's orientation workflow unchanged.
        options["engines"] = ["E09", "E10"]
    if args.mode:
        options["mode"] = args.mode
    elif args.engine and set(args.engine) == {"E09", "E10"}:
        options["mode"] = "audit"
    from omniocr.domain.upload_batch import slot_key, upload_batch_key
    from omniocr.intake.service import IdempotencyConflict, OptionsRejected, QuotaExceeded
    from omniocr.intake.validate import MediaRejected

    files = [src, *(Path(name) for name in args.more_files)]
    grouped = len(files) > 1 or args.batch_key is not None
    try:
        if grouped and (args.idempotency_key or args.ground_truth):
            _print(
                {"error": "INVALID_OPTIONS", "detail": "Batch mode uses --batch-key and per-file sidecars"}
            )
            return 2
        try:
            batch = upload_batch_key(len(files), args.batch_key) if grouped else None
        except ValueError as exc:
            _print({"error": "INVALID_BATCH", "detail": str(exc)})
            return 2
        entries: list[dict[str, Any]] = []
        overall = 0
        batch_id = None
        stopped = False
        for index, src in enumerate(files):
            entry: dict[str, Any] = {"index": index, "filename": src.name}
            if stopped:
                entries.append({**entry, "status": "deferred"})
                continue
            key = slot_key(batch, index) if batch else args.idempotency_key
            try:
                if not src.is_file():
                    raise FileNotFoundError()
                gt = Path(args.ground_truth) if args.ground_truth else src.with_name(src.stem + ".gt.json")
                if "FIXTURE" in ctx.profile.engines and gt.is_file():
                    import hashlib

                    with src.open("rb") as source:
                        digest = hashlib.file_digest(source, "sha256").hexdigest()
                    shutil.copyfile(gt, ctx.fixture_dir / f"{digest}.json")
                with src.open("rb") as fh:
                    res = ctx.intake.submit(scope, src.name, fh, key, options, batch_key=batch)
            except (OptionsRejected, MediaRejected, IdempotencyConflict, QuotaExceeded, OSError) as exc:
                stopped = isinstance(exc, QuotaExceeded)
                code = 2
                fallback = (
                    "QUOTA_EXCEEDED"
                    if stopped
                    else "FILE_READ_ERROR"
                    if isinstance(exc, OSError)
                    else "IDEMPOTENCY_CONFLICT"
                )
                data: dict[str, Any] = {"status": "rejected", "error": getattr(exc, "code", fallback)}
                if isinstance(exc, (OptionsRejected, MediaRejected)):
                    data["detail"] = str(exc)[:300]
            else:
                batch_id = res.batch_id
                job_args = argparse.Namespace(**vars(args))
                if args.out and batch:
                    job_args.out = str(Path(args.out) / res.job_id)
                code, data = _job_report(ctx, scope, res, job_args)
                entry["replayed"] = res.replayed
            if not grouped:
                _print(data)
                return code
            overall = max(overall, code)
            entries.append({**entry, **data})
        _print({"batch_key": batch, "batch_id": batch_id, "files": entries})
        return overall
    finally:
        ctx.db.dispose()


def _job_output(ctx: AppContext, scope: TenantScope, res: SubmitResult, args: argparse.Namespace) -> int:
    code, data = _job_report(ctx, scope, res, args)
    _print(data)
    return code


def _job_report(
    ctx: AppContext, scope: TenantScope, res: SubmitResult, args: argparse.Namespace
) -> tuple[int, dict[str, Any]]:
    from sqlalchemy import select

    from omniocr.exports.service import ExportService, render_json
    from omniocr.storage.models import Job, RevisionRow

    steps = _drive(ctx, scope, res.job_id, args.max_steps, args.timeout)
    with ctx.db.tenant_session(scope) as s:
        job = s.execute(select(Job).where(Job.id == res.job_id)).scalar_one()
        status, error, revision = job.status, job.error_code, job.result_revision
        bundle = None
        if revision:
            row = s.execute(
                select(RevisionRow).where(
                    RevisionRow.document_id == job.document_id, RevisionRow.revision == revision
                )
            ).scalar_one()
            bundle = row.ir
    out: dict[str, Any] = {
        "job_id": res.job_id,
        "document_id": res.document_id,
        "status": status,
        "error_code": error,
        "revision": revision,
        "steps": steps,
        "scope": ctx.profile.scope.value,
    }
    if bundle is not None and args.out:
        out_dir = Path(args.out)
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "result.json").write_bytes(render_json(bundle))
        exp = ExportService(ctx.db, ctx.store).create(scope, res.document_id, "zip", revision)
        with ctx.db.tenant_session(scope) as s:
            from omniocr.storage.repo import Repo

            _, data = ctx.store.read(Repo(s, scope), exp.artifact_id)
        (out_dir / "export.zip").write_bytes(data)
        out["outputs"] = [str(out_dir / "result.json"), str(out_dir / "export.zip")]
    if bundle is not None:
        out["revision_sha256"] = row.ir_sha256
        if "page_languages" in bundle:
            out["page_languages"] = bundle["page_languages"]
        if "split" in bundle:
            out["split"] = bundle["split"]
        if "template_route" in bundle:
            out["template_route"] = bundle["template_route"]
        out["fields"] = {
            f["name"]: {"raw": f["raw"], "disposition": f["disposition"]} for f in bundle["fields"]
        }
        out["review_items"] = len(bundle["verification"]["reviews"])
    return (0 if status in ("succeeded", "partial") else 3 if status in TERMINAL else 4), out


TERMINAL = {"succeeded", "partial", "failed", "cancelled"}


def _drive(ctx: Any, scope: Any, job_id: str, max_steps: int, timeout_s: float) -> int:
    """Run the worker loop until the job is terminal, the step bound is hit, or the deadline passes."""
    import time

    from sqlalchemy import select

    from omniocr.storage.models import Job

    runner = ctx.runner(owner="cli")
    deadline = time.monotonic() + timeout_s
    steps = 0
    while steps < max_steps and time.monotonic() < deadline:
        steps += runner.run_until_idle(max_steps=max_steps - steps)
        with ctx.db.tenant_session(scope) as s:
            status = s.execute(select(Job.status).where(Job.id == job_id)).scalar_one()
        if status in TERMINAL:
            break
        runner.q.watchdog()
        runner.q.sweep()
        time.sleep(0.2)
    return steps


def _is_loopback(host: str) -> bool:
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return host == "localhost"


def cmd_glm_scope(args: argparse.Namespace) -> int:
    from omniocr.engines.contract_glm import create_scope
    from omniocr.intake.sandbox import SandboxError

    try:
        grant = create_scope(
            args.out,
            args.files,
            args.port,
            args.page,
            args.minutes,
            price_bands=args.price_bands,
            date_bands=args.date_bands,
            oversize_bands=args.oversize_bands,
            dpi=args.dpi,
        )
    except (ValueError, OSError, SandboxError):
        _print(
            {
                "error": "INVALID_GLM_SCOPE",
                "detail": "Check PDFs, zero-based pages, size, duration and a new private output directory.",
            }
        )
        return 2
    whole = (
        sum(map(len, grant.whole_pages.values())) if grant.price_bands or grant.date_bands else grant.limit
    )
    _print(
        {
            "dpi": grant.dpi,
            "documents": len(grant.pages),
            "pages": grant.limit,
            "expires_unix": grant.expires,
            "whole_pages": whole,
            "regional_pages": grant.limit - whole,
        }
    )
    return 0


def _open_mac_workbench(port: int) -> None:
    """Open the bound loopback port after startup, without passing any credentials."""
    try:
        subprocess.run(
            ["/usr/bin/open", f"http://127.0.0.1:{port}/app/"],
            check=True,
            timeout=5,
            env={"PATH": "/usr/bin:/bin"},
        )
    except (OSError, subprocess.SubprocessError):
        print("请手动打开 workbench 地址。Open the printed workbench URL.", file=sys.stderr)


def cmd_serve(args: argparse.Namespace, listener: socket.socket | None = None, announced: Any = None) -> int:
    import threading

    import uvicorn

    from omniocr.api.app import create_app
    from omniocr.app_context import build_context
    from omniocr.engines.ppv5 import MobileSetupError
    from omniocr.observability.logs import configure

    if not _is_loopback(args.host) and active_approval("A5") is None:
        _print({"error": "APPROVAL_REQUIRED", "detail": "non-loopback bind requires approval A5"})
        return 2
    if args.port != 0 and active_approval("A5") is None:
        _print({"error": "APPROVAL_REQUIRED", "detail": "fixed port requires approval A5; use --port 0"})
        return 2
    if args.profile == "authorized-existing" and args.ppocr_models is not None and not args.glm_scope:
        _print({"error": "MOBILE_REQUIRES_GLM_SCOPE"})
        return 2
    if args.glm_scope and args.profile != "authorized-existing":
        _print({"error": "INVALID_GLM_PROFILE"})
        return 2
    if args.supervise and listener is None:
        from omniocr.cli.supervisor import supervise

        if args.profile == "authorized-existing" and not _is_loopback(args.host):
            _print({"error": "LOCAL_SYNTHETIC_ONLY"})
            return 2
        return supervise(args)

    from omniocr.engines.glm import GLMProvider

    mineru = None
    glm: GLMProvider | None = None
    if args.profile == "authorized-existing":
        from omniocr.engines.base import EngineError
        from omniocr.engines.local_mineru import approved_mineru
        from omniocr.engines.mineru_output import UnsafeMinerUOutput

        if not _is_loopback(args.host):
            _print({"error": "LOCAL_SYNTHETIC_ONLY"})
            return 2
        try:
            if args.glm_scope:
                from omniocr.engines.contract_glm import ContractGLM

                glm = ContractGLM(args.glm_scope)
                if not glm.active():
                    _print({"error": "GLM_SCOPE_INACTIVE"})
                    return 2
            elif os.getenv("OMNIOCR_GLM_PORT"):
                from omniocr.engines.paired_local import approved_pair

                mineru, glm = approved_pair()
            else:
                mineru = approved_mineru()
        except UnsafeMinerUOutput:
            _print(
                {
                    "error": "MINERU_OUTPUT_OWNERSHIP_UNVERIFIED",
                    "detail": "Verify MinerU writer UID or use CPU or standalone GLM.",
                }
            )
            return 2
        except (EngineError, OSError, ValueError):
            _print(
                {
                    "error": "APPROVAL_REQUIRED",
                    "detail": "Active server scope with pinned local OCR contracts required",
                }
            )
            return 2
    configure()
    if args.pg_app_role and not os.getenv("OMNIOCR_DSN", "").startswith("postgresql"):
        _print({"error": "POSTGRES_DSN_REQUIRED"})
        return 2
    try:
        ctx = build_context(
            Path(args.var),
            profile=args.profile,
            mineru=mineru,
            glm=glm,
            ppocr_models=args.ppocr_models,
            app_role=args.pg_app_role,
        )
    except MobileSetupError:
        _print(
            {
                "error": "PPOCR_SETUP_FAILED",
                "detail": "Check ppocr models and runtime. Use cpu or authorized-existing with --glm-scope.",
            }
        )
        return 2
    if args.pg_app_role:
        from sqlalchemy import text
        from sqlalchemy.exc import SQLAlchemyError

        try:
            with ctx.db.system_session() as session:
                session.execute(text("SET LOCAL ROLE omniocr_app"))
                restricted = session.scalar(
                    text(
                        "SELECT NOT rolsuper AND NOT rolbypassrls "
                        "AND has_table_privilege(current_user, 'work_items', 'UPDATE') "
                        "FROM pg_roles WHERE rolname = current_user"
                    )
                )
        except SQLAlchemyError:
            if listener is not None:
                raise
            restricted = False
        if not restricted:
            ctx.db.dispose()
            _print({"error": "POSTGRES_APP_ROLE_UNAVAILABLE"})
            return 2
    with listener or socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        if listener is None:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind((args.host, args.port))
        port = sock.getsockname()[1]
        draining = threading.Event()

        class WorkbenchServer(uvicorn.Server):
            async def startup(self, sockets: list[socket.socket] | None = None) -> None:
                await super().startup(sockets)
                if (
                    self.started
                    and getattr(args, "open_browser", False)
                    and sys.platform == "darwin"
                    and args.host == "127.0.0.1"
                ):
                    import asyncio

                    await asyncio.to_thread(_open_mac_workbench, port)

            async def shutdown(self, sockets: list[socket.socket] | None = None) -> None:
                draining.set()
                await super().shutdown(sockets=sockets)

        config = uvicorn.Config(
            create_app(ctx, start_workers=True, draining=draining), log_level="warning", access_log=False
        )
        if announced is None or not announced.value:
            _print(
                {
                    "listening": f"http://{args.host}:{port}",
                    "workbench": f"http://{args.host}:{port}/app/",
                    "profile": ctx.profile.name,
                }
            )
            sys.stdout.flush()
            if announced is not None:
                announced.value = 1
        WorkbenchServer(config).run(sockets=[sock])
    return 0


def cmd_dataset(args: argparse.Namespace) -> int:
    from omniocr.data_factory.synth import write_dataset

    manifest = write_dataset(Path(args.out), profile=args.profile, count=args.count, seed=args.seed)
    _print({"out": args.out, "entries": len(manifest["entries"]), "generator": manifest["generator"]})
    return 0


def cmd_dataset_build(args: argparse.Namespace) -> int:
    from omniocr.data_factory.dataset import DatasetError, build, validate

    try:
        res = build(Path(args.root), args.name, args.version, profile=args.profile, seed=args.seed)
    except DatasetError as exc:
        _print({"error": exc.code, "detail": exc.detail})
        return 2
    report = validate(res.path)
    _print({"path": str(res.path), "counts": res.header["counts"], "valid": report["valid"]})
    return 0 if report["valid"] else 2


def cmd_dataset_hard_pool(args: argparse.Namespace) -> int:
    from omniocr.data_factory import hard_pool
    from omniocr.data_factory.dataset import DatasetError

    try:
        feed = json.loads(Path(args.corrections).read_text(encoding="utf-8"))
        rows = feed["corrections"] if isinstance(feed, dict) else feed
        pool = hard_pool.plan(rows, [Path(f) for f in args.frozen], args.target)
        out = hard_pool.write(Path(args.root), args.name, args.version, pool)
    except DatasetError as exc:
        _print({"error": exc.code, "detail": exc.detail})
        return 2
    except (OSError, ValueError, KeyError, TypeError) as exc:
        _print({"error": "INVALID_INPUT", "detail": type(exc).__name__})
        return 2
    codes: dict[str, int] = {}
    for x in pool["refused"]:
        codes[x["code"]] = codes.get(x["code"], 0) + 1
    _print({"path": str(out), "target": args.target, "accepted": len(pool["accepted"]), "refused": codes})
    return 0


def cmd_dataset_validate(args: argparse.Namespace) -> int:
    from omniocr.data_factory.dataset import validate

    report = validate(Path(args.path))
    _print(report)
    return 0 if report["valid"] else 2


def cmd_dataset_split(args: argparse.Namespace) -> int:
    from omniocr.data_factory.dataset import load, summarize

    try:
        header, samples = load(Path(args.path))
    except (OSError, ValueError, TypeError) as exc:
        _print({"error": "INVALID_DATASET", "detail": type(exc).__name__})
        return 2
    groups: dict[str, list[str]] = {}
    for smp in samples:
        groups.setdefault(smp.split, []).append(smp.source_group)
    _print(
        {
            "dataset": f"{header['name']}@{header['version']}",
            "ratios": header["split_ratios"],
            "splits": summarize(samples)["splits"],
            "source_groups": {k: len(set(v)) for k, v in sorted(groups.items())},
        }
    )
    return 0


def cmd_eval_cer(args: argparse.Namespace) -> int:
    from omniocr.evaluation.cer import CerReport

    try:
        result = json.loads(Path(args.result).read_text(encoding="utf-8"))
        gt = json.loads(Path(args.gt).read_text(encoding="utf-8"))
        pages = {p["page_index"]: p for p in result["document"]["pages"]}
        gt_pages = list(gt["pages"])
    except (OSError, ValueError, KeyError, TypeError) as exc:
        _print({"error": "INVALID_EVAL_INPUT", "detail": f"{type(exc).__name__}: {exc}"[:300]})
        return 2
    report = CerReport()
    for gp in gt_pages:
        ref = "\n".join(line["text"] for line in gp["lines"])
        page = pages.get(gp["page_index"])
        hyp = "\n".join(a["text"] for a in page["atoms"] if a["kind"] == "line") if page else ""
        report.add(f"page-{gp['page_index']}", ref, hyp)
    _print(report.to_json())
    return 0


def _ops_ctx(args: argparse.Namespace) -> tuple[Any, Any, Any] | None:
    from omniocr.app_context import build_context
    from omniocr.operations.service import OperationsService

    ctx = build_context(Path(args.var), profile=args.profile)
    if not _ready_for_operations(ctx):
        return None
    try:
        scope = _local_scope(ctx.db, ctx.var_dir)
    except CliIdentityMissing as exc:
        _print({"error": "CLI_IDENTITY_MISSING", "detail": str(exc)})
        ctx.db.dispose()
        return None
    return ctx, scope, OperationsService(ctx)


def _read_json(path: str | None) -> Any:
    return None if path is None else json.loads(Path(path).read_text(encoding="utf-8"))


def cmd_doc(args: argparse.Namespace) -> int:
    """Operations on an already parsed document, via the same service the HTTP API uses."""
    from omniocr.exports.service import ExportError, ExportService
    from omniocr.identity.service import AuthError
    from omniocr.operations.service import OpError
    from omniocr.storage.repo import Repo

    opened = _ops_ctx(args)
    if opened is None:
        return 2
    ctx, scope, ops = opened
    d, rev, op = args.document_id, args.revision, args.doc_cmd
    try:
        if op == "inspect":
            out = ops.inspect(scope, d, rev)
        elif op == "verify":
            out = ops.verify(scope, d, rev, args.field or None)
        elif op == "extract":
            spec = {"template": args.template} if args.template else {"inline": _read_json(args.schema)}
            out = ops.extract(scope, d, rev, spec)
        elif op == "split":
            from omniocr.intake.service import IdempotencyConflict, QuotaExceeded
            from omniocr.operations.splits import SplitRequest

            try:
                request = SplitRequest.model_validate(_read_json(args.plan))
                if rev is not None and rev != request.revision:
                    raise ValueError("revision mismatch")
            except ValueError:
                _print({"error": "INVALID_SPLIT", "detail": "check revision, digest and ordered page ranges"})
                return 2
            try:
                res = ctx.intake.reprocess(scope, d, args.idempotency_key, split=request)
            except IdempotencyConflict as exc:
                _print({"error": "STALE_SPLIT" if str(exc) == "STALE_SPLIT" else "IDEMPOTENCY_CONFLICT"})
                return 2
            except QuotaExceeded:
                _print({"error": "QUOTA_EXCEEDED"})
                return 2
            return _job_output(ctx, scope, res, args)
        elif op == "classify":
            out = ops.classify(scope, d, rev, args.template or None)
        elif op == "graph":
            out = ops.graph_view(scope, d, rev, args.view)
        elif op == "evaluate":
            out = ops.evaluate(scope, d, rev, _read_json(args.truth))
        elif op == "compare":
            out = ops.compare(scope, d, args.base, args.other)
        else:
            row = ExportService(ctx.db, ctx.store).create(scope, d, args.format, rev)
            with ctx.db.tenant_session(scope) as s:
                _, data = ctx.store.read(Repo(s, scope), row.artifact_id)
            Path(args.out).write_bytes(data)
            out = {"export_id": row.id, "format": row.format, "revision": row.revision, "out": args.out}
            if "text_layer" in row.manifest:
                out["text_layer"] = row.manifest["text_layer"]
                out["warnings"] = row.manifest.get("warnings", [])
    except OpError as exc:
        _print({"error": exc.code, "detail": exc.detail})
        return 5 if exc.status == 404 else 2
    except LookupError:
        _print({"error": "NOT_FOUND", "detail": "document"})
        return 5
    except (ExportError, AuthError, ValueError, OSError) as exc:
        _print({"error": getattr(exc, "code", type(exc).__name__), "detail": str(exc)[:200]})
        return 2
    finally:
        ctx.db.dispose()
    _print(out)
    return 0


def cmd_capabilities(args: argparse.Namespace) -> int:
    opened = _ops_ctx(args)
    if opened is None:
        return 2
    ctx, scope, ops = opened
    try:
        _print(ops.capabilities(scope))
    finally:
        ctx.db.dispose()
    return 0


def cmd_replay(args: argparse.Namespace) -> int:
    """Compare a local job with a replay using recorded OCR responses."""
    from omniocr.identity.service import AuthError
    from omniocr.observability.replay import deterministic_replay
    from omniocr.storage.artifacts import ArtifactIntegrityError

    opened = _ops_ctx(args)
    if opened is None:
        return 2
    ctx, scope, _ = opened
    try:
        with tempfile.TemporaryDirectory(prefix="omniocr-replay-") as temp:
            result = deterministic_replay(ctx, scope, args.job_id, Path(temp))
        _print(result.to_json())
        return 0 if result.equal else 3
    except (FileNotFoundError, LookupError):
        _print({"error": "REPLAY_SOURCE_UNAVAILABLE"})
        return 5
    except (AuthError, ValueError, ArtifactIntegrityError) as exc:
        reason = str(exc)
        known = {"RESULT_NOT_READY", "REPLAY_PROFILE_MISMATCH", "EXTRACTION_REPLAY_UNAVAILABLE"}
        _print({"error": reason if reason in known else "REPLAY_REFUSED"})
        return 2
    finally:
        ctx.db.dispose()


def cmd_snapshot(args: argparse.Namespace) -> int:
    """Offline operations must not bootstrap an empty workspace or migrate the input."""
    import sqlite3
    import time

    from sqlalchemy.exc import SQLAlchemyError

    from omniocr.intake.lifecycle import LifecycleError
    from omniocr.storage import snapshot

    started = time.monotonic()
    try:
        if args.lifecycle_cmd == "backup":
            report = snapshot.backup(args.var, args.out)
        elif args.lifecycle_cmd == "verify-backup":
            report = snapshot.verify_backup(args.snapshot, args.sha256)
        else:
            report = snapshot.restore(args.snapshot, args.var, args.sha256, args.ledger)
    except LifecycleError as exc:
        _print({"error": exc.code})
        return 6
    except (OSError, sqlite3.Error, SQLAlchemyError, ValueError, KeyError, TypeError):
        _print({"error": "SNAPSHOT_IO_ERROR"})
        return 6
    _print({**report, "duration_ms": round((time.monotonic() - started) * 1000)})
    return 0


def cmd_lifecycle(args: argparse.Namespace) -> int:
    """Operator maintenance (FR-22.4): ledger status, purge of tombstoned documents, ledger replay."""
    from datetime import timedelta

    from omniocr.app_context import build_context
    from omniocr.intake import lifecycle as lc

    ctx = build_context(Path(args.var), profile=args.profile)
    ledger = lc.DeletionLedger(lc.ledger_path(ctx.var_dir))
    try:
        if args.lifecycle_cmd == "status":
            st = lc.ledger_status(ctx.db, ledger)
            _print(st)
            return 0 if st["ready"] else 6
        if args.lifecycle_cmd == "apply-ledger":
            _print(lc.apply_ledger(ctx.db, ctx.store, ledger))
            return 0
        done = lc.purge_due(ctx.db, ctx.store, ledger, grace=timedelta(days=args.grace_days))
        _print(
            {
                "outcomes": {
                    o: sum(1 for r in done if r.outcome == o) for o in sorted({r.outcome for r in done})
                }
            }
        )
        return 0
    except lc.LifecycleError as exc:
        _print({"error": exc.code, "detail": exc.detail})
        return 6
    finally:
        ctx.db.dispose()


def cmd_retrieve(args: argparse.Namespace) -> int:
    from omniocr.exports.retrieval import retrieve

    try:
        result = retrieve([Path(p) for p in args.files], args.query, args.limit, args.review_only)
    except (OSError, ValueError):
        _print({"error": "INVALID_RETRIEVAL_INPUT"})
        return 2
    _print(result)
    return 0


def cmd_models(args: argparse.Namespace) -> int:
    import tempfile

    from omniocr.engines.custom import LocalChatOCR, ModelFile, read_models

    workspace = Path(args.var)
    path = workspace / "ocr-models.json"
    if os.environ.get("OMNIOCR_CUSTOM_ENGINES"):
        _print({"error": "OMNIOCR_CUSTOM_ENGINES overrides workspace. Unset it before using models."})
        return 2
    try:
        if path.is_symlink() or not workspace.is_dir():
            raise ValueError
        rows = read_models(path, include_disabled=True) if path.exists() else []
        merged = {m.alias: m for m in rows}
        if args.action == "import" and args.value:
            incoming = read_models(Path(args.value), include_disabled=True)
            if not incoming:
                raise ValueError
            for model in incoming:
                if model.alias in merged and merged[model.alias] != model and not args.replace:
                    _print(
                        {
                            "error": "ALIAS_EXISTS",
                            "alias": model.alias,
                            "hint": "Choose another alias or pass --replace.",
                        }
                    )
                    return 2
                merged[model.alias] = model
        elif args.action in ("enable", "disable") and args.value in merged:
            merged[args.value] = merged[args.value].model_copy(update={"enabled": args.action == "enable"})
        elif args.action != "list" or args.value:
            raise ValueError
        if args.action != "list":
            payload = ModelFile(models=list(merged.values())).model_dump_json(indent=2).encode()
            if len(payload) > 65536:
                raise ValueError
            with tempfile.NamedTemporaryFile(dir=workspace, delete=False) as f:
                temp = Path(f.name)
                f.write(payload)
            try:
                temp.replace(path)
            finally:
                temp.unlink(missing_ok=True)
        _print(
            {
                "restart_required": args.action != "list",
                "models": [
                    {
                        "alias": m.alias,
                        "id": m.engine_id,
                        "name": m.name,
                        "enabled": m.enabled,
                        "state": LocalChatOCR(m).health().state.value if m.enabled else "disabled",
                    }
                    for m in merged.values()
                ],
            }
        )
        return 0
    except (OSError, ValueError):
        _print(
            {
                "error": "INVALID_MODEL_CONFIG",
                "hint": "Check workspace, file, unique aliases and service ports.",
            }
        )
        return 2


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="omniocr", description="OmniOCR-Hub (offline preview)")
    p.add_argument("--version", action="version", version=__version__)
    sub = p.add_subparsers(dest="cmd", required=True)

    d = sub.add_parser("doctor")
    d.add_argument("--profile", default="cpu")
    d.add_argument("--var", default=str(DEFAULT_VAR))
    d.set_defaults(fn=cmd_doctor)
    models = sub.add_parser("models", help="Manage local OCR registrations in a CPU workspace")
    models.add_argument("action", choices=["import", "list", "disable", "enable"])
    models.add_argument("value", nargs="?", help="model JSON file for import, or alias to enable or disable")
    models.add_argument("--var", default=str(DEFAULT_VAR))
    models.add_argument(
        "--replace", action="store_true", help="replace existing aliases in the imported file"
    )
    models.set_defaults(fn=cmd_models)

    verify = sub.add_parser(
        "verify-export", help="verify a local export ZIP against its manifest and optional receipt"
    )
    verify.add_argument("file")
    verify.add_argument("--sha256", help="expected ZIP SHA-256 from the workbench or export API")
    verify.set_defaults(fn=cmd_verify_export)

    search = sub.add_parser("retrieve", help="query local strict JSONL exports with citations")
    search.add_argument("files", nargs="+")
    search.add_argument("--query", required=True)
    search.add_argument("--limit", type=int, default=5)
    search.add_argument("--review-only", action="store_true", help="only unresolved chunks for diagnostics")
    search.set_defaults(fn=cmd_retrieve)

    i = sub.add_parser("inspect")
    i.add_argument("file")
    i.set_defaults(fn=cmd_inspect)

    models = sub.add_parser("ppocr-models", help="Check the optional PP-OCRv5 Mobile CPU runtime and files")
    models.add_argument("directory", type=Path)
    models.add_argument(
        "--fetch", action="store_true", help="Download missing public ONNX files from ModelScope"
    )
    models.set_defaults(fn=cmd_ppocr_models)

    pa = sub.add_parser("parse")
    pa.add_argument("file")
    pa.add_argument(
        "more_files", nargs="*", metavar="FILE", help="Additional inputs, up to 20 files in total"
    )
    pa.add_argument("--batch-key", help="Resume a batch using the same input order and options")
    pa.add_argument("--profile", default="cpu", choices=["mock", "cpu"])
    pa.add_argument(
        "--ppocr-models",
        type=Path,
        help="Use local per-page routing with a pinned PP-OCRv5 Mobile directory (CPU). Pin with --engine.",
    )
    pa.add_argument("--engine", action="append")
    pa.add_argument(
        "--high-res-roi", action="store_true", help="Use 200 DPI PDFs with 400 DPI region rereads"
    )
    pa.add_argument("--mode", choices=("fast", "balanced", "accurate", "audit", "compare"))
    pa.add_argument(
        "--auto-orient", action="store_true", help="Detect quarter turns from numeric rows (CPU E09)"
    )
    pa.add_argument(
        "--scan-recovery",
        action="store_true",
        help="Experimental CPU motion and red stamp recovery, includes deskew",
    )
    pa.add_argument("--deskew", action="store_true", help="Correct small skew on scans before CPU OCR")
    pa.add_argument("--dpi", help="PDF render DPI, 72–400 or auto (per-template CPU recommendation)")
    pa.add_argument(
        "--languages", help="OCR language packs, e.g. auto (engine/template recommendation), chi_sim or eng"
    )
    pa.add_argument(
        "--repair",
        choices=["auto", "off"],
        help="Use bounded automatic rereads or send unresolved regions directly to review",
    )
    pa.add_argument(
        "--native-text",
        choices=["auto", "verify", "off"],
        help="Use trusted PDF text, cross-check with OCR, or use OCR only",
    )
    pa.add_argument(
        "--page-language",
        metavar="INDEX=LANG",
        action="append",
        help="Force CPU OCR on a zero-based page with eng, chi_sim or chi_sim+eng. Repeat for other pages.",
    )
    schema = pa.add_mutually_exclusive_group()
    schema.add_argument("--fields")
    schema.add_argument(
        "--auto-template",
        action="store_true",
        help="Select a built-in template from page evidence or return partial",
    )
    schema.add_argument(
        "--template", help="built-in extraction template, e.g. purchase_contract or vat_invoice"
    )
    pa.add_argument("--ground-truth")
    pa.add_argument("--out")
    pa.add_argument("--var", default=str(DEFAULT_VAR))
    pa.add_argument("--idempotency-key")
    pa.add_argument("--max-steps", type=int, default=200)
    pa.add_argument("--timeout", type=float, default=300.0)
    pa.set_defaults(fn=cmd_parse)

    workspace = sub.add_parser("workspace", help="manage the local workspace")
    init = workspace.add_subparsers(dest="operation", required=True).add_parser("init")
    init.add_argument("--var", default=str(DEFAULT_VAR))
    init.set_defaults(fn=cmd_workspace_init)

    g = sub.add_parser("glm-scope", help="Pin local PDF pages for an operator-approved GLM comparison")
    g.add_argument("files", nargs="+", type=Path)
    g.add_argument("--out", required=True, type=Path)
    g.add_argument("--port", required=True, type=int)
    g.add_argument(
        "--page",
        action="append",
        type=int,
        default=[],
        help="Zero-based page to include, repeatable. Defaults to all pages.",
    )
    g.add_argument("--dpi", type=int, choices=(200, 250, 300), default=200)
    g.add_argument("--minutes", type=int, default=30)
    g.add_argument(
        "--price-bands",
        action="store_true",
        help="Only read a bounded contract price region instead of a whole page",
    )
    g.add_argument(
        "--date-bands",
        action="store_true",
        help="Read signing dates. With --price-bands, prices take precedence on the same page.",
    )
    g.add_argument(
        "--oversize-bands",
        action="store_true",
        help="Check full pages up to 4 MiB and only price or date regions on larger renders.",
    )
    g.set_defaults(fn=cmd_glm_scope)

    s = sub.add_parser("serve")
    s.add_argument(
        "--supervise",
        action="store_true",
        help="Keep the listener and restart the service after a crash (up to five restarts).",
    )
    s.add_argument(
        "--ppocr-models",
        type=Path,
        help="Enable the PP-OCRv5 Mobile CPU reader and local routing in the workbench.",
    )
    if sys.platform == "darwin":
        s.add_argument("--open-browser", action="store_true", help="open the loopback workbench on macOS")
    s.add_argument("--glm-scope", type=Path, help="Private directory created by glm-scope")
    s.add_argument(
        "--pg-app-role",
        choices=["omniocr_app"],
        help="Use the restricted role for PostgreSQL tenant transactions",
    )
    s.add_argument("--host", default="127.0.0.1")
    s.add_argument("--port", type=int, default=0)
    s.add_argument("--profile", default="cpu", choices=["mock", "cpu", "authorized-existing"])
    s.add_argument("--var", default=str(DEFAULT_VAR))
    s.set_defaults(fn=cmd_serve)

    cap = sub.add_parser("capabilities")
    cap.add_argument("--profile", default="cpu", choices=["mock", "cpu"])
    cap.add_argument("--var", default=str(DEFAULT_VAR))
    cap.set_defaults(fn=cmd_capabilities)

    doc = sub.add_parser("doc", help="operations on a parsed document (same service as the HTTP API)")
    docsub = doc.add_subparsers(dest="doc_cmd", required=True)

    def doc_cmd(name: str) -> argparse.ArgumentParser:
        sp = docsub.add_parser(name)
        sp.add_argument("document_id")
        sp.add_argument("--revision", type=int)
        sp.add_argument("--profile", default="cpu", choices=["mock", "cpu"])
        sp.add_argument("--var", default=str(DEFAULT_VAR))
        sp.set_defaults(fn=cmd_doc)
        return sp

    doc_cmd("inspect")
    doc_cmd("verify").add_argument("--field", action="append")
    ex = doc_cmd("extract")
    exg = ex.add_mutually_exclusive_group(required=True)
    exg.add_argument("--template")
    exg.add_argument("--schema", help="path to an inline schema JSON document")
    split = doc_cmd("split")
    split.add_argument("--plan", required=True, help="JSON containing revision, revision_sha256 and ranges")
    split.add_argument("--idempotency-key", required=True)
    split.add_argument("--max-steps", type=int, default=200)
    split.add_argument("--timeout", type=float, default=300.0)
    split.add_argument("--out", help="write the new revision and export.zip")
    doc_cmd("classify").add_argument("--template", action="append")
    doc_cmd("graph").add_argument("--view", default="logical", choices=["physical", "logical"])
    doc_cmd("evaluate").add_argument("--truth", help="JSON object {field: expected value or null}")
    cmp_ = doc_cmd("compare")
    cmp_.add_argument("--base", type=int, required=True)
    cmp_.add_argument("--other", type=int, required=True)
    exp = doc_cmd("export")
    exp.add_argument(
        "--format",
        required=True,
        choices=[
            "json",
            "markdown",
            "evidence",
            "csv",
            "zip",
            "txt",
            "html",
            "xlsx",
            "jsonl",
            "searchable_pdf",
        ],
    )
    exp.add_argument("--out", required=True)

    replay = sub.add_parser("replay", help="compare a local job using its recorded OCR responses")
    replay.add_argument("job_id")
    replay.add_argument("--profile", default="cpu", choices=["mock", "cpu"])
    replay.add_argument("--var", default=str(DEFAULT_VAR))
    replay.set_defaults(fn=cmd_replay)

    life = sub.add_parser("lifecycle", help="deletion ledger status, purge and post-restore replay")
    lsub = life.add_subparsers(dest="lifecycle_cmd", required=True)
    for name, help_text in (
        ("backup", "copy drained SQLite workspace to a new private directory"),
        ("verify-backup", "verify manifest, SQLite database and referenced blobs"),
        ("restore", "restore SQLite into a new directory with the latest external ledger"),
    ):
        snap = lsub.add_parser(name, help=help_text)
        if name == "backup":
            snap.add_argument("--out", type=Path, required=True)
        else:
            snap.add_argument("--snapshot", type=Path, required=True)
            snap.add_argument("--sha256", required=True, help="independently retained manifest digest")
        if name != "verify-backup":
            snap.add_argument("--var", type=Path, required=True)
        if name == "restore":
            snap.add_argument("--ledger", type=Path, required=True)
        snap.set_defaults(fn=cmd_snapshot)
    for name in ("status", "purge", "apply-ledger"):
        lp = lsub.add_parser(name)
        lp.add_argument("--profile", default="cpu", choices=["mock", "cpu"])
        lp.add_argument("--var", default=str(DEFAULT_VAR))
        if name == "purge":
            lp.add_argument("--grace-days", type=float, default=7.0)
        lp.set_defaults(fn=cmd_lifecycle)

    ds = sub.add_parser("dataset")
    dsub = ds.add_subparsers(dest="dataset_cmd", required=True)
    g = dsub.add_parser("generate")
    g.add_argument("--profile", default="smoke")
    g.add_argument("--out", required=True)
    g.add_argument("--count", type=int, default=5)
    g.add_argument("--seed", type=int, default=1000)
    g.set_defaults(fn=cmd_dataset)
    b = dsub.add_parser("build", help="write a new frozen, versioned dataset (refuses existing versions)")
    b.add_argument("--root", required=True)
    b.add_argument("--name", required=True)
    b.add_argument("--version", required=True)
    b.add_argument("--profile", default="smoke", choices=["smoke", "pilot", "scan_quality", "augment12"])
    b.add_argument("--seed", type=int, default=42)
    b.set_defaults(fn=cmd_dataset_build)
    hp = dsub.add_parser(
        "hard-pool",
        help="route reviewed corrections to next dev or a new holdout; frozen test/calibration refused",
    )
    hp.add_argument("--corrections", required=True, help="JSON from GET /api/v1/review-corrections")
    hp.add_argument("--frozen", action="append", default=[], help="frozen dataset version dir (repeatable)")
    hp.add_argument("--target", required=True, choices=["dev_next", "holdout_new"])
    hp.add_argument("--root", required=True)
    hp.add_argument("--name", required=True)
    hp.add_argument("--version", required=True)
    hp.set_defaults(fn=cmd_dataset_hard_pool)
    v = dsub.add_parser("validate")
    v.add_argument("path")
    v.set_defaults(fn=cmd_dataset_validate)
    sp_ = dsub.add_parser("split")
    sp_.add_argument("path")
    sp_.set_defaults(fn=cmd_dataset_split)

    ev = sub.add_parser("eval")
    esub = ev.add_subparsers(dest="eval_cmd", required=True)
    c = esub.add_parser("cer")
    c.add_argument("--result", required=True)
    c.add_argument("--gt", required=True)
    c.set_defaults(fn=cmd_eval_cer)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return int(args.fn(args))


if __name__ == "__main__":
    sys.exit(main())
