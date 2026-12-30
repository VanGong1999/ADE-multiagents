"""Build a local preview from the compiled web app, install it and exercise the packaged CLI and UI."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def digest(path: Path) -> str:
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def check_members(names: list[str]) -> None:
    forbidden = {"approvals", ".env", ".git", "var", "node_modules", "__pycache__"}
    if any(forbidden.intersection(Path(n).parts) for n in names):
        raise ValueError("unexpected private or build-time files in package")


MAC_FILES = (
    "启动工作台.command",
    "打开登录文件.command",
    "导入OCR模型.command",
    "检查离线环境.command",
    "下载本地模型.command",
    "选择本地模型.command",
    "开始使用.txt",
)


def mac_archive(source: Path, destination: Path) -> None:
    """Convert only the verified sdist, without reading local workspaces or extracting links."""
    root = source.name.removesuffix(".tar.gz")
    required = set(MAC_FILES)
    seen: set[str] = set()
    with tarfile.open(source) as archive, zipfile.ZipFile(destination, "x") as output:
        for entry in archive:
            name = entry.name
            prefix, _, relative = name.partition("/")
            if (
                prefix != root
                or not relative
                or not entry.isfile()
                or any(part in {"", ".", ".."} for part in name.split("/"))
                or "\\" in name
                or relative.casefold() in seen
            ):
                raise ValueError("unexpected macOS archive member")
            required.discard(relative)
            seen.add(relative.casefold())
            data = archive.extractfile(entry)
            if data is None:
                raise ValueError("missing archive data")
            info = zipfile.ZipInfo(name)
            info.create_system = 3
            info.external_attr = (
                0o100755
                if entry.mode & 0o111 or (relative in MAC_FILES and relative.endswith(".command"))
                else 0o100644
            ) << 16
            with data:
                output.writestr(info, data.read(), compress_type=zipfile.ZIP_DEFLATED)
        if required:
            raise ValueError("macOS start files missing")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out-dir", type=Path, default=ROOT / "var/phase7-preview")
    parser.add_argument("--report", type=Path)
    parser.add_argument(
        "--cpu-batch", action="store_true", help="Verify installed Tesseract batch import and export"
    )
    args = parser.parse_args()
    if not __debug__:
        parser.error("package checks require Python assertions")
    if not (ROOT / "web/dist/index.html").is_file():
        parser.error("build the web application first")
    uv = shutil.which("uv")
    if not uv:
        parser.error("uv is required")
    out = args.out_dir.resolve()
    out.mkdir(exist_ok=True, parents=True)
    with tempfile.TemporaryDirectory(prefix="omniocr-wheel-") as temp:
        work = Path(temp)
        # Reject stale inventory before building or copying an SBOM into the release directory.
        inventory = work / "inventory"
        subprocess.run(
            [sys.executable, str(ROOT / "tools/sbom.py"), "--check", "--out", str(inventory)],
            cwd=ROOT,
            check=True,
        )
        for name in ("inventory.json", "THIRD_PARTY.md", "sbom.cdx.json"):
            if digest(inventory / name) != digest(ROOT / "docs/licenses" / name):
                raise ValueError(f"stale {name}, regenerate with tools/sbom.py --check")
        dist = work / "dist"
        subprocess.run([uv, "build", "--offline", "--out-dir", str(dist)], cwd=ROOT, check=True)
        (wheel,) = dist.glob("*.whl")
        (sdist,) = dist.glob("*.tar.gz")
        with zipfile.ZipFile(wheel) as wheel_zip:
            names = wheel_zip.namelist()
            check_members(names)
            prefix = "omniocr/resources/web/dist/"
            shipped = [n for n in names if n.startswith(prefix) and not n.endswith("/")]
            expected = {
                prefix + path.relative_to(ROOT / "web/dist").as_posix(): path
                for path in (ROOT / "web/dist").rglob("*")
                if path.is_file() and path.name != ".DS_Store"
            }
            assert sorted(shipped) == sorted(expected), "wheel differs from the compiled workbench"
            for name in shipped:
                assert hashlib.sha256(wheel_zip.read(name)).hexdigest() == digest(expected[name]), name
            assert prefix + "bundle.json" in names and prefix + "index.html" in names
            notices = (ROOT / "web/public/assets/THIRD_PARTY.txt").read_bytes()
            assert wheel_zip.read(prefix + "assets/THIRD_PARTY.txt") == notices
            demo = (
                "index.html",
                "demo.css",
                "demo.js",
                "samples.js",
                "inventory.png",
                "supplies.png",
                "chemistry.png",
            )
            for asset in demo:
                assert (
                    wheel_zip.read(f"omniocr/resources/web/dist/demo/{asset}")
                    == (ROOT / "web/public/demo" / asset).read_bytes()
                )
            assert "omniocr/review/batch.py" in names
            assert "omniocr/pipeline/raster.py" in names
            assert any("/web/dist/assets/BatchReviews-" in n and n.endswith(".js") for n in names)
            (paired,) = [n for n in names if "/web/dist/assets/results-" in n and n.endswith(".json")]
            pairs = wheel_zip.read(paired)
            assert hashlib.sha256(pairs).hexdigest() == digest(
                ROOT / "web/src/assets/eval/augment12/results.json"
            )
            (combined,) = [
                n for n in names if "/web/dist/assets/combined-study-" in n and n.endswith(".json")
            ]
            compound = wheel_zip.read(combined)
            assert hashlib.sha256(compound).hexdigest() == digest(
                ROOT / "web/src/assets/eval/combined-study.json"
            )
            aligned = json.loads(compound)["aligned_holdout"]
            assert len(aligned) == 48 and sum(row["after"] == "exact" for row in aligned) == 38
            assert all(row["review"] for row in aligned if row["after"] == "wrong_or_conflict")
            controls = json.loads(compound)["confirmation"]
            assert len(controls) == 96 and sum(row["after"] == "exact" for row in controls) == 88
            assert sum(row["review"] and row["after"] == "wrong_or_conflict" for row in controls) == 2
            controls12 = json.loads(pairs)["rows"]
            assert len(controls12) == 39 and all(r["accepted"] == 0 for r in controls12)
            # The bundler can share byte-identical crops of covered amounts.
            assert {
                hashlib.sha256(wheel_zip.read(n)).hexdigest()
                for n in names
                if "/web/dist/assets/contract_aug12-" in n and n.endswith(".png")
            } == {r["preview_sha256"] for r in controls12}
            (study,) = [n for n in names if "/web/dist/assets/extraction-study-" in n and n.endswith(".json")]
            snapshot = wheel_zip.read(study)
            assert hashlib.sha256(snapshot).hexdigest() == digest(
                ROOT / "web/src/assets/eval/extraction-study.json"
            )
            measurements = json.loads(snapshot)
            assert [m["method"] for m in measurements["modes"]] == ["rules", "rules+DS-CHAT"]
            solo = measurements["standalone"]
            assert [m["method"] for m in solo["modes"]] == ["rules", "DS-CHAT", "rules+DS-CHAT"]
            assert solo["modes"][1]["succeeded"] == solo["samples"] == 20
            assert all(k not in snapshot for k in (b"approval_usage_after", b"credential", b"tenant_id"))
            for group, correct, gained in (("development", 75, 9), ("confirmation", 30, 18)):
                observed = measurements["recovery"][group]["total"]
                assert observed["after"]["exact"] == correct and observed["lost"] == 0
                assert observed["gained"] == gained
            assert measurements["recovery"]["development"]["total"]["after"]["masked"] == 3
            scans = measurements["deskew"]["all"]
            assert scans["tilted"]["baseline"]["exact"] == 12
            assert scans["tilted"]["deskew"]["exact"] == 29
            assert scans["upright"]["baseline"] == scans["upright"]["deskew"]
            controls = measurements["engines"]
            assert controls["workflow"] == {"samples": 7, "held": 4}
            samples = controls["samples"]
            originals = json.loads((ROOT / "docs/audit/evidence/phase-49/engines.json").read_text())["rows"]
            assert len(samples) == len(originals) == 36
            for original, sample in zip(originals, samples, strict=True):
                assert original["index"] == sample["id"]
                (image,) = [
                    n
                    for n in names
                    if f"/web/dist/assets/control-{sample['id']}-" in n and n.endswith(".png")
                ]
                assert hashlib.sha256(wheel_zip.read(image)).hexdigest() == original["source"]
            all_styles = controls["groups"]["all"]
            assert all_styles["samples"] == 36 and all_styles["conflicts"] == 18
            assert sum(all_styles["scores"]["dual"].values()) == 108
            assert sum(all_styles["scores"]["E09"].values()) == 70
            assert controls["glyphs"]["confirmation"] == {
                "samples": 36,
                "first": 2,
                "additional": 28,
                "abstain": 6,
            }
            for cohort in ("development", "confirmation"):
                paired = measurements["language"][cohort]["all"]
                assert paired["chi_sim"]["exact"] == 71
                assert paired["auto"]["exact"] == paired["auto"]["expected"] == 82
                assert paired["auto"]["conflict_held"] == 2 and paired["auto"]["auto_accepted"] == 0
            retries = measurements["retries"]
            for mode in ("control", "scoped_retry"):
                assert len(retries[mode]["groups"]) == 8
                assert retries[mode]["total"]["received"] == sum(
                    g["received"] for g in retries[mode]["groups"]
                )
            groups = measurements["orientation"]
            assert set(groups) == {"confirmation", "replication"} and all(
                len(rows) == 18 for rows in groups.values()
            )
        with tarfile.open(sdist) as tar:
            members = tar.getnames()
            check_members(members)
            for asset in demo:
                assert any(name.endswith(f"/web/public/demo/{asset}") for name in members)
            guides = {"README.md", "README.en.md", "WORKBENCH.md", "WORKBENCH-START.md"}
            targets = {
                "examples/mlx_ocr.py",
                "examples/mlx_ocr_models.json",
                "web/public/assets/THIRD_PARTY.txt",
                "web/dist/assets/THIRD_PARTY.txt",
                "docs/licenses/sbom.cdx.json",
                "docs/licenses/THIRD_PARTY.md",
                "docs/licenses/inventory.json",
                "docs/licenses/wheel-metadata.json",
                "tools/sbom.py",
                "tools/score_xfund.py",
                "tools/score_xfund.html",
                "src/omniocr/intake/ocr_metrics.ttf",
            }
            for guide in guides:
                for link in re.findall(r"\]\(([^)]+)\)", (ROOT / guide).read_text(encoding="utf-8")):
                    path = link.partition("#")[0]
                    if path and not path.startswith(("https://", "http://")):
                        targets.add(path)
            for relative in sorted(guides | targets):
                matches = [name for name in members if name.partition("/")[2] == relative]
                if len(matches) != 1 or not tar.getmember(matches[0]).isfile():
                    raise ValueError(f"missing or ambiguous guide resource: {relative}")
                archived = tar.extractfile(matches[0])
                assert archived is not None
                with archived:
                    assert hashlib.sha256(archived.read()).hexdigest() == digest(ROOT / relative), relative
            for needed in (
                "README.en.md",
                "docs/images/workbench-zh.png",
                "docs/images/workbench-en.png",
                "docs/images/flow-zh.png",
                "docs/images/flow-en.png",
                "docs/images/batch-zh.png",
                "docs/images/batch-en.png",
                "docs/adr/0040-price-evidence.md",
                "docs/adr/0041-format-review.md",
                "docs/adr/0042-local-glm.md",
                "docs/adr/0043-price-and-source-review.md",
                "docs/adr/0044-regional-price.md",
                "docs/adr/0045-local-output.md",
                "docs/adr/0046-batch-review-files.md",
                "docs/adr/0047-gross-reading.md",
                "web/bundle.py",
                *MAC_FILES,
                "tools/workbench.py",
                "web/playwright.config.ts",
                "web/e2e/helpers.ts",
                "tools/first_run.sh",
                "tools/first_run.py",
                "tools/first_run.html",
                "examples/contract_fields.json",
                "docs/adr/0048-tax-check.md",
                "web/src/components/ReviewFileSummary.tsx",
                "tools/local_ocr.py",
                "docs/adr/0039-line-readings.md",
                "docs/adr/0038-page-comparison.md",
                "docs/adr/0037-review-calendar.md",
                "web/src/components/reviewCandidates.ts",
                "docs/adr/0036-contract-evaluation.md",
                "tools/internal_eval.py",
                "docs/adr/0035-page-clues.md",
                "docs/adr/0034-contract-literals.md",
                "docs/adr/0033-aligned-seal.md",
                "tools/evaluate_aligned_seals.py",
                "docs/audit/evidence/phase-61/v4.json",
                "docs/audit/evidence/phase-61/v5.json",
                "docs/audit/evidence/phase-61/names.json",
                "docs/adr/0032-raster-receipts.md",
                "docs/adr/0031-name-word-review.md",
                "docs/audit/evidence/phase-59/clean.json",
                "docs/audit/evidence/phase-59/regression.json",
                "docs/adr/0030-line-repairs.md",
                "tools/evaluate_line_repairs.py",
                "docs/audit/evidence/phase-58/regression-off.json",
                "docs/audit/evidence/phase-58/regression-auto.json",
                "docs/audit/evidence/phase-58/regression.json",
                "docs/audit/evidence/phase-58/confirmation-off.json",
                "docs/audit/evidence/phase-58/confirmation-auto.json",
                "docs/audit/evidence/phase-58/confirmation.json",
                "docs/audit/evidence/phase-58/holdout-prior.json",
                "docs/audit/evidence/phase-58/holdout.json",
                "docs/adr/0029-seal-contrast.md",
                "tools/evaluate_seal_contrast.py",
                "docs/audit/evidence/phase-57/initial-v3.json",
                "docs/audit/evidence/phase-57/regression-v2.json",
                "docs/audit/evidence/phase-57/regression-v3.json",
                "docs/audit/evidence/phase-57/confirmation-v2.json",
                "docs/audit/evidence/phase-57/confirmation-v3.json",
                "docs/audit/evidence/phase-57/holdout-v2.json",
                "docs/audit/evidence/phase-57/holdout-v3.json",
                "docs/adr/0028-combined-scan.md",
                "tools/evaluate_combined_scans.py",
                "tools/build_combined_study.py",
                "docs/audit/evidence/phase-56/before.json",
                "docs/audit/evidence/phase-56/after.json",
                "docs/audit/evidence/phase-56/confirmation-legacy.json",
                "docs/audit/evidence/phase-56/confirmation-current.json",
                "docs/adr/0027-contract-names.md",
                "tools/evaluate_contract_layouts.py",
                "docs/audit/evidence/phase-55/before.json",
                "docs/audit/evidence/phase-55/after.json",
                "docs/audit/evidence/phase-55/confirmation-off.json",
                "docs/audit/evidence/phase-55/confirmation-on.json",
                "docs/adr/0026-scan-recovery.md",
                "tools/evaluate_scan_recovery.py",
                "docs/audit/evidence/phase-54/development.json",
                "docs/audit/evidence/phase-54/confirmation.json",
                "docs/adr/0025-augment12.md",
                "tools/evaluate_augment12.py",
                "docs/adr/0024-batch-review.md",
                "tools/build_extraction_study.py",
                "tools/evaluate_deskew.py",
                "docs/adr/0023-deskew.md",
                "docs/audit/evidence/phase-51/confirmation-baseline-upright.json",
                "docs/audit/evidence/phase-51/confirmation-baseline.json",
                "docs/audit/evidence/phase-51/confirmation-deskew-upright.json",
                "docs/audit/evidence/phase-51/confirmation-deskew.json",
                "docs/audit/evidence/phase-51/development-angle-only.json",
                "docs/audit/evidence/phase-51/development-baseline.json",
                "docs/audit/evidence/phase-51/development-deskew.json",
                "tools/evaluate_script_route.py",
                "docs/adr/0022-page-language.md",
                "docs/adr/0021-dual-evidence.md",
                "docs/audit/evidence/phase-50/development.json",
                "docs/audit/evidence/phase-50/confirmation.json",
                "tools/score_cny_engines.py",
                "tools/evaluate_written_amounts.py",
                *(
                    f"docs/audit/evidence/phase-49/{n}.json"
                    for n in ("engines", "dual", "development", "confirmation")
                ),
                "tools/evaluate_page_retries.py",
                "docs/audit/evidence/phase-48/paired.json",
                "tools/verify_installed_batch.py",
                "docs/audit/evidence/phase-22/batch-eval.json",
            ):
                assert any(name.endswith("/" + needed) for name in members), needed
            for needed in ("paired.json", "paired-300.json", "tiled.json", "ablation.json"):
                assert any(name.endswith("/docs/audit/evidence/phase-38/" + needed) for name in members), (
                    needed
                )
            for name in ("confirmation", "confirmation-upright", "after-repair", "after-upright"):
                source = f"docs/audit/evidence/phase-46/{name}.json"
                (included,) = [m for m in members if m.endswith("/" + source)]
                evidence = tar.extractfile(included)
                assert evidence is not None
                with evidence:
                    assert hashlib.sha256(evidence.read()).hexdigest() == digest(ROOT / source)
            paired = "docs/audit/evidence/phase-39/paired.json"
            assert any(name.endswith("/" + paired) for name in members)
            for record in json.loads((ROOT / paired).read_bytes())["records"]:
                pdf = f"/web/src/assets/eval/receipt-{record['seed']}.pdf"
                (original,) = [name for name in members if name.endswith(pdf)]
                contents = tar.extractfile(original)
                assert contents is not None
                with contents:
                    assert hashlib.sha256(contents.read()).hexdigest() == record["source"]
            for dpi in ("200", "300"):
                data = json.loads(
                    (
                        ROOT / f"docs/audit/evidence/phase-38/paired{'-300' if dpi == '300' else ''}.json"
                    ).read_bytes()
                )
                for case in data["pages"]:
                    pdf = f"/web/src/assets/eval/p{case['id']}.pdf"
                    (original,) = [name for name in members if name.endswith(pdf)]
                    contents = tar.extractfile(original)
                    assert contents is not None
                    with contents:
                        assert hashlib.sha256(contents.read()).hexdigest() == case["source"]
                    suffix = f"/web/src/assets/eval/p{case['id']}-{dpi}.png"
                    (member,) = [name for name in members if name.endswith(suffix)]
                    stream = tar.extractfile(member)
                    assert stream is not None
                    with stream:
                        assert hashlib.sha256(stream.read()).hexdigest() == case["raster"]
            for phase, seed in ((29, 42), (32, 913)):
                for stage in ("before", "after"):
                    name = f"docs/audit/evidence/phase-{phase}/{stage}-{seed}.json"
                    (member,) = [m for m in members if m.endswith("/" + name)]
                    stream = tar.extractfile(member)
                    assert stream is not None
                    with stream:
                        content = stream.read()
                    assert content == (ROOT / name).read_bytes()
                    (work / f"{stage}-{seed}.json").write_bytes(content)
        again = work / "again"
        subprocess.run([uv, "build", "--offline", "--wheel", "--out-dir", str(again)], cwd=ROOT, check=True)
        assert digest(again / wheel.name) == digest(wheel)
        lib = work / "installed"
        subprocess.run(
            [uv, "pip", "install", "--offline", "--no-deps", "--target", str(lib), str(wheel)], check=True
        )
        env = {k: v for k, v in os.environ.items() if not k.startswith("OMNIOCR_")}
        env.update(PYTHONPATH=str(lib), OMNIOCR_VAR=str(work / "var"))
        smoke = """
