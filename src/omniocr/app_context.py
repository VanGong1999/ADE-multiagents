"""Composition root shared by the API, CLI and tests."""

from __future__ import annotations

import os
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

from omniocr.agent_runtime.skills import SkillCatalog, default_catalog
from omniocr.config import REPO_ROOT, Profile, load_profile
from omniocr.engines.base import EngineProvider, EngineResult
from omniocr.engines.contract_glm import ContractGLM
from omniocr.engines.fixture import FixtureFaults, SyntheticFixtureProvider
from omniocr.engines.glm import GLMProvider
from omniocr.engines.health import BreakerBoard
from omniocr.engines.mineru import MinerUProvider
from omniocr.engines.mineru4 import MinerU4
from omniocr.engines.registry import EngineEntry, EngineKind, EngineStatus, Registry, load_registry
from omniocr.engines.tesseract import TesseractCliProvider
from omniocr.extraction.providers import ExtractionProvider
from omniocr.intake.service import IntakeService
from omniocr.pipeline.ocr_cache import new_ocr_cache
from omniocr.pipeline.queue import Caps, WorkQueue
from omniocr.pipeline.runner import PipelineDeps, Runner
from omniocr.routing.drift import DRIFT_BASELINE_FILE, DriftBaseline, load_baseline
from omniocr.storage.artifacts import ArtifactStore
from omniocr.storage.cache import ScopedCache
from omniocr.storage.db import Database, migrate


@dataclass
class AppContext:
    var_dir: Path
    db: Database
    store: ArtifactStore
    profile: Profile
    registry: Registry
    intake: IntakeService
    providers: dict[str, EngineProvider]
    fixture_dir: Path
    ocr_cache: ScopedCache[EngineResult] = field(default_factory=new_ocr_cache)
    breakers: BreakerBoard | None = None
    extractors: dict[str, ExtractionProvider] = field(default_factory=dict)
    skills: SkillCatalog = field(default_factory=default_catalog)
    drift_baseline: DriftBaseline | None = None

    def __post_init__(self) -> None:
        if self.breakers is None:
            self.breakers = BreakerBoard(time.monotonic, set(self.providers))

    def runner(self, owner: str = "worker-1", lease_seconds: float = 60.0) -> Runner:
        return Runner(
            PipelineDeps(
                self.db,
                self.store,
                self.profile,
                self.providers,
                ocr_cache=self.ocr_cache,
                breakers=self.breakers,
                extractors=self.extractors,
                skills=self.skills,
                drift_baseline=self.drift_baseline,
            ),
            WorkQueue(
                self.db,
                owner,
                lease_seconds,
                Caps(
                    self.profile.concurrency.tenant_running_cap(),
                    self.profile.concurrency.workspace_running_cap(),
                ),
            ),
        )


def local_configuration(
    profile: str, var_dir: Path | None = None
) -> tuple[Profile, Registry, dict[str, EngineProvider]]:
    """Resolve local models identically for doctor and startup, before touching storage."""
    prof = load_profile(profile)
    registry = load_registry(REPO_ROOT / "configs" / "engines" / "registry.example.yaml")
    providers: dict[str, EngineProvider] = {}
    if profile == "cpu" and (root := os.environ.get("OMNIOCR_PADDLE_DIR")):
        from omniocr.engines.paddle_mobile import PaddleMobile

        mobile = PaddleMobile(Path(root))
        providers["E04"] = mobile
        local = registry.get("E04").model_copy(
            update={
                "kind": EngineKind.LOCAL_CLI,
                "status": EngineStatus.OBSERVED_LOCAL,
                "contract": mobile.capabilities().contract,
                "approval_required": None,
            }
        )
        registry = registry.model_copy(
            update={"engines": [local if entry.id == "E04" else entry for entry in registry.engines]}
        )
        prof = prof.model_copy(
            update={
                "engines": ["E04", *prof.engines],
                # One document worker even when the two local CPU readers share a page.
                "concurrency": prof.concurrency.model_copy(
                    update={"worker_limit": 1} if sys.platform == "darwin" else {"global_": 1}
                ),
            }
        )
    if profile == "cpu" and (miner_root := os.environ.get("OMNIOCR_MINERU4_DIR")):
        python = os.environ.get("OMNIOCR_MINERU4_PYTHON")
        if not python:
            raise ValueError("Missing OMNIOCR_MINERU4_PYTHON")
        basic = MinerU4(Path(miner_root), Path(python))
        providers["E01"] = basic
        entry4 = registry.get("E01").model_copy(
            update={
                "name": "MinerU 4.4.6 Basic",
                "kind": EngineKind.LOCAL_CLI,
                "status": EngineStatus.OBSERVED_LOCAL,
                "contract": basic.capabilities().contract,
                "approval_required": None,
            }
        )
        registry = registry.model_copy(
            update={"engines": [entry4 if e.id == "E01" else e for e in registry.engines]}
        )
        prof = prof.model_copy(
            update={
                "engines": [*prof.engines, "E01"],
                "concurrency": prof.concurrency.model_copy(update={"global_": 1}),
            }
        )
    if profile == "cpu":
        from omniocr.engines.custom import LocalChatOCR, read_models

        path = os.environ.get("OMNIOCR_CUSTOM_ENGINES")
        local_file = var_dir / "ocr-models.json" if var_dir else None
        if path or (local_file and local_file.is_file()):
            source = Path(path) if path else local_file
            assert source is not None
            additions = [LocalChatOCR(model) for model in read_models(source)]
            if additions:
                providers.update({provider.engine_id: provider for provider in additions})
                registry = registry.model_copy(
                    update={"engines": [*registry.engines, *(provider.entry() for provider in additions)]}
                )
                prof = prof.model_copy(
                    update={
                        "engines": [*prof.engines, *(provider.engine_id for provider in additions)],
                        "concurrency": prof.concurrency.model_copy(update={"global_": 1}),
                    }
                )
    return prof, registry, providers


