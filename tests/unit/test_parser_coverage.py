"""Only the supplemental isolated parser receives coverage instrumentation."""

import sys
from unittest.mock import patch

import pytest
from tools.measure_parser_coverage import WORKER, _MeasuredProcess


@pytest.mark.parametrize("entry", ["Popen", "run"])
def test_parser_coverage_keeps_isolation_and_execution_options(tmp_path, entry):
    launcher = _MeasuredProcess(tmp_path)
    options = dict(cwd=str(tmp_path), env={"LANG": "C"}, preexec_fn=object())
    command = [sys.executable, "-I", "-m", WORKER, "inspect", "sample.pdf", "pdf"]
    with patch("subprocess." + entry) as call:
        getattr(launcher, entry)(command, **options)
        args = call.call_args.args[0]
        assert args[:5] == [sys.executable, "-I", "-m", "coverage", "run"]
        assert args[-5:] == command[2:]
        assert "--include=*/omniocr/intake/sandbox_worker.py,*/omniocr/intake/pdf_text.py" in args
        assert "--data-file=" + str(tmp_path / ".coverage") in args
        assert call.call_args.kwargs == options
        other = [sys.executable, "-I", "-m", "omniocr.intake.zygote"]
        getattr(launcher, entry)(other, **options)
        call.assert_called_with(other, **options)


@pytest.mark.parametrize("extra", ["unrelated.py", "pdf_text.py"])
def test_child_requires_worker_and_rejects_unrelated_modules(tmp_path, extra):
    from pathlib import Path

    import coverage
    from tools.measure_parser_coverage import merge, sandbox

    folder = tmp_path / "workers"
    folder.mkdir()
    worker = Path(sandbox.__file__).with_name("sandbox_worker.py").resolve()
    parent = coverage.CoverageData(basename=str(tmp_path / ".parent"))
    parent.add_lines({str(worker): {1}, str(worker.with_name("pdf_text.py")): {1}})
    parent.write()
    child = coverage.CoverageData(basename=str(folder / ".coverage.one"))
    lines = {str(worker.with_name(extra)): {1}}
    if extra == "unrelated.py":
        lines[str(worker)] = {1}
    child.add_lines(lines)
    child.write()
    with pytest.raises(ValueError, match="parser only"):
        merge(tmp_path / ".parent", folder, tmp_path)