import os
import shutil
from pathlib import Path
import omniocr
from fastapi.testclient import TestClient
from omniocr.api.app import create_app
from omniocr.app_context import build_context
assert Path(omniocr.__file__).is_relative_to(os.environ["PYTHONPATH"])
ctx = build_context(Path(os.environ["OMNIOCR_VAR"]), profile="mock")
with TestClient(create_app(ctx)) as client:
    key = (ctx.var_dir / "cli" / "api_key").read_text()
    assert client.get("/api/v1/me", headers={"Authorization": f"Bearer {key}"}).status_code == 200
    headers = {"Authorization": f"Bearer {key}", "Content-Type":"application/json"}
    for seed in (42,913):
        reports=[]
        for stage in ("before","after"):
            data = Path(f"{stage}-{seed}.json").read_bytes()
            uploaded = client.post("/api/v1/benchmarks", headers=headers, content=data)
            assert uploaded.status_code == 201
            bid=uploaded.json()["benchmark_id"]
            detail=client.get(f"/api/v1/benchmarks/{bid}",headers=headers)
            assert detail.status_code == 200
            reports.append(detail.json())
        prior, current = reports
        assert prior["dataset"] == current["dataset"]
        assert prior["batch"]["ocr"]["errors"] > current["batch"]["ocr"]["errors"]
        assert prior["batch"]["critical"] == current["batch"]["critical"]
    from html.parser import HTMLParser
    class Scripts(HTMLParser):
        def handle_starttag(self, tag, attrs):
            if tag == "script" and "src" in dict(attrs):
                sources.append(dict(attrs)["src"])
    sources = []
    response = client.get("/app/")
    assert response.status_code == 200
    licences = client.get("/app/assets/THIRD_PARTY.txt")
    assert licences.status_code == 200 and "MIT License" in licences.text
    Scripts().feed(response.text)
    assert sources and all(client.get(src).status_code == 200 for src in sources)
