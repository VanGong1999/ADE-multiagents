"""Release checks must reject incomplete evidence even when all observed lines ran."""

import json
from pathlib import Path

import pytest
from tools import coverage_gate as gate


def run(tmp_path: Path, counts: dict[str, tuple[int, int]]) -> int:
    report = tmp_path / "report.json"
    files = {
        path: {"summary": {"covered_lines": covered, "num_statements": total}}
        for path, (covered, total) in counts.items()
    }
    report.write_text(json.dumps({"files": files}))
    return gate.main([str(report)])


@pytest.fixture
def sources(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, tuple[int, int]]:
    monkeypatch.chdir(tmp_path)
    files = {}
    for name in (*gate.CORE, "api"):
        path = Path("src/omniocr") / name / "__init__.py"
        path.parent.mkdir(parents=True)
        path.touch()
        files[str(path)] = (90000, 100000)
    return files


def test_missing_evidence(tmp_path, sources):
    assert run(tmp_path, {}) != 0
    del sources["src/omniocr/domain/__init__.py"]
    assert run(tmp_path, sources) != 0
    sources["src/omniocr/domain/__init__.py"] = (10, 10)
    Path("src/omniocr/api/new.py").touch()
    assert run(tmp_path, sources) != 0


@pytest.mark.parametrize("invalid", [(11, 10), (-1, 10), (True, 1), (0, 0)])
def test_invalid_counts(tmp_path, sources, invalid):
    sources["src/omniocr/storage/__init__.py"] = invalid
    assert run(tmp_path, sources) != 0


def test_exact_thresholds(tmp_path, sources):
    sources["src/omniocr/api/__init__.py"] = (70000, 200000)
    assert run(tmp_path, sources) == 0
    sources["src/omniocr/api/__init__.py"] = (69999, 200000)
    assert run(tmp_path, sources) == 1
    sources["src/omniocr/api/__init__.py"] = (100000, 100000)
    sources["src/omniocr/storage/__init__.py"] = (89999, 100000)
    assert run(tmp_path, sources) == 1
