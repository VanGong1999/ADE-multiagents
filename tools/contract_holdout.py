"""Score blinded local contract annotations against original, unreviewed result bundles."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import zipfile
from collections import Counter
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import IO, Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from omniocr.domain.evidence import CitationIndex
from omniocr.domain.ir import DocumentRevision
from omniocr.evaluation.fields import FieldSpec, score_fields
from omniocr.exports.service import MAX_BATCH_BYTES, verify_zip

KINDS = {
    "contract_no": "string",
    "party_a": "string",
    "party_b": "string",
    "amount": "money",
    "sign_date": "date",
    "signer": "string",
}


class Label(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    status: Literal["value", "absent", "unreadable", "conflict"]
    value: str | None = None
    page: int | None = Field(default=None, ge=1)


class Reference(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    sha: str = Field(pattern="^[0-9a-f]{64}$")
    pages: int = Field(ge=1)
    fields: dict[str, Label]


def evaluate(refs: list[Reference], excluded: set[str], bundles: Iterable[dict[str, Any]]) -> dict[str, Any]:
    ids = {r.sha for r in refs}
    if (
        not ids
        or len(ids) != len(refs)
        or not excluded
        or ids & excluded
        or any(not re.fullmatch("[0-9a-f]{64}", x) for x in excluded)
    ):
        raise ValueError("invalid or overlapping split")
    remaining = {r.sha: r for r in refs}
    counts: dict[str, Counter[str]] = {key: Counter() for key in KINDS}

    def score(ref: Reference, bundle: dict[str, Any]) -> None:
        if ref.fields.keys() != KINDS.keys():
            raise ValueError("incomplete labels")
        fields = bundle.get("fields", [])
        by_key = {f["name"]: f for f in fields}
        if len(by_key) != len(fields):
            raise ValueError("ambiguous prediction")
        doc = DocumentRevision.model_validate(bundle["document"]) if bundle else None
        if doc and (
            doc.revision != 1
            or doc.parent_revision is not None
            or bundle.get("revision", 1) != 1
            or bundle.get("review_decisions")
            or any(
                "review" in f
                or any(
                    r in ("REVIEW_CORRECTED", "REVIEW_ACCEPTED", "REVIEW_REJECTED")
                    for r in f.get("reasons", [])
                )
                for f in fields
            )
        ):
            raise ValueError("expected original unreviewed results")
        if doc and [p.page_index for p in doc.pages] != list(range(ref.pages)):
            raise ValueError("result pages do not match the reference")
        citations = CitationIndex(doc) if doc else None
        for key, label in ref.fields.items():
            c = counts[key]
            c[label.status] += 1
            f = by_key.get(key, {})
            prediction = f.get("normalized")
            accepted = f.get("disposition") == "accepted"
            if label.status != "value":
                if label.value is not None or label.page is not None:
                    raise ValueError("unexpected value or page")
                c["unsupported_prediction"] += int(prediction is not None)
                c["unsafe_accept"] += int(accepted)
                continue
            if not label.value or not label.value.strip() or not label.page or label.page > ref.pages:
                raise ValueError("invalid label or physical page")
            outcome = score_fields(
                "blind", {key: label.value}, {key: prediction}, [FieldSpec(key, KINDS[key])]
            ).outcomes[0]
            c["covered"] += int(outcome.status != "missing")
            c["strict_match"] += int(outcome.strict_match)
            correct = outcome.status == "correct"
            c["normalized_match"] += int(correct)
            located = (
                correct
                and citations is not None
                and any(
                    (ref_ev := citations.quote(item, f.get("raw"))) and ref_ev.page_index == label.page - 1
                    for item in f.get("evidence", [])
                )
            )
            c["matched_on_page"] += int(located)
            c["unsafe_accept"] += int(accepted and not located)

    for bundle in bundles:
        ref = remaining.pop(bundle["document"]["source_sha256"], None)
        if ref is None:
            raise ValueError("unexpected or duplicate result")
        score(ref, bundle)
    for ref in remaining.values():
        score(ref, {})
    rates = {
        key: {
            k: c[k] / c["value"] if c["value"] else None
            for k in ("covered", "strict_match", "normalized_match", "matched_on_page")
        }
        for key, c in counts.items()
    }
    return {"documents": len(refs), "missing_results": len(remaining), "fields": counts, "rates": rates}


def _read(stream: IO[Any]) -> Any:
    def unique(items: list[tuple[str, Any]]) -> dict[str, Any]:
        parsed = dict(items)
        if len(parsed) != len(items):
            raise ValueError("duplicate key")
        return parsed

    def reject(_: str) -> None:
        raise ValueError("invalid number")

    return json.load(stream, object_pairs_hook=unique, parse_constant=reject)


def read_local(path: Path) -> Any:
    with path.open(encoding="utf-8") as stream:
        return _read(stream)


def predictions(paths: Iterable[Path]) -> Iterator[dict[str, Any]]:
    """Read one result at a time. Never extract archive members to disk."""
    for path in paths:
        if path.suffix.lower() != ".zip":
            yield read_local(path)
            continue
        with path.open("rb") as fh, zipfile.ZipFile(fh) as archive:
            if sum(info.file_size for info in archive.infolist()) > MAX_BATCH_BYTES + 1024 * 1024:
                raise ValueError("oversized archive")
            manifest = verify_zip(fh)
            if manifest.get("kind") not in ("omniocr.batch-export.v1", "omniocr.batch-export.v2"):
                raise ValueError("expected a batch archive")
            for item in manifest["files"]:
                if item["format"] != "json" or item["review_decisions"] or item["revision"] != 1:
                    raise ValueError("expected unreviewed batch JSON")
                with archive.open(item["path"]) as stream:
                    bundle = _read(stream)
                doc = bundle["document"]
                digest = hashlib.sha256(
                    json.dumps(bundle, sort_keys=True, ensure_ascii=False).encode()
                ).hexdigest()
                if (
                    doc["document_id"] != item["document_id"]
                    or doc["produced_by_job"] != item["job_id"]
                    or digest != item["revision_sha256"]
                ):
                    raise ValueError("revision mismatch")
                yield bundle


def disagreements(first: list[Reference], second: list[Reference]) -> dict[int, list[str]]:
    """Return only original form positions and field names, never values or PDFs."""
    by_sha = {ref.sha: ref for ref in second}
    if len(second) != len(by_sha) or len(first) != len(second) or set(by_sha) != {r.sha for r in first}:
        raise ValueError("review samples differ")
    diff = {}
    for index, ref in enumerate(first, 1):
        other = by_sha[ref.sha]
        if (
            ref.pages != other.pages
            or ref.fields.keys() != KINDS.keys()
            or other.fields.keys() != KINDS.keys()
        ):
            raise ValueError("different pages or incomplete fields")
        if keys := [k for k in KINDS if ref.fields[k] != other.fields[k]]:
            diff[index] = keys
    return diff


def summary_html(report: dict[str, Any]) -> str:
    """Render fixed labels and aggregate numbers only."""
    names = ("合同编号", "甲方", "乙方", "合同总额", "签订日期", "签字人")
    rows = []
    for key, name in zip(KINDS, names, strict=True):
        counts = report["fields"][key]
        cells = []
        for metric in ("covered", "strict_match", "normalized_match", "matched_on_page"):
            value = report["rates"][key][metric]
            if value is None:
                cells.append("<td>—</td>")
            else:
                cells.append(f'<td>{value:.1%}<br><meter value="{value}" max="1"></meter></td>')
        rows.append(
            f"<tr><th>{name}</th><td>{counts['value']}</td>{''.join(cells)}"
            f"<td>{counts['unsupported_prediction']}</td><td>{counts['unsafe_accept']}</td></tr>"
        )
    return f"""<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'">
