from __future__ import annotations

import json

import pytest

from omniocr.cli.main import main

pytestmark = pytest.mark.integration


def _run(capsys, argv: list[str]) -> tuple[int, dict]:
    code = main(argv)
    return code, json.loads(capsys.readouterr().out)


def test_dataset_parse_and_cer_mock(tmp_path, capsys) -> None:
    code, out = _run(
        capsys, ["dataset", "generate", "--out", str(tmp_path / "ds"), "--count", "1", "--seed", "5"]
    )
    assert code == 0 and out["entries"] == 1
    fields = tmp_path / "f.json"
    fields.write_text(
        json.dumps(
            [{"name": "contract_no", "aliases": ["合同编号"], "type": "identifier", "critical": True}]
        ),
        encoding="utf-8",
    )
    pdf = tmp_path / "ds" / "smoke-5.pdf"
    code, out = _run(
        capsys,
        [
            "parse",
            str(pdf),
            "--profile",
            "mock",
            "--var",
            str(tmp_path / "var"),
            "--out",
            str(tmp_path / "out"),
            "--fields",
            str(fields),
        ],
    )
    assert code == 0 and out["status"] == "succeeded" and out["scope"] == "mock"
    assert out["fields"]["contract_no"]["disposition"] == "needs_review"
    code, cer = _run(
        capsys,
        [
            "eval",
            "cer",
            "--result",
            str(tmp_path / "out" / "result.json"),
            "--gt",
            str(tmp_path / "ds" / "smoke-5.gt.json"),
        ],
    )
    assert code == 0 and cer["micro_cer"] == 0.0 and cer["sample_count"] == 1


def test_parse_rejects_bad_options(tmp_path, capsys) -> None:
    _run(capsys, ["dataset", "generate", "--out", str(tmp_path / "ds"), "--count", "1", "--seed", "6"])
    fields = tmp_path / "f.json"
    fields.write_text(json.dumps([{"name": "x", "aliases": ["y"], "type": "money"}]), encoding="utf-8")
    code, out = _run(
        capsys,
        [
            "parse",
            str(tmp_path / "ds" / "smoke-6.pdf"),
            "--profile",
            "mock",
            "--var",
            str(tmp_path / "var"),
            "--fields",
            str(fields),
        ],
    )
    assert code == 2 and out["error"] == "INVALID_OPTIONS"


@pytest.mark.parametrize("argv", [["--host", "0.0.0.0"], ["--port", "8000"]])
def test_serve_requires_approval_for_exposure(tmp_path, capsys, argv) -> None:
    code, out = _run(capsys, ["serve", "--var", str(tmp_path / "var"), *argv])
    assert code == 2 and out["error"] == "APPROVAL_REQUIRED"


def test_inspect_classifies_corrupt(tmp_path, capsys) -> None:
    from omniocr.data_factory.synth import corrupt_pdf

    bad = tmp_path / "bad.pdf"
    bad.write_bytes(corrupt_pdf(1))
    code, out = _run(capsys, ["inspect", str(bad)])
    assert code == 2 and out["error"] == "PDF_CORRUPT"


def test_doctor_reports_without_secrets(capsys, monkeypatch) -> None:
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-should-never-appear")
    code, out = _run(capsys, ["doctor", "--profile", "mock"])
    assert out["ok"] is (code == 0)
    assert "sk-should-never-appear" not in json.dumps(out)


def test_missing_cli_key_does_not_silently_create_a_new_tenant(tmp_path, capsys) -> None:
    _run(capsys, ["dataset", "generate", "--out", str(tmp_path / "ds"), "--count", "1", "--seed", "8"])
    pdf = str(tmp_path / "ds" / "smoke-8.pdf")
    var = str(tmp_path / "var")
    assert _run(capsys, ["parse", pdf, "--profile", "mock", "--var", var])[0] == 0
    (tmp_path / "var" / "cli" / "api_key").unlink()
    code, out = _run(capsys, ["parse", pdf, "--profile", "mock", "--var", var])
    assert code == 2 and out["error"] == "CLI_IDENTITY_MISSING"


def test_eval_cer_rejects_bad_inputs_cleanly(tmp_path, capsys) -> None:
    from omniocr.cli.main import main

    gt = tmp_path / "gt.json"
    gt.write_text('{"pages": []}', encoding="utf-8")
    bad = tmp_path / "bad.json"
    bad.write_text('{"document": 1}', encoding="utf-8")
    for result in (tmp_path, tmp_path / "missing.json", bad):
        assert main(["eval", "cer", "--result", str(result), "--gt", str(gt)]) == 2
        assert "INVALID_EVAL_INPUT" in capsys.readouterr().out


