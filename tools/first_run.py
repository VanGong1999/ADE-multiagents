"""Check two freshly generated contracts against the CLI, evidence store and ZIP exports."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import subprocess
import sys
import time
import zipfile
from html import escape
from pathlib import Path
from typing import Any

from omniocr.app_context import build_context
from omniocr.cli.main import _local_scope
from omniocr.domain.evidence import CitationIndex
from omniocr.domain.ir import DocumentRevision
from omniocr.exports.service import verify_zip
from omniocr.storage.repo import Repo

SOURCE = Path(__file__).resolve().parents[1]
FIELDS = {"contract_no": "合同编号", "amount": "金额", "date": "签订日期"}
FILES = ["smoke-1000.pdf", "smoke-1001.pdf"]


def run(name: str, *args: str) -> dict[str, Any]:
    started = time.monotonic()
    log = Path(name + ".json")
    with log.open("wb") as stream:
        proc = subprocess.run([sys.executable, "-I", "-m", "omniocr.cli.main", *args], stdout=stream)
    print(f"{name}  {time.monotonic() - started:.1f}s", flush=True)
    if proc.returncode:
        raise SystemExit(f"{name} failed ({proc.returncode}). See {log.absolute()}")
    result = json.loads(log.read_text(encoding="utf-8"))
    if not isinstance(result, dict):
        raise ValueError(f"Unexpected output in {log}")
    return result


def require(ok: bool, message: str) -> None:
    if not ok:
        raise ValueError(message)


def check_readings(bundle: dict[str, Any], truth: dict[str, str], engine: str) -> list[dict[str, Any]]:
    doc = DocumentRevision.model_validate(bundle["document"])
    artifacts = {int(k): v for k, v in bundle["page_artifacts"].items()}
    index = CitationIndex(doc)
    require(artifacts == index.artifacts, "Page binding mismatch")
    engines = {c.candidate_id: c.engine_id for c in doc.candidates}
    fields = bundle["fields"]
    require(
        len(fields) == len(FIELDS) and {f["name"] for f in fields} == set(FIELDS),
        "missing or duplicate fields",
    )
    rows = []
    for field in fields:
        name, raw = field["name"], field["raw"]
        expected = truth[name]
        evidence = field["evidence"]
        box = ""
        actual = ""
        page = 0
        if evidence:
            ref = index.quote(evidence[0], raw)
            if ref is None:
                raise ValueError(f"Invalid citation for {name}")
            page = ref.page_index
            actual = engines.get(ref.candidate_id or "", "")
            if ref.polygon:
                box = " ".join(f"{x},{y}" for x, y in ref.polygon)
        value = (raw or "").strip()
        if name == "amount" and value.startswith(("¥", "￥")):
            value = value[1:].strip()
        rows.append(
            dict(
                field=name,
                raw=raw,
                expected=expected,
                engine=actual,
                box=box,
                page=page,
                match=bool(box and actual == engine and value == expected),
            )
        )
    return rows


def check_batch(profile: str, engine: str, report: dict[str, Any]) -> list[dict[str, Any]]:
    entries = report["files"]
    require(
        [e["filename"] for e in entries] == FILES and len({e["job_id"] for e in entries}) == 2,
        "Expected one unique job per PDF in input order",
    )
    work = Path("work-" + profile).resolve()
    ctx = build_context(work, profile=profile)
    results = []
    try:
        scope = _local_scope(ctx.db, work)
        for file, entry in zip(FILES, entries, strict=True):
            require(
                entry["status"] == "succeeded"
                and entry["scope"] == ("mock" if profile == "mock" else "offline_real"),
                f"{file} incomplete",
            )
            pdf = Path("demo") / file
            gt = json.loads(pdf.with_suffix(".gt.json").read_text(encoding="utf-8"))
            truth = gt["fields"]
            folder = Path("out-" + profile) / entry["job_id"]
            bundle = json.loads((folder / "result.json").read_text(encoding="utf-8"))
            doc = bundle["document"]
            require(doc["source_sha256"] == hashlib.sha256(pdf.read_bytes()).hexdigest(), "Wrong PDF")
            archive = folder / "export.zip"
            with archive.open("rb") as stream:
                manifest = verify_zip(stream)
            with zipfile.ZipFile(archive) as z:
                require(json.loads(z.read("document.json")) == bundle, "ZIP and JSON disagree")
            require(
                manifest["revision_sha256"] == entry["revision_sha256"]
                and entry["document_id"] == manifest["document_id"] == doc["document_id"]
                and entry["revision"] == manifest["revision"] == doc["revision"],
                "Wrong revision",
            )
            rows = check_readings(bundle, truth, engine)
            pages = []
            observed = {c["page_index"] for c in doc["candidates"] if c["engine_id"] == engine and c["text"]}
            require(len(doc["pages"]) == len(gt["pages"]), "Page count mismatch")
            with ctx.db.tenant_session(scope) as session:
                for i, page in enumerate(doc["pages"]):
                    require(
                        page["page_index"] == i and page["outcome"] == "ok" and i in observed,
                        f"{file} page {i + 1} has no successful {engine} reading",
                    )
                    _, image = ctx.store.read(Repo(session, scope), page["render_artifact_id"])
                    require(hashlib.sha256(image).hexdigest() == page["render_sha256"], "Wrong page image")
                    pages.append(
                        dict(
                            width=page["width_px"],
                            height=page["height_px"],
                            image=base64.b64encode(image).decode("ascii"),
                        )
                    )
            results.append(dict(file=file, engine=engine, archive=str(archive), rows=rows, pages=pages))
    finally:
        ctx.db.dispose()
    return results


def main() -> None:
    if Path.cwd() != Path(sys.prefix).parent or any(
        p.name not in {"env", ".DS_Store"} for p in Path.cwd().iterdir()
    ):
        raise SystemExit("Use bash tools/first_run.sh to create a fresh local run directory.")
    paddle = bool(os.environ.get("OMNIOCR_PADDLE_DIR"))
    run("doctor", "doctor", "--profile", "cpu", "--var", "work-cpu")
    run("generate", "dataset", "generate", "--out", "demo", "--count", "2")
    results = []
    for profile, engine in [("mock", "FIXTURE"), ("cpu", "E04" if paddle else "PDF_TEXT")]:
        extra = ["--engine", "E04", "--native-text", "off"] if engine == "E04" else []
        report = run(
            "parse-" + profile,
            "parse",
            *(f"demo/{f}" for f in FILES),
            "--profile",
            profile,
            "--fields",
            str(SOURCE / "examples/contract_fields.json"),
            "--var",
            "work-" + profile,
            "--out",
            "out-" + profile,
            *extra,
        )
        results.extend(check_batch(profile, engine, report))
    passed = True
    for result in results:
        count = sum(r["match"] for r in result["rows"])
        passed &= count == len(FIELDS)
        print(result["engine"], result["file"], f"{count}/{len(FIELDS)}")
    output = Path("report.html")
    output.write_text(render(results), encoding="utf-8")
    print(output.resolve().as_uri())
    if not passed:
        raise SystemExit("Some readings or citations differ. Review report.html.")


def render(results: list[dict[str, Any]]) -> str:
    parts = []
    links = []
    for n, result in enumerate(sorted(results, key=lambda r: r["engine"] == "FIXTURE")):
        score = sum(row["match"] for row in result["rows"])
        links.append(f'<a href="#doc{n}">{result["engine"]} · {result["file"]} · {score}/{len(FIELDS)}</a>')
        buttons = []
        for row in result["rows"]:
            state = "相符 · Match" if row["match"] else "待核对 · Check"
            buttons.append(f"""<button {"" if row["match"] else "data-check"}
            data-page="{row["page"]}" data-box="{escape(row["box"])}" aria-pressed="false">
            {FIELDS[row["field"]]} · {row["field"]} <span>{state}</span>
            <strong>{escape(row["raw"] or "—")}</strong>参考 · Expected {escape(row["expected"])}
            <br>来源 · Source {escape(row["engine"] or "—")}</button>""")
        pages = "".join(
            f"""<svg hidden viewBox="0 0 {page["width"]} {page["height"]}" aria-label="Page {i + 1}">
        <image width="100%" height="100%" href="data:image/png;base64,{page["image"]}"/>
        <polygon fill="#f7b75755" stroke="#c26300" stroke-width="3"/></svg>"""
            for i, page in enumerate(result["pages"])
        )
        options = "".join(
            f'<option value="{i}">第 {i + 1} 页 / Page {i + 1}</option>' for i in range(len(result["pages"]))
        )
        parts.append(f"""<section id="doc{n}"><div><h2>{result["file"]} · {result["engine"]}</h2>
        {"".join(buttons)}<a download href="{escape(result["archive"])}">下载已校验导出包 · Verified ZIP ↓</a>
        </div>
        <div><label>原页 · Source <select>{options}</select></label>{pages}</div></section>""")
    return (
        (SOURCE / "tools/first_run.html")
        .read_text(encoding="utf-8")
        .replace("<!--cards-->", "".join(parts))
        .replace("<!--links-->", "".join(links))
    )


if __name__ == "__main__":
    main()
