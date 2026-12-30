import json
from pathlib import Path

import httpx
import pytest

from omniocr.cli.models import install_mineru
from omniocr.engines.base import EngineError, EngineErrorCode, PageInput
from omniocr.engines.mineru4 import observations

PAGE = PageInput(Path("test.png"), 200, 400, 200, 4, "a" * 64, "auto")
BOX = [0.1, 0.25, 0.7, 0.75]


def encode(block: dict) -> bytes:
    return json.dumps({"page_idx": 0, "blocks": [block]}).encode()


def test_table_retains_cell_indices_without_inventing_locations() -> None:
    body = {"type": "table_body", "bbox": BOX, "content": "<table><tr><td>订金</td><td>100</td></tr></table>"}
    row = observations(encode({"type": "table", "content": [body]}), PAGE)
    assert [o.text for o in row] == ["订金\n100", "订金", "100"]
    assert row[0].polygon == [(20, 100), (140, 100), (140, 300), (20, 300)]
    assert row[2].parent_index == 0 and row[2].polygon is None
    assert row[2].cell_position == (0, 1, 1, 1)


@pytest.mark.parametrize(
    "bbox", [[0, 0, 1, 1.1], [0, 0, 0, 0], [False, 0, 1, 1], [0, 0, float("nan"), 1], None]
)
def test_bad_normalized_bounds_are_not_clipped(bbox: object) -> None:
    with pytest.raises(EngineError) as exc:
        observations(
            encode({"type": "text", "bbox": bbox, "content": [{"type": "text", "content": "test"}]}), PAGE
        )
    assert exc.value.code == EngineErrorCode.MALFORMED


def test_reject_active_markup_and_wrong_page() -> None:
    with pytest.raises(EngineError):
        observations(
            encode(
                {
                    "type": "table_body",
                    "bbox": BOX,
                    "content": "<table><tr><td><script>x</script></td></tr></table>",
                }
            ),
            PAGE,
        )
    with pytest.raises(EngineError):
        observations(b'{"page_idx":1,"blocks":[]}', PAGE)


def test_wrong_weights_are_not_installed(tmp_path: Path) -> None:
    with (
        httpx.Client(
            transport=httpx.MockTransport(lambda request: httpx.Response(200, content=b"wrong"))
        ) as client,
        pytest.raises(ValueError),
    ):
        install_mineru(tmp_path, client)
    assert not list(tmp_path.rglob("*.onnx"))


