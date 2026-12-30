"""FR-37.2 assembly, FR-37.4 reversible compaction, FR-37.5 observation receipts and cache partitions."""

from __future__ import annotations

import hashlib

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from omniocr.agent_runtime.assembly import (
    Budget,
    EvidenceItem,
    ObservationReceipt,
    WorkEntry,
    assemble,
    check_citations,
    compact,
    effective_window,
    evidence_cache_key,
    receipt_from_invocation,
    rehydrate,
)
from omniocr.agent_runtime.context import ContextViolation
from omniocr.data_factory.synth import generate
from omniocr.intake.retention import delete_document
from omniocr.pipeline.invocations import InvocationLedger
from omniocr.storage.repo import Repo

pytestmark = pytest.mark.unit
CONTROL = [("role", "field verifier v1"), ("schema", '{"amount": "decimal"}')]


def _e(i: str, text: str = "x" * 10, **kw) -> EvidenceItem:  # type: ignore[no-untyped-def]
    return EvidenceItem(i, kw.pop("locator", f"atom:{i}@r1"), text, **kw)


def test_effective_window_reserves_output_and_margin() -> None:
    assert effective_window(128_000, 8_000, 50_000, 2_000, 500) == 5_500
    assert effective_window(4_000, 8_000, 1_000, 2_000, 500) == -1_500
    with pytest.raises(ContextViolation, match="BUDGET_EXHAUSTED"):
        Budget(effective_window(4_000, 8_000, 1_000, 2_000, 500))


def test_required_kept_optional_by_tier_then_pointer_then_omitted() -> None:
    items = [
        _e("label", "Total", required=True, group="amt"),
        _e("value", "-1,234.00 CNY", required=True, group="amt"),
        _e("prior", "y" * 40, tier="prior"),
        _e("near", "z" * 40, tier="nearby"),
        _e("rel", "w" * 40, tier="relation"),
        _e("dup", "Total", locator="atom:label@r1"),
    ]
    base = sum(len(t.encode()) for _, t in CONTROL)
    asm = assemble("field:amount", CONTROL, items, Budget(base + 18 + 40 + 40 + 20))
    got = [e.item_id for e in asm.materialized]
    assert got[:2] == ["label", "value"] and "rel" in got and "near" in got
    assert any(p[0] == "prior" for p in asm.pointers) or ("prior", "budget") in asm.omitted
    assert ("dup", "duplicate_locator:label") in asm.omitted
    value = next(e for e in asm.materialized if e.item_id == "value")
    assert value.text == "-1,234.00 CNY"  # never truncated: sign, separators and unit survive
    assert asm.usage()["tokens_upper_bound"] <= base + 118


def test_oversized_required_unit_is_an_error_not_a_silent_drop() -> None:
    with pytest.raises(ContextViolation, match="CONTEXT_REQUIRED_UNIT_TOO_LARGE"):
        assemble("table:t1", CONTROL, [_e("row", "r" * 5000, required=True)], Budget(1000))


def test_required_groups_shard_on_structural_boundaries() -> None:
    rows = [_e(f"r{i}", "c" * 300, required=True, group=f"rows{i // 2}", tier="structural") for i in range(6)]
    base = sum(len(t.encode()) for _, t in CONTROL)
    asm = assemble("table:t1", CONTROL, [*rows, _e("hint", tier="prior")], Budget(base + 700))
    assert asm.outcome == "sharded"
    assert asm.shards == [["r0", "r1"], ["r2", "r3"], ["r4", "r5"]]  # a row group is never split
    assert [e.item_id for e in asm.materialized] == ["r0", "r1"]
    assert ("hint", "sharded_required_only") in asm.omitted


def test_image_axis_is_enforced_separately() -> None:
    items = [_e("roi1", images=1, image_bytes=900, required=True), _e("roi2", images=1, image_bytes=900)]
    asm = assemble("field:sig", CONTROL, items, Budget(10_000, max_images=1, max_image_bytes=1000))
    assert [e.item_id for e in asm.materialized] == ["roi1"] and asm.usage()["images"] == 1
    with pytest.raises(ContextViolation):
        assemble("field:sig", CONTROL, items[:1], Budget(10_000, max_images=0))


_items = st.lists(
    st.builds(
        EvidenceItem,
        item_id=st.text("abcdefgh", min_size=1, max_size=3),
        locator=st.text("abcd", min_size=1, max_size=2),
        text=st.text(max_size=40),
        group=st.sampled_from([None, "g1", "g2"]),
        tier=st.sampled_from(["relation", "nearby", "structural", "prior"]),
        required=st.just(False),
    ),
    max_size=10,
    unique_by=lambda e: e.item_id,
)


@settings(max_examples=200, deadline=None)
@given(_items, st.randoms(use_true_random=False), st.integers(60, 400))
def test_assembly_is_order_independent_and_within_budget(items, rnd, window) -> None:  # type: ignore[no-untyped-def]
    shuffled = list(items)
    rnd.shuffle(shuffled)
    a, b = assemble("t", CONTROL, items, Budget(window)), assemble("t", CONTROL, shuffled, Budget(window))
    assert a.to_json() == b.to_json()
    assert a.usage()["tokens_upper_bound"] <= window


