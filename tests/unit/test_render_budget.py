"""Inspection must supply a complete, unambiguous geometry for the render budget."""

import math
from pathlib import Path
from unittest.mock import patch

import pytest
from pydantic import ValidationError

from omniocr.agent_runtime.handoffs import InspectOut
from omniocr.intake.sandbox_worker import _fit_pdf_dpi

pytestmark = pytest.mark.unit


def test_pdf_dpi_matches_exhaustive_search() -> None:
    for width, height in [(595.28, 841.89), (600.1, 400.1), (21000, 15000), (1, 1200)]:
        for limit in [1, 60_000, 240_200, 1_000_000, 25_000_000]:
            expected = max(
                (
                    d
                    for d in range(36, 401)
                    if math.ceil(width * (d / 72)) * math.ceil(height * (d / 72)) <= limit
                ),
                default=None,
            )
            assert _fit_pdf_dpi(width, height, 400, limit) == expected


@pytest.mark.parametrize(
    "changes",
    [
        {"height_pt": None},
        {"height_pt": math.inf},
        {"height_px": 100},
        {"index": 1, "page_number": 2},
        {"width_pt": None, "height_pt": None, "width_px": 5, "height_px": 5},
    ],
)
def test_invalid_page_dimensions_or_index_are_rejected(changes: dict[str, object]) -> None:
    page = {"index": 0, "page_number": 1, "width_pt": 100, "height_pt": 100, "rotation": 0}
    record = {"pages": [page], "page_count": 1, "has_text_layer": False, "media_type": "application/pdf"}
    InspectOut.model_validate(record)
    with pytest.raises(ValidationError):
        InspectOut.model_validate({**record, "pages": [{**page, **changes}]})


def test_oversized_frame_skipped_before_working_view() -> None:
    import io

    from PIL import Image

    from omniocr.cv.decode import iter_frames

    data = io.BytesIO()
    Image.new("RGB", (30, 40)).save(data, format="PNG")
    oversized: list[int] = []
    with patch("omniocr.cv.decode._working_view", side_effect=AssertionError("unexpected allocation")):
        assert not list(iter_frames(data.getvalue(), max_frame_pixels=1199, oversized_indices=oversized))
    assert oversized == [0]


def test_plain_render_does_not_load_scan_recovery(tmp_path: Path) -> None:
    """Exercise the fresh interpreter used on macOS. No optional recovery models for plain pages."""
    import subprocess
    import sys

    from PIL import Image

    source = tmp_path / "input.png"
    rendered = tmp_path / "page.png"
    Image.new("RGB", (160, 120), "white").save(source)
    result = subprocess.run(
        [
            sys.executable,
            "-I",
            "-c",
            "import sys; from omniocr.intake.sandbox_worker import main; "
            "status = main(sys.argv[1:]); "
            "assert 'omniocr.domain.scan_recovery' not in sys.modules; sys.exit(status)",
            "render",
            str(source),
            "image/png",
            "0",
            "200",
            "25000000",
            str(rendered),
        ],
        cwd=tmp_path,
        capture_output=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    with Image.open(rendered) as page:
        assert page.size == (160, 120)


@pytest.mark.parametrize(
    ("option", "version"),
    [
        ("deskew", None),
        ("recover", 1),
        ("recover2", 2),
        ("recover3", 3),
        ("recover4", 4),
        ("recover5", 5),
        ("recover5_hidden_v1", 5),
    ],
)
@pytest.mark.parametrize("script", [False, True])
def test_render_recovery_dispatch(option: str, version: int | None, script: bool) -> None:
    from omniocr.intake import sandbox_worker

    args = ["render", "input", "application/pdf", "0", "200", "25000000", "output", "auto"]
    if script:
        args.append("print_script")
    with (
        patch.dict("os.environ"),
        patch("sys.addaudithook"),
        patch("cv2.setNumThreads"),
        patch.object(sandbox_worker, "render", return_value=0) as render,
    ):
        assert sandbox_worker.main([*args, option]) == 0
    render.assert_called_once_with(
        "input",
        "application/pdf",
        0,
        200,
        25000000,
        "output",
        0,
        True,
        script,
        True,
        version is not None,
        f"scan-recovery-v{version}" if version and version > 1 else None,
        option == "recover5_hidden_v1",
    )