def test_doc_operations_parity(tmp_path, capsys) -> None:
    code, _ = _run(
        capsys, ["dataset", "generate", "--out", str(tmp_path / "ds"), "--count", "1", "--seed", "9"]
    )
    assert code == 0
    var = str(tmp_path / "var")
    code, out = _run(
        capsys, ["parse", str(tmp_path / "ds" / "smoke-9.pdf"), "--profile", "mock", "--var", var]
    )
    assert code == 0, out
    d = out["document_id"]
    base = ["--profile", "mock", "--var", var]
    code, ins = _run(capsys, ["doc", "inspect", d, *base])
    assert code == 0 and ins["revisions"][0]["revision"] == 1
    code, ex = _run(capsys, ["doc", "extract", d, "--template", "purchase_contract", *base])
    assert code == 0 and ex["persisted"] is False and ex["fields"]
    code, cl = _run(capsys, ["doc", "classify", d, *base])
    assert code == 0 and cl["ranges"]
    code, ev = _run(capsys, ["doc", "evaluate", d, *base])
    assert code == 0 and ev["accuracy"] is None and ev["accuracy_reason"] == "NO_GROUND_TRUTH"
    out_file = tmp_path / "x.xlsx"
    code, exp = _run(capsys, ["doc", "export", d, "--format", "xlsx", "--out", str(out_file), *base])
    assert code == 0 and out_file.read_bytes()[:2] == b"PK" and exp["revision"] == 1
    code, err = _run(capsys, ["doc", "inspect", "doc_missing", *base])
    assert code == 5 and err["error"] == "NOT_FOUND"
    code, err = _run(capsys, ["doc", "extract", d, "--template", "nope", *base])
    assert code == 2 and err["error"] == "UNKNOWN_TEMPLATE"
    code, caps = _run(capsys, ["capabilities", *base])
    assert code == 0 and any(o["op"] == "extract" and o["allowed"] for o in caps["operations"])


def test_lifecycle_commands(tmp_path, capsys) -> None:
    var = str(tmp_path / "var")
    code, st = _run(capsys, ["lifecycle", "status", "--profile", "mock", "--var", var])
    assert code == 0 and st["ready"] and st["ledger_seq"] == 0
    code, out = _run(capsys, ["lifecycle", "purge", "--profile", "mock", "--var", var, "--grace-days", "0"])
    assert code == 0 and out["outcomes"] == {}
    (tmp_path / "var" / "ledger").mkdir()
    (tmp_path / "var" / "ledger" / "deletions.jsonl").write_text('{"seq": 1}\n')
    code, st = _run(capsys, ["lifecycle", "status", "--profile", "mock", "--var", var])
    assert code == 6 and st["reason"] == "LEDGER_TAMPERED"
    code, err = _run(capsys, ["lifecycle", "apply-ledger", "--profile", "mock", "--var", var])
    assert code == 6 and err["error"] == "LEDGER_TAMPERED"


def test_workspace_init_provisions_reusable_private_login_before_first_job(
    tmp_path, capsys, monkeypatch
) -> None:
    from pathlib import Path

    from fastapi.testclient import TestClient

    from omniocr.api.app import create_app
    from omniocr.app_context import build_context

    monkeypatch.delenv("OMNIOCR_DSN", raising=False)
    args = ["workspace", "init", "--var", str(tmp_path / "workspace")]
    code, first = _run(capsys, args)
    assert code == 0
    path = Path(first["key_file"])
    assert path.stat().st_mode & 0o777 == 0o600
    key = path.read_text()
    assert key not in json.dumps(first)
    assert _run(capsys, args) == (0, first) and path.read_text() == key
    ctx = build_context(tmp_path / "workspace")
    with TestClient(create_app(ctx)) as client:
        me = client.get("/api/v1/me", headers={"Authorization": f"Bearer {key}"})
        assert me.status_code == 200 and me.json()["workspace_id"] == first["workspace_id"]
    ctx.db.dispose()