def test_receipt_citations_must_be_materialized_confirmed_and_same_attempt() -> None:
    r = ObservationReceipt("inv1", 2, ("ev_total",), "d" * 64, "t", "w", "response_recorded")
    assert check_citations(r, ["ev_total"], 2) == []
    assert check_citations(r, ["ev_total", "ev_currency_note"], 2) == [
        "CITATION_NOT_MATERIALIZED:ev_currency_note"
    ]
    assert "RECEIPT_FROM_OTHER_ATTEMPT" in check_citations(r, ["ev_total"], 3)
    pending = ObservationReceipt("inv1", 2, ("ev_total",), "d" * 64, "t", "w", "unknown_delivery")
    assert check_citations(pending, ["ev_total"], 2) == ["RECEIPT_NOT_CONFIRMED:unknown_delivery"]


def test_cache_key_partitions_on_every_component() -> None:
    parts = ["tenantA:ws1", "internal", "sha", "E01@1", "CV22x2", "pol1", "tool1"]
    k = evidence_cache_key(*parts)
    for i in range(len(parts)):
        changed = list(parts)
        changed[i] = changed[i] + "'"
        assert evidence_cache_key(*changed) != k
    with pytest.raises(ValueError):
        evidence_cache_key("", *parts[1:])


def _w(i: str, kind: str, size: int, seq: int, data: bytes = b"") -> WorkEntry:
    return WorkEntry(i, kind, f"art_{i}", hashlib.sha256(data).hexdigest(), size, seq)


def test_compaction_offloads_oldest_tool_output_and_never_protected() -> None:
    entries = [
        _w("src", "source", 100, 0),
        _w("t1", "tool_output", 300, 1),
        _w("t2", "tool_output", 300, 2),
        _w("null", "null_or_conflict", 50, 3),
        _w("rcpt", "receipt", 50, 4),
    ]
    cp = compact(entries, 520)
    assert [e.entry_id for e in cp.pointers] == ["t1"]
    assert {e.entry_id for e in cp.kept} == {"src", "t2", "null", "rcpt"}
    with pytest.raises(ContextViolation, match="TOO_LARGE"):
        compact(entries, 150)
    with pytest.raises(ValueError, match="unclassified"):
        compact([_w("x", "llm_summary", 1, 0)], 10)


def test_rehydrate_reports_changed_or_inaccessible_material() -> None:
    cp = compact(
        [
            _w("a", "tool_output", 10, 0, b"A"),
            _w("b", "tool_output", 10, 1, b"B"),
            _w("c", "tool_output", 10, 2),
        ],
        0,
    )
    store = {"art_a": b"A", "art_b": b"changed"}

    def resolve(ref: str) -> bytes:
        if ref not in store:
            raise PermissionError(ref)
        return store[ref]

    restored, missing = rehydrate(cp, resolve)
    assert restored == [("a", b"A")]
    assert missing == [
        ("b", "EVIDENCE_DIGEST_MISMATCH"),
        ("c", "EVIDENCE_NO_LONGER_ACCESSIBLE:PermissionError"),
    ]


@pytest.mark.integration
def test_ledger_rows_are_receipts_and_tombstones_block_rehydration(app) -> None:  # type: ignore[no-untyped-def]
    res = app.submit(generate(5), "k")
    app.ctx.runner().run_until_idle()
    rows = InvocationLedger(app.ctx.db).rows(app.a.scope, res.job_id)
    ok = [r for r in rows if r.state == "succeeded"]
    assert ok
    receipt = receipt_from_invocation(ok[0])
    assert receipt.state == "response_recorded" and len(receipt.wire_digest) == 64
    assert receipt.workspace_id == app.a.scope.workspace_id
    render_id = receipt.materialized_ids[0]
    assert check_citations(receipt, [render_id], ok[0].attempt) == []
    assert check_citations(receipt, ["art_never_sent"], ok[0].attempt) == [
        "CITATION_NOT_MATERIALIZED:art_never_sent"
    ]

    with app.ctx.db.tenant_session(app.a.scope) as s:
        art, data = app.ctx.store.read(Repo(s, app.a.scope), ok[0].result_artifact_id, include_hidden=True)
    cp = compact([WorkEntry("eng", "tool_output", art.id, hashlib.sha256(data).hexdigest(), 10, 0)], 0)

    def resolve(ref: str) -> bytes:
        with app.ctx.db.tenant_session(app.a.scope) as s:
            return app.ctx.store.read(Repo(s, app.a.scope), ref, include_hidden=True)[1]

    assert rehydrate(cp, resolve)[0] == [("eng", data)]
    delete_document(app.ctx.db, app.a.scope, res.document_id)
    restored, missing = rehydrate(cp, resolve)
    assert restored == [] and missing[0][1].startswith("EVIDENCE_NO_LONGER_ACCESSIBLE")


def test_request_bytes_include_json_escaping_utf8_and_controls() -> None:
    item = _e("value", '"\\\n' * 180, required=True, locator="金额" * 12)
    exact = assemble("t", CONTROL, [item], Budget(9000)).usage()["request_bytes"]
    with pytest.raises(ContextViolation, match="REQUIRED_UNIT_TOO_LARGE"):
        assemble("t", CONTROL, [item], Budget(9000, max_request_bytes=exact - 1))
    fit = assemble("t", CONTROL, [item], Budget(9000, max_request_bytes=exact))
    assert fit.usage()["request_bytes"] == exact and fit.outcome == "ok"
    with pytest.raises(ContextViolation, match="BUDGET_EXHAUSTED"):
        assemble("t", CONTROL, [], Budget(9000, max_request_bytes=3))
    optional = assemble("t", CONTROL, [_e("x", item.text)], Budget(9000, max_request_bytes=exact - 100))
    assert not optional.materialized and optional.usage()["request_bytes"] <= exact - 100