<title>合同字段评估 · OmniOCR</title>
<style>
body{{font:16px/1.6 system-ui;color:#173733;background:#f3f7f6;max-width:1120px;margin:40px auto}}
table{{width:100%;background:white;border-collapse:collapse;font-variant-numeric:tabular-nums}}
td,th{{padding:14px;border-bottom:1px solid #d3dfdd;text-align:center}}
thead{{background:#085b52;color:white}}meter{{width:88px}}small{{color:#486762}}
</style>
<small>OmniOCR　/　离线评估</small><h1>合同字段评估</h1>
<p>共 {report["documents"]} 份合同，缺少结果 {report["missing_results"]} 份。缺失结果仍计入分母。</p>
<table><thead><tr><th>字段</th><th>有值数</th><th>覆盖率</th><th>严格匹配</th><th>规范匹配</th>
<th>匹配且同页</th><th>无依据预测数</th><th>风险接受数</th></tr></thead>
<tbody>{"".join(rows)}</tbody></table>
<p>比例以有明确标注值的合同数为分母。横线表示没有可评分值。严格匹配比较系统输出的标准值与标注，规范匹配另处理金额和日期格式。</p>
<p>无依据预测指缺失、不可辨认或冲突时仍给出值。风险接受指系统已接受但值或页码证据未通过核对。
页码匹配不能证明框选范围与角色正确。这些指标不衡量全文 OCR 字符准确率。</p></html>"""


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("annotations", type=Path)
    parser.add_argument("excluded", type=Path, help="Development and calibration SHA-256 list, one per line")
    parser.add_argument("results", type=Path, nargs="*", help="Original JSON or JSON batch ZIP")
    parser.add_argument("--second", type=Path, help="Require agreement with a second independent annotation")
    parser.add_argument("--html", type=Path, help="Write a new local aggregate HTML report")
    args = parser.parse_args()
    try:
        refs = [Reference.model_validate(x) for x in read_local(args.annotations)]
        excluded = set(args.excluded.read_text().splitlines())
        if args.second:
            if args.second.samefile(args.annotations):
                parser.error("Provide a separate annotation file.")
            other = [Reference.model_validate(x) for x in read_local(args.second)]
            if diff := disagreements(refs, other):
                parser.error(
                    "Resolve annotation differences before scoring (document number → fields): "
                    + json.dumps(diff)
                )
        report = evaluate(refs, excluded, predictions(args.results))
        if args.html:
            with args.html.open("x", encoding="utf-8") as stream:
                stream.write(summary_html(report))
        print(json.dumps(report))
    except FileExistsError:
        parser.error("Report already exists. Choose a new filename.")
    except (zipfile.BadZipFile, OSError, ValueError, TypeError, KeyError, AttributeError, IndexError):
        parser.error("Check labels, split overlap, and original unreviewed first-revision JSON or batch ZIP.")


if __name__ == "__main__":
    main()