def test_workspace_init_can_retry_after_credential_write_failure(tmp_path, monkeypatch, capsys) -> None:
    import os

    from sqlalchemy import func, select

    from omniocr.storage.db import Database
    from omniocr.storage.models import Tenant

    monkeypatch.delenv("OMNIOCR_DSN", raising=False)
    args = ["workspace", "init", "--var", str(tmp_path)]
    with monkeypatch.context() as fault:

        def fail_link(*_args):
            raise OSError("write failure")

        fault.setattr(os, "link", fail_link)
        code, failure = _run(capsys, args)
        assert code == 2 and failure["error"] == "WORKSPACE_IO_ERROR"
    db = Database(f"sqlite:///{tmp_path / 'omniocr.db'}")
    with db.system_session() as session:
        assert session.scalar(select(func.count()).select_from(Tenant)) == 0
    db.dispose()
    assert not (tmp_path / "cli" / "api_key").exists()
    assert _run(capsys, args)[0] == 0


def test_verify_export_reports_corrupt_archive_and_wrong_receipt(tmp_path, capsys) -> None:
    from omniocr.cli.main import main

    artifact = tmp_path / "export.zip"
    assert main(["verify-export", str(artifact)]) == 5
    assert json.loads(capsys.readouterr().out)["error"] == "FILE_NOT_FOUND"
    artifact.write_bytes(b"invalid ZIP")
    assert main(["verify-export", str(artifact)]) == 2
    assert json.loads(capsys.readouterr().out)["error"] == "EXPORT_TAMPERED"
    assert main(["verify-export", str(artifact), "--sha256", "0" * 64]) == 2
    assert json.loads(capsys.readouterr().out)["error"] == "EXPORT_DIGEST_MISMATCH"


def test_split_reuses_parser_evidence(tmp_path, capsys):
    common = ["--profile", "mock", "--var", str(tmp_path / "var")]
    _run(capsys, ["dataset", "generate", "--out", str(tmp_path), "--count", "1", "--seed", "81"])
    code, parsed = _run(capsys, ["parse", str(tmp_path / "smoke-81.pdf"), *common])
    assert code == 0
    plan = tmp_path / "plan.json"
    plan.write_text(
        json.dumps(
            {
                "revision": 1,
                "revision_sha256": parsed["revision_sha256"],
                "ranges": [{"start": 0, "end": 1, "template": "purchase_contract"}],
            }
        )
    )
    target = tmp_path / "out"
    cmd = [
        "doc",
        "split",
        parsed["document_id"],
        *common,
        "--plan",
        str(plan),
        "--out",
        str(target),
        "--idempotency-key",
    ]
    code, result = _run(capsys, cmd + ["one"])
    assert code == 0, result
    assert result["revision"] == 2 and result["split"]["source_revision"] == 1
    assert "records[0].contract_no" in result["fields"]
    assert json.loads((target / "result.json").read_text())["split"] == result["split"]
    assert _run(capsys, cmd + ["one"])[1]["job_id"] == result["job_id"]
    assert _run(capsys, cmd + ["next"]) == (2, {"error": "STALE_SPLIT"})


def test_per_page_language_and_text_layer_policy(tmp_path, capsys):
    from tests.integration.test_auto_templates import merge

    from omniocr.data_factory.receipt import purchase_receipt

    source = tmp_path / "pair.pdf"
    source.write_bytes(merge(purchase_receipt(760), purchase_receipt(762, english=True)).pdf)
    common = [
        "parse",
        str(source),
        "--var",
        str(tmp_path / "var"),
        "--dpi",
        "250",
        "--languages",
        "auto",
        "--auto-template",
    ]
    code, result = _run(capsys, [*common, "--native-text", "auto", "--page-language", "1=eng"])
    assert code == 0
    assert result["page_languages"] == {"1": {"source": "manual", "language": "eng"}}
    code, result = _run(capsys, [*common, "--native-text", "off"])
    assert code == 0
    assert result["page_languages"] == {
        "0": {"source": "auto", "language": "chi_sim"},
        "1": {"source": "auto", "language": "eng"},
    }
    for invalid in [["1=eng", "1=chi_sim"], ["1"], ["01=eng"], ["0=shell"]]:
        code, result = _run(
            capsys, [*common, *[arg for value in invalid for arg in ("--page-language", value)]]
        )
        assert code == 2 and result["error"] == "INVALID_OPTIONS"


