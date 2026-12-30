"""Submit a mixed batch over HTTP before draining the isolated CPU runner, then score each file."""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import tempfile
import zipfile
from pathlib import Path
from typing import Any
from urllib.parse import quote

from fastapi.testclient import TestClient

from omniocr.api.app import create_app
from omniocr.app_context import build_context
from omniocr.data_factory.dataset import build, load, validate
from omniocr.data_factory.synth import text_width
from omniocr.evaluation.fields import Aggregate, score_fields
from omniocr.evaluation.structure import iou
from omniocr.exports.service import verify_zip
from omniocr.identity.service import IdentityService
from phase5_eval import SPECS, _bbox, _printed, _to_px, _truth, score_transcript


def _field_values(result: dict[str, Any]) -> dict[str, tuple[str | None, str | None]]:
    return {f["path"]: (f.get("raw"), f.get("normalized")) for f in result["fields"]}


# These labels come from the frozen generators. Match the labelled role and complete value
# together so identical digits elsewhere on the page cannot validate a field.
PRINTED_LABELS = {
    "contract_no": "合同编号",
    "amount": "金额",
    "invoice_code": "发票代码",
    "invoice_no": "发票号码",
    "total": "价税合计（小写）",
}


def _field_location(
    path: str, value: str, truth: dict[str, Any], pages: dict[int, dict[str, Any]], refs: list[dict[str, Any]]
) -> dict[str, Any]:
    label = PRINTED_LABELS[path]
    forms = _printed(value)
    matches = [
        (p, line)
        for p in truth["pages"]
        for line in p["lines"]
        if line["text"].startswith(label + "：") and line["text"].split("：", 1)[1].removeprefix("¥") in forms
    ]
    visible = [(p, line) for p, line in matches if line.get("visible", True)]
    if not visible:
        return {"status": "occluded" if matches else "unannotated", "best_iou": None}
    targets = []
    for p, line in visible:
        idx = p["page_index"]
        page = pages.get(idx)
        if not page:
            continue
        if "polygon_px" in line and (p["width_px"], p["height_px"]) == (page["width_px"], page["height_px"]):
            points = line["polygon_px"]
        elif "bbox_pt" in line and page.get("page_to_px"):
            x0, y0, x1, y1 = line["bbox_pt"]
            points = [_to_px(page, x, y, p["height_pt"]) for x, y in ((x0, y0), (x1, y0), (x1, y1), (x0, y1))]
        else:
            continue
        targets.append((idx, "line", _bbox(points)))
        # An affine render preserves fractions along the baseline. Curled and perspective
        # lines have no supported mapping from text advance to a word box here.
        if len(points) == 4 and all(
            abs(points[0][k] + points[2][k] - points[1][k] - points[3][k]) < 0.1 for k in (0, 1)
        ):
            fraction = text_width(label + "：", 12) / text_width(line["text"], 12)
            top, right_top, right_bottom, bottom = points
            edges = [
                [a + fraction * (b - a) for a, b in zip(start, end, strict=True)]
                for start, end in ((top, right_top), (bottom, right_bottom))
            ]
            targets.append((idx, "word", _bbox([edges[0], right_top, right_bottom, edges[1]])))
    if not targets:
        return {"status": "unmapped", "best_iou": None}
    cited = [ref for ref in refs if ref["verified"] and ref.get("polygon")]
    scores = [
        iou(_bbox(ref["polygon"]), box) if ref["page_index"] == idx else 0.0
        for ref in cited
        for idx, granularity, box in targets
        if ref["granularity"] == granularity
    ]
    if cited and not scores:
        return {"status": "unmapped", "best_iou": None}
    best = max(scores, default=None)
    return {
        "status": "no_box" if best is None else "matched" if best >= 0.5 else "low_overlap",
        "best_iou": best,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seed", type=int, default=42, help="Synthetic dataset seed")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--languages", choices=("auto", "chi_sim", "chi_sim+eng"), default="auto")
    parser.add_argument("--dpi", type=int, default=200, choices=range(72, 401), metavar="72..400")
    parser.add_argument("--rerun", action="store_true", help="Score a new revision and compare field values")
    parser.add_argument("--verify-batch-export", action="store_true")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="omniocr-batch-") as tmp:
        root = Path(tmp)
        ds = build(root / "dataset", "smoke", "1.0.0", profile="smoke", seed=args.seed).path
        if not validate(ds)["valid"]:
            raise ValueError("invalid dataset")
        header, samples = load(ds)
        batch = [s for s in samples if s.split == "test"]
        ctx = build_context(root / "jobs", profile="cpu")
        ids = IdentityService(ctx.db)
        admin = ids.authenticate(ids.bootstrap("batch-eval").api_key)
        key = ids.create_api_key(admin, ids.create_principal(admin, "batch-reader", {"operator"}))
        tickets = {}
        aggregate = Aggregate()
        files = []
        export_report = {}
        expected_exports = {}
        reference_chars = character_errors = 0
        with TestClient(create_app(ctx), headers={"Authorization": f"Bearer {key}"}) as client:
            for sample in batch:
                path = ds / sample.input_ref
                options = {
                    "mode": "balanced",
                    "dpi": args.dpi,
                    "languages": args.languages,
                    "native_text": "off",
                    "schema": {"template": sample.doc_type},
                }
                with path.open("rb") as file:
                    res = client.post(
                        "/api/v1/jobs",
                        files={"file": (path.name, file)},
                        data={"options": json.dumps(options)},
                        headers={"Idempotency-Key": sample.sample_id},
                    )
                res.raise_for_status()
                tickets[sample.sample_id] = res.json()
            job_ids = [t["job_id"] for t in tickets.values()]
            assert len(set(job_ids)) == len(batch)
            query = [("job_id", jid) for jid in job_ids] + [("include_progress", "true")]
            initial = client.get("/api/v1/jobs", params=query)
            initial.raise_for_status()
            before = {j["job_id"]: j["progress"] for j in initial.json()["jobs"]}
            assert set(before) == set(job_ids) and all(
                p["finished"] == 0 and p["total"] for p in before.values()
            )
            ctx.runner().run_until_idle(max_steps=4000)
            status = client.get("/api/v1/jobs", params=query)
            status.raise_for_status()
            jobs = {j["job_id"]: j for j in status.json()["jobs"]}
            assert set(jobs) == set(job_ids)
            for sample in batch:
                ticket = tickets[sample.sample_id]
                jid = ticket["job_id"]
                completed = jobs[jid]["progress"]
                detail = client.get(f"/api/v1/jobs/{jid}")
                detail.raise_for_status()
                latest: dict[str, dict[str, Any]] = {}
                for n in detail.json()["nodes"]:
                    if n["attempt"] > latest.get(n["node_id"], {}).get("attempt", 0):
                        latest[n["node_id"]] = n
                assert completed["total"] == len(latest)
                assert completed["finished"] == sum(
                    n["status"] in {"succeeded", "partial", "cancelled", "skipped", "failed"}
                    for n in latest.values()
                )
                result = client.get(f"/api/v1/jobs/{jid}/result")
                result.raise_for_status()
                data = result.json()
                replay = {}
                if args.rerun:
                    original = data
                    run = client.post(
                        f"/api/v1/jobs/{jid}/rerun", headers={"Idempotency-Key": f"rerun-{jid}"}
                    )
                    run.raise_for_status()
                    assert run.json()["rerun_of"] == jid and run.json()["job_id"] != jid
                    ctx.runner().run_until_idle(max_steps=4000)
                    jid = run.json()["job_id"]
                    new_result = client.get(f"/api/v1/jobs/{jid}/result")
                    new_result.raise_for_status()
                    data = new_result.json()
                    assert data["revision"] > original["revision"]
                    replay = {
                        "from_revision": original["revision"],
                        "to_revision": data["revision"],
                        "same_field_values": _field_values(original) == _field_values(data),
                    }
                    old = client.get(f"/api/v1/jobs/{ticket['job_id']}/result")
                    old.raise_for_status()
                    assert old.json()["revision_sha256"] == original["revision_sha256"]
                    rerun_status = client.get(f"/api/v1/jobs/{jid}")
                    rerun_status.raise_for_status()
                    jobs[jid] = rerun_status.json()
                assert (
                    data["document_id"] == ticket["document_id"]
                    and data["document"]["source_sha256"] == sample.sha256
                )
                expected_exports[jid] = (
                    Path(sample.input_ref).name,
                    data["document_id"],
                    data["revision"],
                    _field_values(data),
                )
                fields = {f.get("path") or f["name"]: f for f in data["fields"]}
                verified = {}
                for path, field in fields.items():
                    name = quote(field["name"], safe="")
                    detail = client.get(
                        f"/api/v1/documents/{ticket['document_id']}/fields/{name}/evidence",
                        params={"revision": data["revision"]},
                    )
                    detail.raise_for_status()
                    evidence = detail.json()
                    assert (evidence["document_id"], evidence["revision"], evidence["value"]) == (
                        ticket["document_id"],
                        data["revision"],
                        field.get("normalized"),
                    )
                    verified[path] = evidence["evidence"]
                truth = json.loads((ds / sample.gt_ref).read_text())
                truth_values = _truth(sample, truth)
                pages_by_index = {p["page_index"]: p for p in data["document"]["pages"]}
                cer = score_transcript(sample.sample_id, truth, data)
                page_scores = [
                    {
                        "page": page["page_index"] + 1,
                        "reference_chars": item.n,
                        "substitutions": item.substitutions,
                        "deletions": item.deletions,
                        "insertions": item.insertions,
                    }
                    for page, item in zip(truth["pages"], cer.items, strict=True)
                ]
                reference_chars += sum(item.n for item in cer.scored)
                character_errors += sum(item.errors for item in cer.scored)
                score = score_fields(
                    sample.sample_id,
                    truth_values,
                    {k: f.get("normalized") for k, f in fields.items()},
                    SPECS[sample.doc_type],
                    {k: bool(refs) and all(ref["verified"] for ref in refs) for k, refs in verified.items()},
                )
                missing_reviews = {}
                missing = {o.path for o in score.outcomes if o.critical and o.status == "missing"}
                if missing:
                    listed = client.get(
                        "/api/v1/jobs",
                        params={
                            "job_id": jid,
                            "pending_review_only": "true",
                            "include_review_counts": "true",
                        },
                    )
                    listed.raise_for_status()
                    (listed_job,) = listed.json()["jobs"]
                    assert listed_job["job_id"] == jid and listed_job["pending_reviews"] > 0
                    cursor = None
                    for _ in range((listed_job["pending_reviews"] + 99) // 100):
                        params = {"job_id": jid, "status": "pending"}
                        if cursor:
                            params["cursor"] = cursor
                        pending = client.get("/api/v1/reviews", params=params)
                        pending.raise_for_status()
                        for item in pending.json()["reviews"]:
                            target = (item.get("target") or "").removeprefix("field:")
                            if target in missing:
                                missing_reviews[target] = item["reason_codes"]
                        cursor = pending.json()["next_cursor"]
                        if not cursor:
                            break
                    assert missing == set(missing_reviews)
                aggregate.add(score)
                files.append(
                    {
                        "sample": sample.sample_id,
                        "initial_job_progress": {"queued": before[ticket["job_id"]], "settled": completed},
                        "missing_critical_reviews": missing_reviews,
                        "template": sample.doc_type,
                        "status": jobs[jid]["status"],
                        **({"rerun": replay} if replay else {}),
                        "pages": len(data["document"]["pages"]),
                        "source_digest_matched": True,
                        "ocr_pages": page_scores,
                        "critical": score.counts(critical_only=True),
                        "critical_fields": [
                            {
                                "path": o.path,
                                "status": o.status,
                                "strict_match": o.strict_match,
                                "cited_granularities": sorted(
                                    {r["granularity"] for r in verified.get(o.path, []) if r["verified"]}
                                ),
                                "location": _field_location(
                                    o.path,
                                    truth_values[o.path],
                                    truth,
                                    pages_by_index,
                                    verified.get(o.path, []),
                                ),
                                "evidence_refs": len(verified.get(o.path, [])),
                                "verified_refs": sum(ref["verified"] for ref in verified.get(o.path, [])),
                                "evidence_pages": sorted(
                                    {
                                        ref["page_number"]
                                        for ref in verified.get(o.path, [])
                                        if ref["verified"]
                                    }
                                ),
                                "reasons": fields.get(o.path, {}).get("reasons", []),
                            }
                            for o in score.outcomes
                            if o.critical
                        ],
                    }
                )
            if args.verify_batch_export:
                response = client.post(
                    "/api/v1/exports/batch", json={"job_ids": list(expected_exports), "format": "json"}
                )
                response.raise_for_status()
                digest = hashlib.sha256(response.content).hexdigest()
                assert response.headers["etag"].strip('"') == digest
                manifest = verify_zip(response.content)
                assert [item["job_id"] for item in manifest["files"]] == list(expected_exports)
                count = 0
                with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
                    for item in manifest["files"]:
                        name, doc, revision, values = expected_exports[item["job_id"]]
                        assert (item["source_filename"], item["document_id"], item["revision"]) == (
                            name,
                            doc,
                            revision,
                        )
                        payload = json.loads(archive.read(item["path"]))
                        assert _field_values(payload) == values
                        count += len(values)
                export_report = {
                    "batch_export": {
                        "files_verified": len(expected_exports),
                        "fields_verified": count,
                        "sha256": digest,
                    }
                }
        ctx.db.dispose()
        report = {
            "scope": (
                "frozen synthetic test split, CPU Tesseract, "
                f"languages={args.languages}, dpi={args.dpi}, native text disabled"
            ),
            **export_report,
            "dataset": header["manifest_sha256"],
            "seed": args.seed,
            "files": files,
            "ocr": {
                "metric": "strict_cer_codepoint_visible_gt",
                "errors": character_errors,
                "reference_chars": reference_chars,
                "micro_cer": character_errors / reference_chars if reference_chars else None,
            },
            "critical": aggregate.report(critical_only=True),
        }
    args.out.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
