"""FR-14.7: tile overlap and hybrid text layer dedupe without deleting genuine repetitions."""

from __future__ import annotations

from omniocr.grounding.dedupe import TextItem, dedupe


def it(i: str, text: str, x: float, y: float, w: float = 80, src: str = "tile_0") -> TextItem:
    return TextItem(i, 0, [(x, y), (x + w, y), (x + w, y + 14), (x, y + 14)], text, src)


def test_tile_overlap_duplicate_merged() -> None:
    a = it("a", "Contract", 1000, 200, src="tile_0")
    b = it("b", "Contract", 1001, 200.5, src="tile_1")
    r = dedupe([a, b])
    assert [k.item_id for k in r.kept] == ["a"] or [k.item_id for k in r.kept] == ["b"]
    assert r.merged and r.merged[0][2] == "tile_overlap"


def test_cut_word_at_tile_edge_merged_into_full_word() -> None:
    full = it("full", "Agreement", 990, 300, 100, "tile_0")
    cut = it("cut", "Agree", 990, 300, 55, "tile_1")
    r = dedupe([cut, full])
    assert [k.item_id for k in r.kept] == ["full"]


def test_genuine_repetition_same_source_kept() -> None:
    r = dedupe([it("a", "100.00", 100, 100), it("b", "100.00", 100, 100.2)])
    assert len(r.kept) == 2 and not r.merged


def test_same_text_different_position_kept_across_sources() -> None:
    r = dedupe([it("a", "Total", 100, 100, src="tile_0"), it("b", "Total", 100, 700, src="tile_1")])
    assert len(r.kept) == 2


def test_hybrid_layer_prefers_native_text_and_reports() -> None:
    ocr = it("ocr", "lnvoice", 50, 50, src="ocr")
    nat = it("nat", "Invoice", 50, 50, src="native_text_layer")
    r = dedupe([ocr, nat])
    assert [k.item_id for k in r.kept] == ["nat"] and r.merged == [("nat", "ocr", "hybrid_layer_duplicate")]


def test_same_place_conflicting_text_kept_as_conflict() -> None:
    nat = it("nat", "Amount 1,000", 50, 50, src="native_text_layer")
    ocr = it("ocr", "Payee Zhang", 50, 50, src="ocr")
    r = dedupe([nat, ocr])
    assert len(r.kept) == 2 and r.conflicts == [("nat", "ocr")]


def test_pages_are_separate() -> None:
    a = it("a", "Header", 10, 10, src="ocr")
    b = TextItem("b", 1, a.polygon, "Header", "native_text_layer")
    assert len(dedupe([a, b]).kept) == 2