def test_deskew_flag_preserves_original_reference_in_export(tmp_path, capsys):
    from tools.evaluate_deskew import sample

    from omniocr.data_factory.receipt import purchase_receipt

    source = tmp_path / "tilted.png"
    source.write_bytes(sample(purchase_receipt(9281, english=True).pdf, "png", 4.5))
    target = tmp_path / "out"
    code, result = _run(
        capsys,
        [
            "parse",
            str(source),
            "--deskew",
            "--auto-template",
            "--languages",
            "auto",
            "--native-text",
            "off",
            "--var",
            str(tmp_path / "var"),
            "--out",
            str(target),
        ],
    )
    assert code == 0, result
    data = json.loads((target / "result.json").read_bytes())
    assert data["deskew_summary"] == {"checked": 1, "corrected": 1}
    page = data["document"]["pages"][0]
    assert page["deskew"]["angle_ccw"] < 0
    assert page["deskew"]["original_sha256"] != page["render_sha256"]
    assert "grid_artifact_id" not in page


def test_parse_can_request_audited_local_engines() -> None:
    from omniocr.cli.main import build_parser

    args = build_parser().parse_args(
        ["parse", "--mode", "audit", "--engine", "E04", "--engine", "E09", "a.pdf", "b.png"]
    )
    assert args.mode == "audit" and args.engine == ["E04", "E09"] and args.more_files == ["b.png"]
    with pytest.raises(SystemExit):
        build_parser().parse_args(["parse", "--mode", "unknown", "a.pdf"])


def test_first_run_requires_all_fields_original_boxes_and_expected_engine(tmp_path, capsys):
    from tools.first_run import SOURCE, check_readings

    ds = tmp_path / "demo"
    code, _ = _run(capsys, ["dataset", "generate", "--out", str(ds), "--count", "1"])
    assert code == 0
    truth = json.loads((ds / "smoke-1000.gt.json").read_text())["fields"]
    out = tmp_path / "out"
    code, _ = _run(
        capsys,
        [
            "parse",
            str(ds / "smoke-1000.pdf"),
            "--profile",
            "mock",
            "--out",
            str(out),
            "--var",
            str(tmp_path / "work"),
            "--fields",
            str(SOURCE / "examples/contract_fields.json"),
        ],
    )
    assert code == 0
    bundle = json.loads((out / "result.json").read_text())
    rows = check_readings(bundle, truth, "FIXTURE")
    assert len(rows) == 3 and all(row["match"] for row in rows)
    assert not any(row["match"] for row in check_readings(bundle, truth, "PDF_TEXT"))
    wrong = check_readings(bundle, dict(truth, amount="0.00"), "FIXTURE")
    assert [r["field"] for r in wrong if not r["match"]] == ["amount"]
    with pytest.raises(ValueError, match="duplicate fields"):
        check_readings(dict(bundle, fields=bundle["fields"][:2]), truth, "FIXTURE")
    bundle["fields"][0]["evidence"][0]["polygon"][0][0] += 1
    with pytest.raises(ValueError, match="Invalid citation"):
        check_readings(bundle, truth, "FIXTURE")


def test_cli_disables_repair_without_skipping_review(tmp_path, capsys):
    import sqlite3

    from omniocr.data_factory.synth import generate

    source = tmp_path / "contract.pdf"
    source.write_bytes(generate(3).pdf)
    work = tmp_path / "work"
    code, result = _run(
        capsys,
        [
            "parse",
            str(source),
            "--profile",
            "mock",
            "--native-text",
            "auto",
            "--repair",
            "off",
            "--var",
            str(work),
            "--out",
            str(tmp_path / "out"),
        ],
    )
    assert code == 0 and result["status"] == "succeeded"
    with sqlite3.connect((work / "omniocr.db").as_uri() + "?mode=ro", uri=True) as db:
        payload, report = db.execute(
            "select payload, result from work_items where job_id=? and node_id='repair'",
            (result["job_id"],),
        ).fetchone()
    assert json.loads(payload)["options"]["repair"] == "off"
    assert json.loads(report)["attempts"] == 0


def test_inspect_reads_header_and_handles_unavailable_file(tmp_path, capsys, monkeypatch) -> None:
    from pathlib import Path

    from omniocr.data_factory.synth import generate

    path = tmp_path / "source.pdf"
    path.write_bytes(generate(101, pages=1).pdf)
    original = Path.read_bytes

    def bounded(self):
        if self == path:
            pytest.fail("CLI must not load a full PDF to identify the media type")
        return original(self)

    monkeypatch.setattr(Path, "read_bytes", bounded)
    code, out = _run(capsys, ["inspect", str(path)])
    assert code == 0 and out["page_count"] == 1
    path.unlink()
    code, out = _run(capsys, ["inspect", str(path)])
    assert code == 2 and out == {"file": path.name, "error": "FILE_READ_ERROR"}
