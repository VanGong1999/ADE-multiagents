from __future__ import annotations

import importlib.metadata as md
from pathlib import Path

import pytest

from omniocr.engines.registry import EngineStatus, RegistryViolation, load_registry

pytestmark = pytest.mark.unit
REPO = Path(__file__).resolve().parents[2]
REGISTRY = REPO / "configs" / "engines" / "registry.example.yaml"


def _installed() -> set[str]:
    return {(d.metadata["Name"] or "").lower() for d in md.distributions()}


def test_registry_invariants() -> None:
    reg = load_registry(REGISTRY)
    for eid in ("E01", "E02", "E03", "E04", "E05"):
        e = reg.get(eid)
        assert e.status is EngineStatus.UNVERIFIED and e.endpoint_ref is None and not e.dispatchable
    for eid in ("E06", "E07", "E08"):
        assert reg.get(eid).status is EngineStatus.DISABLED
    assert reg.get("E09").dispatchable
    assert all(d.status is EngineStatus.DISABLED for d in reg.deepseek)
    assert {d.id for d in reg.deepseek} == {"DS-OCR", "DS-CHAT", "DS-VISION"}


@pytest.mark.parametrize("bad", ["endpoint: http://x", "host 10.0.0.1", "port :8000", "localhost"])
def test_registry_rejects_addresses(tmp_path: Path, bad: str) -> None:
    p = tmp_path / "r.yaml"
    p.write_text(REGISTRY.read_text(encoding="utf-8") + f"# {bad}\n", encoding="utf-8")
    with pytest.raises(RegistryViolation):
        load_registry(p)


def test_registry_rejects_enabled_cold_weights(tmp_path: Path) -> None:
    p = tmp_path / "r.yaml"
    p.write_text(
        REGISTRY.read_text(encoding="utf-8").replace(
            "name: HunyuanOCR, kind: cold_weights, status: disabled",
            "name: HunyuanOCR, kind: cold_weights, status: verified",
        )
    )
    with pytest.raises(RegistryViolation):
        load_registry(p)


def test_no_agpl_pdf_stack() -> None:
    assert not {"pymupdf", "fitz", "pymupdfb"} & _installed()
    assert "pypdfium2" in _installed()


def test_no_excluded_frameworks() -> None:
    excluded = {
        "redis",
        "celery",
        "langgraph",
        "langchain",
        "neo4j",
        "chromadb",
        "faiss-cpu",
        "mcp",
        "kubernetes",
    }
    assert not excluded & _installed()


def test_deployment_units_reference_existing_code() -> None:
    import re

    doc = (REPO / "docs" / "operations" / "deployment-units.md").read_text(encoding="utf-8")
    refs = set(re.findall(r"`((?:src/omniocr/)?[a-z_]+/[a-z_*]+(?:\.py)?)`", doc))
    assert len(refs) >= 15
    for ref in refs - {"var/pg", "var/artifacts"}:
        path = ref if ref.startswith("src/") else f"src/omniocr/{ref}"
        matches = list(REPO.glob(path))
        assert matches, f"deployment-units.md cites missing {ref}"