def test_same_size_asset_replacement_rejects_cached_verification(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from omniocr.engines import mineru4

    monkeypatch.setattr(mineru4, "FILES", {"asset": (4, "unused")})
    root = tmp_path / mineru4.REPOSITORY
    root.mkdir()
    (root / "asset").write_bytes(b"good")
    provider = mineru4.MinerU4.__new__(mineru4.MinerU4)
    provider.root = tmp_path
    provider._verified = provider._snapshot()
    provider._require_unchanged()
    (root / "other").write_bytes(b"fake")
    (root / "other").replace(root / "asset")
    with pytest.raises(ValueError, match="changed"):
        provider._require_unchanged()


def test_inline_thumbnail_is_data_only_at_start_of_cell() -> None:
    image = '<img src="data:image/jpeg;base64,YWJj"/>'
    body = {"type": "table_body", "bbox": BOX, "content": f"<table><tr><td>{image}名称:</td></tr></table>"}
    assert observations(encode(body), PAGE)[1].text == "名称:"
    for disallowed in ('<img src="https://example.invalid/"/>', "12" + image, '<img onload="alert(1)"/>'):
        with pytest.raises(EngineError):
            observations(
                encode({**body, "content": f"<table><tr><td>{disallowed}34</td></tr></table>"}), PAGE
            )


def test_layout_survives_reconciliation_without_copying_images_or_inventing_a_signer():
    from omniocr.domain.ir import validate_structure
    from omniocr.exports.projection import redact
    from omniocr.pipeline.runner import reconcile

    children = [
        {"type": "image_body", "image_base64": "private-thumbnail"},
        {"type": "image_caption", "bbox": BOX, "content": [{"type": "text", "content": "Figure 2"}]},
    ]
    blocks = [
        {"type": "image", "bbox": BOX, "sub_type": "seal", "content": children},
        {"type": "image", "bbox": BOX, "content": children},
    ]
    regions = []
    assert observations(json.dumps({"page_idx": 0, "blocks": blocks}).encode(), PAGE, regions=regions) == []
    assert [v.kind for v in regions] == ["stamp", "figure", "caption"]
    wire = [v.model_dump(mode="json") for v in regions]
    assert "private-thumbnail" not in json.dumps(wire)
    render = {
        "source_sha256": "a" * 64,
        "pages": [
            {
                "index": 0,
                "width_px": 200,
                "height_px": 400,
                "dpi": 200,
                "artifact_id": "page",
                "sha256": "b" * 64,
            }
        ],
    }
    info = {"engines": {"0": {"E01": {"status": "ok", "visual_regions": wire}}}}
    rev = reconcile("doc", render, info, [], ["E01"])
    assert validate_structure(rev) == [] and not rev.text
    stamp, figure, caption = rev.pages[0].atoms
    assert caption.parent_id == figure.atom_id and caption.text == "Figure 2"
    assert not stamp.text and stamp.polygon[0] == (20, 100)
    hidden, _ = redact({"document": rev.model_dump(mode="json")}, frozenset({"stamp"}))
    page = hidden["document"]["pages"][0]
    assert page["render_artifact_id"] is None and [a["kind"] for a in page["atoms"]] == ["figure", "caption"]


def test_visual_attempt_uses_the_closed_recognition_port():
    from pydantic import ValidationError

    from omniocr.agent_runtime.handoffs import EngineAttempt

    layout = {"kind": "stamp", "box": [1, 2, 3, 4]}
    attempt = dict(engine="E01", status="ok", visual_regions=[layout])
    wire = EngineAttempt.model_validate(attempt).model_dump(mode="json")
    assert wire["visual_regions"][0]["box"] == [1, 2, 3, 4]
    for bad in [
        dict(layout, image_base64="private"),
        dict(layout, kind="signer"),
        dict(layout, text="invented"),
        dict(layout, box=[4, 2, 3, 4]),
    ]:
        with pytest.raises(ValidationError):
            EngineAttempt.model_validate(dict(attempt, visual_regions=[bad]))


def test_inline_thumbnails_after_or_between_labels_preserve_table_and_following_text():
    image = '<img src="data:image/jpeg;base64,YWJj"/>'
    html = f'<table><tr><td>甲方{image}</td><td colspan="2">经办人   {image}签章</td></tr></table>'
    body = {"type": "table_body", "bbox": BOX, "content": html}
    tail = {"type": "text", "bbox": BOX, "content": [{"type": "text", "content": "附件"}]}
    raw = json.dumps({"page_idx": 0, "blocks": [body, tail]}).encode()
    rows = observations(raw, PAGE)
    assert [r.text for r in rows] == ["甲方\n经办人   \ufffc签章", "甲方", "经办人   \ufffc签章", "附件"]
    assert rows[2].cell_position == (0, 1, 1, 2)
    for unsafe in (
        "一" + image + "二",
        "&#49;" + image + "2",
        '姓名<img src="file:///local"/>',
        "姓名" + image + "<script/>",
    ):
        with pytest.raises(EngineError):
            observations(encode({**body, "content": f"<table><tr><td>{unsafe}</td></tr></table>"}), PAGE)


def test_seal_reading_is_searchable_only_as_visual_evidence():
    from omniocr.agent_runtime.handoffs import EngineAttempt
    from omniocr.domain.ir import validate_structure
    from omniocr.domain.transcript import plain_units
    from omniocr.exports.projection import redact
    from omniocr.pipeline.runner import reconcile

    reading = "识别样章\n测试专用"
    body = {"type": "image_body", "bbox": BOX, "content": reading, "image_base64": "thumbnail"}
    block = {"type": "image", "sub_type": "seal", "bbox": BOX, "content": [body]}
    regions = []
    assert observations(encode(block), PAGE, regions=regions) == []
    attempt = EngineAttempt(engine="E01", status="ok", visual_regions=regions)
    wire = attempt.model_dump(mode="json")
    assert "thumbnail" not in json.dumps(wire)
    render = dict(
        source_sha256="a" * 64,
        pages=[dict(index=0, width_px=200, height_px=400, dpi=200, artifact_id="page", sha256="b" * 64)],
    )
    rev = reconcile("doc", render, {"engines": {"0": {"E01": wire}}}, [], ["E01"])
    assert not validate_structure(rev) and not rev.text and not rev.candidates
    [stamp] = rev.pages[0].atoms
    assert stamp.kind == "stamp" and stamp.text == reading and stamp.text_span is None
    assert stamp.attributes["seal_ocr"] is True
    doc = rev.model_dump(mode="json")
    assert not plain_units(doc["pages"][0]["atoms"])
    hidden, _ = redact({"document": doc}, frozenset({"stamp"}))
    assert reading.splitlines()[0] not in json.dumps(hidden, ensure_ascii=False)


@pytest.mark.parametrize(
    "value", ["", "  ", "a" * 513, "<img>", "data:image/png;base64,abc", "x\x00y", ["text"]]
)
def test_seal_skips_unusable_body_but_keeps_region(value):
    body = dict(type="image_body", bbox=BOX, content=value)
    regions = []
    observations(encode(dict(type="image", sub_type="seal", bbox=BOX, content=[body])), PAGE, regions=regions)
    assert len(regions) == 1 and not regions[0].seal_ocr


def test_seal_does_not_borrow_other_regions_or_figure_descriptions():
    body = dict(type="image_body", bbox=BOX, content="测试专用")
    for children in [[body, body], [dict(body, bbox=[0, 0, 1, 1])], [dict(body, type="image_caption")]]:
        regions = []
        observations(
            encode(dict(type="image", sub_type="seal", bbox=BOX, content=children)), PAGE, regions=regions
        )
        assert not regions[0].seal_ocr
    regions = []
    observations(encode(dict(type="image", bbox=BOX, content=[body])), PAGE, regions=regions)
    assert not regions[0].seal_ocr


def test_chart_only_page_retains_distinct_captions_without_inventing_data_points():
    from omniocr.domain.ir import validate_structure
    from omniocr.pipeline.runner import reconcile

    def chart(top, label):
        box = [0.1, top, 0.9, top + 0.25]
        body = dict(
            type="chart_body", bbox=box, image_base64="discard-this", content="generated description 42"
        )
        caption = dict(
            type="chart_caption",
            bbox=[0.1, top + 0.26, 0.9, top + 0.31],
            content=[dict(type="text", content=label)],
        )
        return dict(type="chart", bbox=box, content=[body, caption])

    blocks = [chart(0.1, "Figure 1. Sales"), chart(0.5, "Figure 10. Sales")]
    regions = []
    assert observations(json.dumps(dict(page_idx=0, blocks=blocks)).encode(), PAGE, regions=regions) == []
    assert [v.kind for v in regions] == ["figure", "caption", "figure", "caption"]
    assert [v.parent for v in regions] == [None, 0, None, 2]
    wire = [v.model_dump(mode="json") for v in regions]
    assert "discard-this" not in json.dumps(wire) and "generated description" not in json.dumps(wire)
    render = dict(
        source_sha256="a" * 64,
        pages=[dict(index=0, width_px=200, height_px=400, dpi=200, artifact_id="page", sha256="b" * 64)],
    )
    rev = reconcile(
        "doc", render, {"engines": {"0": {"E01": {"status": "ok", "visual_regions": wire}}}}, [], ["E01"]
    )
    assert not validate_structure(rev) and not rev.text and not rev.candidates
    first, c1, second, c2 = rev.pages[0].atoms
    assert first.attributes["chart"] is True and second.attributes["chart"] is True
    assert c1.parent_id == first.atom_id and c2.parent_id == second.atom_id
    assert c1.text == "Figure 1. Sales" and c2.text == "Figure 10. Sales"
    assert c1.polygon != first.polygon and second.polygon != first.polygon


def test_chart_body_never_supplies_caption_or_stamp():
    regions = []
    block = dict(
        type="chart",
        bbox=BOX,
        sub_type="seal",
        content=[
            dict(type="image_caption", bbox=BOX, content=[dict(type="text", content="unrelated")]),
            dict(type="chart_caption", bbox=BOX, content=[dict(type="equation", content="123")]),
        ],
    )
    assert observations(encode(block), PAGE, regions=regions) == []
    assert len(regions) == 1 and regions[0].kind == "figure" and regions[0].is_chart and not regions[0].text
