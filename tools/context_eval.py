"""FR-37.6 context policy experiment: fixed corpus, identical budget, paired by target.

Runs the normal intake -> runner path offline (mock profile, fixture OCR, rules extractor) on synthetic
purchase contracts of 1, 2 and 6 pages, then replays one "verify field F" request per extracted field
through the production assembly/retrieval code under four policies with the same budget:

* ``full_window`` - every line of the document (and the evidence atoms) as optional context with no
  knowledge of which group matters; what does not fit is pointered or omitted and counted;
* ``minimal`` - only the field's own evidence group, required and atomic;
* ``minimal_jit`` - the group plus bounded just-in-time retrieval (field evidence, one adjacent line,
  limit 8) over the pinned revision;
* ``scoped_jit`` - the same retrieval with the task's page scope set to the last page; on multi-page
  documents the field evidence lies outside that scope and must be denied, never materialized.

Every policy runs under two budgets: the default application window (8K provider/profile cap minus the
2K completion reserve and a safety margin) and a tight 1K window that forces pointers and omissions.

Reported per policy: actual input tokens (UTF-8 upper bound), request bytes, images, required-group
missing rate, evidence recall (the materialized input contains the printed truth value), citations of
unmaterialized atoms, permission denials, out-of-scope leaks (must be 0), deterministic replay (assembling
twice gives the same wire digest) and assembly CPU time. A compaction study offloads tool outputs to
pointers at half the working-set size and rehydrates them: decision inputs must equal the uncompacted run;
revoked material must be reported missing, never reconstructed. Prompts are not stored: a request is
re-assembled from refs and digests, and a request whose material was deleted is marked not exactly
reproducible. No model is called, so fees and review time are NOT_RUN; this is deterministic fixture
replay, not a claim that a live model returns the same output. Reports hold counts only, no document text.

    python tools/context_eval.py [--docs 9] [--out PATH]
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import re
import shutil
import statistics
import sys
import tempfile
import time
from collections import Counter
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "src"))

from sqlalchemy import select  # noqa: E402

from omniocr.agent_runtime.assembly import (  # noqa: E402
    ESTIMATOR_VERSION,
    Budget,
    EvidenceItem,
    ObservationReceipt,
    WorkEntry,
    assemble,
    check_citations,
    compact,
    effective_window,
    rehydrate,
)
from omniocr.agent_runtime.context import ContextViolation  # noqa: E402
from omniocr.agent_runtime.retrieve import EvidenceQuery, retrieve  # noqa: E402
from omniocr.app_context import build_context  # noqa: E402
from omniocr.data_factory.synth import generate  # noqa: E402
from omniocr.evaluation.experiments import run_manifest  # noqa: E402
from omniocr.identity.service import IdentityService  # noqa: E402
from omniocr.storage.models import RevisionRow  # noqa: E402

POLICIES = ("full_window", "minimal", "minimal_jit", "scoped_jit")
PAGES = (1, 2, 6)
TRUTH_KEY = {"sign_date": "date"}
PROVIDER_WINDOW, PROFILE_CAP, OUTPUT_RESERVE, SAFETY = 8192, 8192, 2048, 256
BUDGETS = {
    "default": Budget(effective_window(PROVIDER_WINDOW, PROFILE_CAP, 10**9, OUTPUT_RESERVE, SAFETY)),
    "tight": Budget(1024),
}
JIT_LIMIT = 8
COMPACTION_KEYS = (
    "sessions",
    "working_set_bytes",
    "kept_bytes",
    "offloaded",
    "protected_offloaded",
    "rehydrate_missing",
    "decision_input_mismatch",
    "revoked_probes",
    "revoked_reported",
    "changed_reported",
    "revoked_expected",
)
REPLAY_KEYS = (
    "reproduced",
    "digest_mismatch",
    "not_exactly_reproducible",
    "deleted_reproduced",
    "deleted_digest_mismatch",
    "deleted_not_exactly_reproducible",
)
NOT_RUN = {
    "fees / provider latency": "no model is called; assembly cost only",
    "human review seconds": "needs reviewers and a blind protocol",
    "live-model output equality": "fixture replay is deterministic; a live model is not claimed to be",
    "cache hit study": "no provider prefix cache exists offline; the internal cache key is unit-tested",
}


def _printed(v: Any) -> set[str]:
    s = str(v)
    out = {s}
    if re.fullmatch(r"-?\d+\.\d{2}", s):
        out.add(f"{Decimal(s):,.2f}")
    m = re.fullmatch(r"(\d{4})-(\d{2})-(\d{2})", s)
    if m:
        out |= {f"{m[1]}年{m[2]}月{m[3]}日", f"{m[1]}年{int(m[2])}月{int(m[3])}日"}
    return out


def _item(a: dict[str, Any], rev: int, **kw: Any) -> EvidenceItem:
    return EvidenceItem(a["atom_id"], f"atom:{a['atom_id']}@rev{rev}", a.get("text") or "", **kw)


def _control(name: str) -> list[tuple[str, str]]:
    return [("system", "Verify one field against the cited evidence."), ("task", f"field:{name}")]


def items_for(
    policy: str, bundle: dict[str, Any], name: str
) -> tuple[list[EvidenceItem], Counter[str], set[int] | None]:
    doc = bundle["document"]
    rev = int(doc["revision"])
    atoms = {a["atom_id"]: a for p in doc["pages"] for a in p["atoms"]}
    field = next(f for f in bundle["fields"] if f["name"] == name)
    ev = sorted({e["atom_id"] for e in field.get("evidence", []) if e["atom_id"] in atoms})
    group = [_item(atoms[a], rev, group=f"field:{name}", tier="relation", required=True) for a in ev]
    notes: Counter[str] = Counter()
    if policy == "full_window":
        keep = [a for a in atoms.values() if a["kind"] == "line" or a["atom_id"] in ev]
        return [_item(a, rev, tier="structural") for a in keep], notes, None
    if policy == "minimal":
        return group, notes, None
    allowed = {max(int(p["page_index"]) for p in doc["pages"])} if policy == "scoped_jit" else None
    q = EvidenceQuery(fields=[name], required=ev, adjacent=1, limit=JIT_LIMIT)
    r = retrieve(bundle, q, allowed_pages=allowed)
    notes["permission_denials"] += sum(1 for why in r.coverage["missing"].values() if why == "OUT_OF_SCOPE")
    notes["retrieval_truncated"] += int(r.truncated)
    found = {h.atom_id for h in r.hits}
    if policy == "scoped_jit":
        group = [g for g in group if g.item_id in found]
    extra = [_item(atoms[h.atom_id], rev, tier="nearby") for h in r.hits if h.atom_id not in ev]
    return group + extra, notes, allowed


def measure_target(
    policy: str, bundle: dict[str, Any], name: str, truth: Any, budget: Budget
) -> dict[str, Any]:
    atoms = {a["atom_id"]: a for p in bundle["document"]["pages"] for a in p["atoms"]}
    field = next(f for f in bundle["fields"] if f["name"] == name)
    cited = sorted({e["atom_id"] for e in field.get("evidence", [])})
    t0 = time.process_time()
    items, notes, allowed = items_for(policy, bundle, name)
    try:
        asm = assemble(f"verify:{name}", _control(name), items, budget)
    except ContextViolation as exc:
        return {"error": exc.code, **notes}
    seconds = time.process_time() - t0
    again = assemble(f"verify:{name}", _control(name), items_for(policy, bundle, name)[0], budget)
    got = {e.item_id for e in asm.materialized}
    receipt = ObservationReceipt("inv", 1, tuple(sorted(got)), asm.wire_digest, "t", "w", "response_recorded")
    text = "\n".join(e.text for e in asm.materialized)
    required = {e.item_id for e in items if e.required}
    return {
        **asm.usage(),
        **notes,
        "seconds": seconds,
        "group_missing": int(bool(cited) and not set(cited) <= got),
        "required_missing": len(required - got),
        "evidence_hit": None if truth is None else int(any(v in text for v in _printed(truth))),
        "citation_errors": len(check_citations(receipt, cited, 1)),
        "leaks": sum(1 for i in got if allowed is not None and int(atoms[i]["page_index"]) not in allowed),
        "pointers": len(asm.pointers),
        "omitted": len(asm.omitted),
        "nondeterministic": int(again.wire_digest != asm.wire_digest),
        "wire_digest": asm.wire_digest,
        "refs": sorted(got),
    }


def compaction_study(bundle: dict[str, Any]) -> Counter[str]:
    """One verification session over every field: protected evidence plus offloadable tool outputs."""
    doc = bundle["document"]
    atoms = {a["atom_id"]: a for p in doc["pages"] for a in p["atoms"]}
    store: dict[str, bytes] = {}
    entries: list[WorkEntry] = []
    for i, f in enumerate(bundle["fields"]):
        for e in f.get("evidence", []):
            data = (atoms.get(e["atom_id"], {}).get("text") or "").encode()
            ref = f"atom:{e['atom_id']}"
            store[ref] = data
            entries.append(
                WorkEntry(
                    f"ev:{f['name']}:{e['atom_id']}", "atom_evidence", ref, _sha(data), len(data), 2 * i
                )
            )
        r = retrieve(bundle, EvidenceQuery(fields=[f["name"]], adjacent=1, limit=JIT_LIMIT))
        data = json.dumps([h.to_json() for h in r.hits], ensure_ascii=False, sort_keys=True).encode()
        ref = f"tool:retrieve:{f['name']}"
        store[ref] = data
        entries.append(WorkEntry(f"tool:{f['name']}", "tool_output", ref, _sha(data), len(data), 2 * i + 1))
    out: Counter[str] = Counter()
    if not entries:
        return out
    full = {e.entry_id: store[e.ref] for e in entries}
    total = sum(e.size for e in entries)
    protected = sum(e.size for e in entries if e.kind == "atom_evidence")
    cp = compact(entries, max(protected, total // 2))
    restored, missing = rehydrate(cp, lambda ref: store[ref])
    inputs = {e.entry_id: store[e.ref] for e in cp.kept} | dict(restored)
    out["sessions"] += 1
    out["working_set_bytes"] += total
    out["kept_bytes"] += sum(e.size for e in cp.kept)
    out["offloaded"] += len(cp.pointers)
    out["protected_offloaded"] += sum(1 for e in cp.pointers if e.kind != "tool_output")
    out["rehydrate_missing"] += len(missing)
    out["decision_input_mismatch"] += int(inputs != full)
    if cp.pointers:
        gone = cp.pointers[0].ref
        changed = cp.pointers[-1].ref

        def revoked(ref: str) -> bytes:
            if ref == gone:
                raise LookupError(ref)
            return store[ref] + (b"!" if ref == changed and ref != gone else b"")

        _, miss = rehydrate(cp, revoked)
        reasons = Counter(why.split(":")[0] for _, why in miss)
        out["revoked_probes"] += 1
        out["revoked_reported"] += reasons["EVIDENCE_NO_LONGER_ACCESSIBLE"]
        out["changed_reported"] += reasons["EVIDENCE_DIGEST_MISMATCH"]
        out["revoked_expected"] += 1 + int(changed != gone)
    return out


def replay(bundle: dict[str, Any], recorded: dict[str, Any], name: str, policy: str) -> str:
    """Re-assemble from the pinned revision; a recorded ref that no longer resolves cannot be replayed."""
    atoms = {a["atom_id"] for p in bundle["document"]["pages"] for a in p["atoms"]}
    if any(r not in atoms for r in recorded["refs"]):
        return "not_exactly_reproducible"
    asm = assemble(f"verify:{name}", _control(name), items_for(policy, bundle, name)[0], BUDGETS["default"])
    return "reproduced" if asm.wire_digest == recorded["wire_digest"] else "digest_mismatch"


def _sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def _drop_atom(bundle: dict[str, Any], atom_id: str) -> dict[str, Any]:
    b: dict[str, Any] = json.loads(json.dumps(bundle))
    for p in b["document"]["pages"]:
        p["atoms"] = [a for a in p["atoms"] if a["atom_id"] != atom_id]
    return b


def summarize(rows: list[dict[str, Any]]) -> dict[str, Any]:
    ok = [r for r in rows if "error" not in r]
    hits = [r["evidence_hit"] for r in ok if r["evidence_hit"] is not None]
    tok = [r["tokens_upper_bound"] for r in ok]
    return {
        "targets": len(rows),
        "assembly_errors": dict(Counter(r["error"] for r in rows if "error" in r)),
        "input_tokens_upper_bound": {
            "sum": sum(tok),
            "p50": statistics.median(tok) if tok else None,
            "max": max(tok, default=None),
        },
        "request_bytes_sum": sum(r["request_bytes"] for r in ok),
        "images": sum(r["images"] for r in ok),
        "required_group_missing_rate": (sum(r["group_missing"] for r in ok) / len(ok)) if ok else None,
        "evidence_recall": (sum(hits) / len(hits)) if hits else None,
        "evidence_recall_n": len(hits),
        "citation_errors": sum(r["citation_errors"] for r in ok),
        "permission_denials": sum(r.get("permission_denials", 0) for r in rows),
        "out_of_scope_leaks": sum(r["leaks"] for r in ok),
        "pointers": sum(r["pointers"] for r in ok),
        "omitted": sum(r["omitted"] for r in ok),
        "nondeterministic_assemblies": sum(r["nondeterministic"] for r in ok),
        "assembly_cpu_seconds": round(sum(r["seconds"] for r in ok), 4),
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--docs", type=int, default=9)
    ap.add_argument("--out", type=Path, default=REPO / "docs/audit/evidence/phase-5/context-eval.json")
    args = ap.parse_args(argv)
    started = datetime.now(UTC).isoformat(timespec="seconds")
    tmp = Path(tempfile.mkdtemp(prefix="ctx-eval-"))
    try:
        ctx = build_context(tmp / "var", profile="mock")
        ids = IdentityService(ctx.db)
        admin = ids.authenticate(ids.bootstrap("ctx-eval").api_key)
        scope = ids.authenticate(ids.create_api_key(admin, ids.create_principal(admin, "op", {"operator"})))
        rows: dict[str, dict[str, list[dict[str, Any]]]] = {b: {p: [] for p in POLICIES} for b in BUDGETS}
        by_pages: dict[str, dict[int, list[dict[str, Any]]]] = {p: {} for p in POLICIES}
        compaction: Counter[str] = Counter()
        repro: Counter[str] = Counter()
        docs = 0
        for i in range(args.docs):
            pages = PAGES[i % len(PAGES)]
            doc = generate(9100 + i, pages=pages, injection=i % 3 == 2)
            (ctx.fixture_dir / f"{doc.sha256}.json").write_text(
                json.dumps(doc.ground_truth, ensure_ascii=False), encoding="utf-8"
            )
            res = ctx.intake.submit(
                scope,
                "c.pdf",
                io.BytesIO(doc.pdf),
                f"ctx-{i}",
                {"schema": {"template": "purchase_contract"}, "native_text": "off"},
            )
            ctx.runner().run_until_idle(max_steps=4000)
            with ctx.db.tenant_session(scope) as s:
                ir = s.execute(select(RevisionRow.ir).where(RevisionRow.job_id == res.job_id)).scalar()
            if ir is None:
                continue
            docs += 1
            truth = doc.ground_truth["fields"]
            for f in ir["fields"]:
                if not f.get("evidence"):
                    continue
                name = f["name"]
                value = truth.get(TRUTH_KEY.get(name, name))
                for b, budget in BUDGETS.items():
                    for p in POLICIES:
                        rows[b][p].append(measure_target(p, ir, name, value, budget))
                for p in POLICIES:
                    r = rows["default"][p][-1]
                    by_pages[p].setdefault(pages, []).append(r)
                    if p == "minimal_jit" and "refs" in r:
                        repro[replay(ir, r, name, p)] += 1
                        if r["refs"]:
                            repro["deleted_" + replay(_drop_atom(ir, r["refs"][0]), r, name, p)] += 1
            compaction += compaction_study(ir)
        report: dict[str, Any] = {
            "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
            "requirement": "FR-37.6",
            "scope": "mock",
            "dataset": {
                "ref": f"synthetic-purchase-contract@seed9100x{args.docs}",
                "pages_cycle": list(PAGES),
            },
            "documents": docs,
            "budgets": {b: {"input_window_tokens": v.window_tokens} for b, v in BUDGETS.items()},
            "default_budget": {
                "provider_window": PROVIDER_WINDOW,
                "profile_cap": PROFILE_CAP,
                "output_reserve": OUTPUT_RESERVE,
                "safety_margin": SAFETY,
                "input_window_tokens": BUDGETS["default"].window_tokens,
                "max_request_bytes": BUDGETS["default"].max_request_bytes,
                "token_estimator": ESTIMATOR_VERSION,
                "jit_limit": JIT_LIMIT,
            },
            "policies": {b: {p: summarize(rows[b][p]) for p in POLICIES} for b in BUDGETS},
            "by_pages": {
                p: {str(n): summarize(rs) for n, rs in sorted(by_pages[p].items())} for p in POLICIES
            },
            "compaction": {k: compaction[k] for k in COMPACTION_KEYS},
            "replay": {k: repro[k] for k in REPLAY_KEYS},
            "not_run": NOT_RUN,
            "run_manifest": run_manifest(
                REPO,
                command=["python", "tools/context_eval.py", *(argv if argv is not None else sys.argv[1:])],
                seed=9100,
                mock=True,
                dataset={"generator": "omniocr.data_factory.synth.generate", "docs": args.docs},
                fingerprints={"token_estimator": ESTIMATOR_VERSION},
                started_at=started,
            ),
        }
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        for b in BUDGETS:
            for p in POLICIES:
                m = report["policies"][b][p]
                keys = (
                    "evidence_recall",
                    "required_group_missing_rate",
                    "citation_errors",
                    "permission_denials",
                )
                more = ("out_of_scope_leaks", "pointers", "omitted", "nondeterministic_assemblies")
                print(b, p, m["input_tokens_upper_bound"]["sum"], {k: m[k] for k in keys + more})
        print(json.dumps({"compaction": report["compaction"], "replay": report["replay"]}))
        return 0
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
