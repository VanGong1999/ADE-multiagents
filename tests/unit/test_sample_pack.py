import hashlib
import json
from zipfile import ZipFile

import pytest
from tools.build_sample_pack import check_results, write_pack


def test_pack_contains_only_listed_inputs_and_public_reports(tmp_path):
    target = tmp_path / "sample.zip"
    sample = tmp_path / "test.pdf"
    sample.write_bytes(b"synthetic")
    (tmp_path / "workspace.key").write_bytes(b"example")
    inputs = {"03-invoices/test.pdf": sample}
    write_pack(target, inputs, {})
    with ZipFile(target) as archive:
        assert set(archive.namelist()) == {*inputs, "checks.json", "manifest.json", "README.txt"}
        assert json.loads(archive.read("manifest.json")) == {
            "03-invoices/test.pdf": {"bytes": 9, "sha256": hashlib.sha256(b"synthetic").hexdigest()}
        }
    with pytest.raises(FileExistsError):
        write_pack(target, inputs, {})


@pytest.mark.parametrize("change", [{"grounded": 0}, {"extra": ["other"]}, {"total_mismatch": False}])
def test_incomplete_result_or_missing_contradiction_blocks_pack(change):
    row = dict(expected=1, grounded=1, unmatched=[], extra=[], total_mismatch=True)
    check_results("03-invoices", {"invoice-2.pdf": row})
    with pytest.raises(ValueError):
        check_results("03-invoices", {"invoice-2.pdf": row | change})


def test_only_intentional_partial_files_are_allowed():
    row = dict(status="partial", zip_verified=True)
    check_results("01-mixed", {"table.pdf": row, "multipage.tiff": row})
    with pytest.raises(ValueError):
        check_results("01-mixed", {"contract.bmp": row})
