"""FR-17.4 same-label ambiguity: buyer and seller both print "名称". The value belongs to the party whose
section cue (购买方 / 销售方) precedes it; without any cue the role is ambiguous and nothing is published."""

from __future__ import annotations

from tests.unit.extraction_helpers import Builder, page_artifacts

from omniocr.domain.ids import TenantScope
from omniocr.extraction.engine import ExtractionEngine
from omniocr.extraction.grounding import GroundingContext, ground
from omniocr.extraction.parse import Proposal
from omniocr.extraction.providers import ProposeEnv, RulesProvider
from omniocr.schema.compat import diff
from omniocr.schema.compiler import compile_schema
from omniocr.schema.templates import TEMPLATES

ENV = ProposeEnv(TenantScope("ten_x", "ws_x", "pr_x", frozenset({"operator"})), lambda b: "art_ctx")
INVOICE = compile_schema(TEMPLATES["vat_invoice"])
BUYER, SELLER = "甲方科技有限公司", "乙方贸易有限公司"


def _prop(path: str, value: str, atoms: tuple[str, ...]) -> Proposal:
    return Proposal("t", 0, path, path, None, value, atoms, None)


def _names(lines: list[str]) -> dict[str, dict[str, object]]:
    rev = Builder([lines]).build()
    out = ExtractionEngine(INVOICE, [RulesProvider()]).run(rev, page_artifacts(rev), ENV)
    return {f["path"]: f for f in out.fields if f["path"] in ("buyer_name", "seller_name")}


def test_section_cues_assign_the_shared_label_to_its_party() -> None:
    for lines in (
        [f"购买方信息 名称：{BUYER}", f"销售方信息 名称：{SELLER}"],
        [f"购买方 名称：{BUYER} 销售方 名称：{SELLER}"],
        ["购买方", f"名称：{BUYER}", "销售方", f"名称：{SELLER}"],
    ):
        got = _names(lines)
        assert got["buyer_name"]["normalized"] == BUYER, (lines, got["buyer_name"]["reasons"])
        assert got["seller_name"]["normalized"] == SELLER, (lines, got["seller_name"]["reasons"])


def test_citing_the_other_party_is_a_role_mismatch() -> None:
    rev = Builder([[f"购买方信息 名称：{BUYER}", f"销售方信息 名称：{SELLER}"]]).build()
    g = GroundingContext.build(rev, page_artifacts(rev), INVOICE)
    f = INVOICE.by_path()
    assert ground(_prop("buyer_name", BUYER, ("p0-l0",)), f["buyer_name"], g).supported
    stolen = ground(_prop("seller_name", BUYER, ("p0-l0",)), f["seller_name"], g)
    assert not stolen.supported and any(r.startswith("ROLE_MISMATCH") for r in stolen.reasons)


def test_shared_label_without_any_cue_is_ambiguous_and_unpublished() -> None:
    got = _names([f"名称：{BUYER}", f"名称：{SELLER}"])
    for path in ("buyer_name", "seller_name"):
        assert got[path]["normalized"] is None, (path, got[path])
        assert got[path]["disposition"] != "provisional"
    rev = Builder([[f"名称：{BUYER}"]]).build()
    g = GroundingContext.build(rev, page_artifacts(rev), INVOICE)
    amb = ground(_prop("buyer_name", BUYER, ("p0-l0",)), INVOICE.by_path()["buyer_name"], g)
    assert not amb.supported and any(r.startswith("ROLE_AMBIGUOUS") for r in amb.reasons)


def test_full_party_labels_need_no_context() -> None:
    got = _names([f"购买方名称：{BUYER}", f"销售方名称：{SELLER}"])
    assert (got["buyer_name"]["normalized"], got["seller_name"]["normalized"]) == (BUYER, SELLER)


def test_context_change_is_reported_by_the_semantic_diff() -> None:
    import copy

    edited = copy.deepcopy(TEMPLATES["vat_invoice"])
    edited["properties"]["buyer_name"]["x-omniocr"]["context"] = ["购方"]
    changes = diff(INVOICE, compile_schema(edited)).changes
    assert any(c.path == "buyer_name" and c.kind == "context_changed" for c in changes)
