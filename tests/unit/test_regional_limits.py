"""Regional dispatch must distinguish malformed or oversized crops and resource guards."""

from dataclasses import replace

import pytest
from pydantic import ValidationError
from tests.unit.test_glm_page_scope import setup_scope

from omniocr.agent_runtime.handoffs import SigningBand
from omniocr.domain.regional import context_margin
from omniocr.engines.contract_glm import ContractGLM
from omniocr.engines.glm import MAX_BYTES


@pytest.mark.parametrize(
    ("width", "height", "result"),
    [(2500, 130, 510), (3200, 50, 450), (4000, 180, 220), (10000, 170, None), (0, 10, None), (2244, 50, 530)],
)
def test_wide_page_retains_anchor(width, height, result):
    assert context_margin(width, height, 300) == result


@pytest.mark.parametrize(
    ("width", "height", "size", "memory", "reason"),
    [
        (4000, 401, 14000, True, "region_size"),
        (2400, 641, 512, True, "region_size"),
        (2400, 530, MAX_BYTES + 1, True, "region_size"),
        (2400, 530, 35000, False, "region_memory"),
        (4000, 400, MAX_BYTES, True, None),
    ],
)
def test_no_reservation_on_preflight(tmp_path, monkeypatch, width, height, size, memory, reason):
    glm, page = setup_scope(tmp_path)
    glm.path.write_text(glm.grant.model_copy(update={"date_bands": True}).model_dump_json())
    provider = ContractGLM(glm.folder)
    raster = provider.grant.pages[page.source_sha256]["1"]
    page = replace(
        page, width_px=width, height_px=height, roi=(0, 0, width, height), page_size=(width, height + 60)
    )
    monkeypatch.setattr("omniocr.engines.contract_glm._memory_available", lambda: memory)
    assert provider.regional_blocker(page, raster, size, signing=True) == reason
    assert provider.regional_blocker(page, raster, size, signing=False) == "ENGINE_DISABLED"
    assert not provider.permits_input(1, page.source_sha256, raster)
    assert not provider.ledger.exists()


@pytest.mark.parametrize(
    "change",
    [
        {"candidate_ids": ["a", "a"]},
        {"candidate_ids": [""]},
        {"roi": [1, 2, 10, 30]},
        {"roi": [0, 0, 2600, 630]},
        {"roi": [0, 0, 250, 642]},
        {"roi": [0, 80, 10, 60]},
    ],
)
def test_ade_rejects_malformed_region(change):
    data = dict(page_index=0, atom_id="a", candidate_ids=["b"], digest="0" * 64, roi=[0, 180, 2400, 710])
    with pytest.raises(ValidationError):
        SigningBand.model_validate(data | change)


@pytest.mark.parametrize(
    ("status", "reason", "expected"),
    [
        ("skipped", "ENGINE_DISABLED", "region_disabled"),
        ("skipped", "page_budget_exhausted", "region_budget"),
        ("failed", "UNKNOWN_DELIVERY", "region_uncertain"),
        ("failed", "untrusted text", "region_unavailable"),
        ("rejected", "date_band_inconclusive", "region_unavailable"),
        ("proposed", "date_band_day", None),
    ],
)
def test_ade_stop_summary_is_finite(status, reason, expected):
    from omniocr.pipeline.runner import _regional_stops

    record = dict(diagnosis_id="d", diagnosis_kind="date_band", page_index=2, status=status, reason=reason)
    rows = _regional_stops([record, {**record, "reason": "cascade_end", "status": "handed_to_human"}])
    assert rows == ([{"page_index": 2, "role": "sign_date", "reason": expected}] if expected else [])