ctx.db.dispose()
"""
        commands = [
            ["-m", "omniocr.cli.main", "workspace", "init"],
            ["-c", smoke],
            ["-m", "omniocr.cli.main", "dataset", "generate", "--out", "demo", "--count", "1"],
            [
                "-m",
                "omniocr.cli.main",
                "parse",
                "demo/smoke-1000.pdf",
                "--profile",
                "mock",
                "--template",
                "purchase_contract",
                "--languages",
                "chi_sim",
                "--out",
                "output",
            ],
        ]
        for command in commands:
            subprocess.run(
                [sys.executable, "-P", *command], cwd=work, env=env, stdout=subprocess.DEVNULL, check=True
            )
        files = sorted(p.name for p in (work / "output").iterdir())
        assert {"result.json", "export.zip"} <= set(files)
        archive = work / "output/export.zip"
        subprocess.run(
            [
                sys.executable,
                "-P",
                "-m",
                "omniocr.cli.main",
                "verify-export",
                str(archive),
                "--sha256",
                digest(archive),
            ],
            cwd=work,
            env=env,
            stdout=subprocess.DEVNULL,
            check=True,
        )
        report = {
            "web_licences_sha256": hashlib.sha256(notices).hexdigest(),
            "wheel": wheel.name,
            "wheel_sha256": digest(wheel),
            "sdist": sdist.name,
            "sdist_sha256": digest(sdist),
            "guide_resources_verified": len(targets | guides),
            "reproducible_wheel": True,
            "isolated_import": True,
            "web_bundle": True,
            "web_files_verified": len(shipped),
            "combined_sha256": hashlib.sha256(compound).hexdigest(),
            "augment12_sha256": hashlib.sha256(pairs).hexdigest(),
            "study_sha256": hashlib.sha256(snapshot).hexdigest(),
            "historical_model_only_samples": solo["samples"],
            "retry_measurements": {k: v["total"] for k, v in retries.items()},
            "orientation_pairs": sum(len(rows) // 2 for rows in groups.values()),
            "local_workspace_signin": True,
            "installed_batch_comparison_inputs": True,
            "installed_mock_cli_parse": True,
            "installed_cli_verify_export": True,
            "test_dependencies": "existing pinned Python environment",
            "outputs": files,
        }
        if args.cpu_batch:
            # The E09 regression includes a known missed digit tied to the reference fonts.
            # Keep OCR configuration isolated and pass only the synthetic fixture font root.
            if font_dir := os.environ.get("OMNIOCR_SYNTH_FONT_DIR"):
                env["OMNIOCR_SYNTH_FONT_DIR"] = str(Path(font_dir).expanduser().resolve())
            cpu_batch = subprocess.run(
                [sys.executable, "-P", str(ROOT / "tools/verify_installed_batch.py")],
                cwd=work,
                env=env,
                check=True,
                stdout=subprocess.PIPE,
                text=True,
            )
            report["installed_cpu_batch"] = json.loads(cpu_batch.stdout)
        mac = dist / (sdist.name.removesuffix(".tar.gz") + "-macos.zip")
        mac_archive(sdist, mac)
        with zipfile.ZipFile(mac) as mac_zip:
            assert mac_zip.testzip() is None
            for name in MAC_FILES:
                mac_member = mac_zip.getinfo(sdist.name.removesuffix(".tar.gz") + "/" + name)
                assert mac_zip.read(mac_member) == (ROOT / name).read_bytes()
                if name.endswith(".command"):
                    assert (mac_member.external_attr >> 16) & 0o100
        report.update(macos_zip=mac.name, macos_sha256=digest(mac))
        # Publish the checksum file last.
        checksums = []
        for path in (wheel, sdist, mac, ROOT / "docs/licenses/sbom.cdx.json"):
            target = out / path.name
            with tempfile.NamedTemporaryFile(dir=out, delete=False) as tmp:
                tmp.write(path.read_bytes())
            Path(tmp.name).replace(target)
            assert digest(target) == digest(path)
            checksums.append(f"{digest(target)}  {path.name}\n")
        with tempfile.NamedTemporaryFile(dir=out, delete=False) as tmp:
            tmp.write("".join(checksums).encode())
        Path(tmp.name).replace(out / "SHA256SUMS")
        report["manifest_sha256"] = digest(out / "SHA256SUMS")
        if args.report:
            args.report.parent.mkdir(parents=True, exist_ok=True)
            args.report.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
        print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
