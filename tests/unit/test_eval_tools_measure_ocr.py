"""The OCR measurement tools submit synthetic PDFs that carry a readable text layer; every job they submit
must pin ``native_text: off`` or the reported CER/EM measures the text layer instead of the engine."""

import ast
from pathlib import Path

import pytest

TOOLS = Path(__file__).resolve().parents[2] / "tools"


def _submit_options(tree: ast.AST) -> list[ast.Dict]:
    out = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "submit":
            out += [a for a in node.args if isinstance(a, ast.Dict)]
    return out


@pytest.mark.parametrize("tool", ["phase4_eval.py", "phase5_eval.py", "internal_eval.py"])
def test_ocr_measurement_jobs_pin_native_text_off(tool: str) -> None:
    opts = _submit_options(ast.parse((TOOLS / tool).read_text(encoding="utf-8")))
    assert opts, f"{tool}: no intake.submit options found"
    for d in opts:
        pairs = {
            k.value: v.value
            for k, v in zip(d.keys, d.values, strict=True)
            if isinstance(k, ast.Constant) and isinstance(v, ast.Constant)
        }
        assert pairs.get("native_text") == "off", f"{tool}: submit options without native_text off"