def build_context(
    var_dir: Path,
    *,
    dsn: str | None = None,
    profile: str = "mock",
    app_role: str | None = None,
    faults: FixtureFaults | None = None,
    mineru: MinerUProvider | None = None,
    glm: GLMProvider | None = None,
    ppocr_models: Path | None = None,
) -> AppContext:
    mobile = None
    if ppocr_models is not None:
        from omniocr.engines.ppv5 import MobileCPU, MobileSetupError

        standalone = profile == "cpu" and glm is None
        scoped = profile == "authorized-existing" and isinstance(glm, ContractGLM)
        if mineru is not None or not (standalone or scoped):
            raise MobileSetupError("Mobile CPU needs a CPU workspace or a pinned GLM scope")
        mobile = MobileCPU(ppocr_models)
    prof, registry, providers = local_configuration(profile, var_dir)
    var_dir.mkdir(parents=True, exist_ok=True)
    dsn = dsn or os.environ.get("OMNIOCR_DSN") or f"sqlite:///{var_dir / 'omniocr.db'}"
    migrate(dsn)
    db = Database(dsn, app_role=app_role)
    store = ArtifactStore(var_dir / "artifacts")
    store.sweep_staging()
    fixture_dir = var_dir / "fixtures"
    fixture_dir.mkdir(exist_ok=True)
    if mineru is not None:
        # A server-injected single-page transport, never selected by registry metadata alone.
        if (
            profile != ("authorized-existing" if mineru.live else "mock")
            or not mineru.active()
            or not mineru.allowed
        ):
            raise ValueError("MinerU profile, scope or approval mismatch")
        prof = prof.model_copy(
            update={
                "engines": ["E09", "E01"],
                "concurrency": prof.concurrency.model_copy(update={"global_": 1}),
            }
        )
        override = registry.get("E01").model_copy(
            update={
                "status": EngineStatus.VERIFIED,
                "endpoint_ref": "scoped.mineru",
                "capabilities": ["page_text", "line_boxes", "table"],
                "contract": mineru.capabilities().contract,
            }
        )
        registry = registry.model_copy(
            update={"engines": [override if e.id == "E01" else e for e in registry.engines]}
        )
        providers["E01"] = mineru
    if glm is not None:
        if profile != ("authorized-existing" if glm.live else "mock") or not glm.active() or not glm.allowed:
            raise ValueError("GLM-OCR profile, scope or approval mismatch")
        prof = prof.model_copy(
            update={
                "engines": ["E09", *(["E01"] if mineru else []), "E02"],
                "concurrency": prof.concurrency.model_copy(update={"global_": 1}),
            }
        )
        entry = registry.get("E02").model_copy(
            update={
                "status": EngineStatus.VERIFIED,
                "endpoint_ref": "scoped.glm",
                "capabilities": ["page_text"],
                "contract": glm.capabilities().contract,
            }
        )
        registry = registry.model_copy(
            update={"engines": [entry if e.id == "E02" else e for e in registry.engines]}
        )
        providers["E02"] = glm
    if mobile is not None:
        entry = EngineEntry(
            id=mobile.engine_id,
            name="PP-OCRv5 Mobile · CPU",
            kind=EngineKind.LOCAL_CLI,
            status=EngineStatus.OBSERVED_LOCAL,
            capabilities=["page_text", "line_boxes"],
            contract=mobile.capabilities().contract,
        )
        registry = registry.model_copy(update={"engines": [*registry.engines, entry]})
        prof = prof.model_copy(update={"engines": [*prof.engines, entry.id]})
        providers[entry.id] = mobile
    for eid in prof.engines:
        if not registry.get(eid).dispatchable:
            continue
        if eid == "FIXTURE":
            providers[eid] = SyntheticFixtureProvider(fixture_dir, faults)
        elif eid == "E09":
            providers[eid] = TesseractCliProvider()
    local = providers.get("E01")
    intake = IntakeService(
        db,
        store,
        prof,
        registry,
        var_dir,
        mobile_glm_dpi=glm.grant.dpi if mobile and isinstance(glm, ContractGLM) else None,
        mineru_ready=local.memory_ready if isinstance(local, MinerU4) else None,
    )
    return AppContext(
        var_dir,
        db,
        store,
        prof,
        registry,
        intake,
        providers,
        fixture_dir,
        drift_baseline=load_baseline(var_dir / DRIFT_BASELINE_FILE),
    )
