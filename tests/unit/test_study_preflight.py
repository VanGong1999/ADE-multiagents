"""The local evaluation must not consume inputs with a broken engine setup."""

import sys
from pathlib import Path

import pytest
from tools import evaluate_ade_execution as study


@pytest.mark.parametrize("state", ["missing", "disabled", "incomplete"])
def test_stop_before_creating_outputs_or_inputs(
    state: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    folder = tmp_path / "private-model-dir"
    if state != "missing":
        folder.mkdir()
    if state == "disabled":
        (folder / "disabled").touch()
    out = tmp_path / "run"
    monkeypatch.setattr(sys, "argv", ["study", "--models", str(folder), "--out", str(out)])
    monkeypatch.setattr(study, "generate_invoice", lambda *_a, **_k: pytest.fail("input consumed"))
    with pytest.raises(SystemExit) as exc:
        study.main()
    assert exc.value.code == 2 and not out.exists()
    error = capsys.readouterr().err
    assert "E10 unavailable" in error and str(folder) not in error


def test_no_silent_single_engine_comparison(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(study, "MobileCPU", lambda _path: object())
    monkeypatch.setattr(study.TesseractCliProvider, "version", lambda _: None)
    with pytest.raises(RuntimeError, match="E09 unavailable"):
        study.preflight_readers(tmp_path)


def test_signing_metrics_exclude_sensitive_text_and_never_imply_a_verified_date() -> None:
    field = dict(
        name="sign_date",
        raw="do not copy",
        reasons=["DATE_ISOLATED_HEADING", "FIELD_CONFLICT"],
        alternatives=[{"raw": "private"}],
        evidence=[{"text": "private"}],
    )
    result = study.signing_summary({"fields": [field], "repair": {"date_bands": [{"digest": "private"}]}})
    assert result == dict(isolated=True, conflict=True, anchored=True, alternatives=1, regional_reads=1)
    assert not any(study.signing_summary({}).values())
