"""FR-14.5: forged, cross-tenant and cross-revision evidence never verifies."""

from __future__ import annotations

from pathlib import Path

import pytest
from sqlalchemy import select
from tests.conftest import _make_app

from omniocr.app_context import build_context
from omniocr.data_factory.synth import generate
from omniocr.domain.evidence import EvidenceRef
from omniocr.domain.ir import DocumentRevision
from omniocr.grounding.verify import PageArtifact, VerificationContext, verify
from omniocr.storage.models import RevisionRow

pytestmark = pytest.mark.security


@pytest.fixture(scope="module")
def committed(tmp_path_factory: pytest.TempPathFactory):  # type: ignore[no-untyped-def]
    tmp: Path = tmp_path_factory.mktemp("ev")
    ctx = build_context(tmp / "var")
    app = _make_app(ctx)
    app.submit(generate(11, pages=1), "k1")
    ctx.runner().run_until_idle()
    with ctx.db.tenant_session(app.a.scope) as s:
        bundle = s.execute(select(RevisionRow)).scalars().one().ir
    rev = DocumentRevision.model_validate(bundle["document"])
    page = rev.pages[0]
    arts = {page.page_index: PageArtifact(page.render_artifact_id or "", page.render_sha256)}
    return app.a.scope.tenant_id, rev, arts


def _line(rev: DocumentRevision):  # type: ignore[no-untyped-def]
    return next(a for a in rev.pages[0].atoms if a.kind == "line" and a.polygon)


def _ref(rev: DocumentRevision, **over: object) -> EvidenceRef:
    a = _line(rev)
    p = rev.pages[0]
    base: dict[str, object] = dict(
        document_id=rev.document_id,
        revision=rev.revision,
        page_index=0,
        atom_id=a.atom_id,
        source_sha256=rev.source_sha256,
        candidate_id=a.candidate_ids[0],
        artifact_id=p.render_artifact_id,
        transform_chain_id=None,
        text_span=a.text_span,
        text_stream_id=rev.text_stream_id,
        polygon=a.polygon,
        granularity="line",
        localization=a.localization,
        error_bound_px=None,
    )
    base.update(over)
    return EvidenceRef.model_validate(base)


def _ctx(tenant: str, rev: DocumentRevision, arts, caller: str | None = None, transforms=None):  # type: ignore[no-untyped-def]
    return VerificationContext(caller or tenant, tenant, rev, arts, transforms or {})


def test_genuine_reference_resolves(committed) -> None:  # type: ignore[no-untyped-def]
    tenant, rev, arts = committed
    res = verify(_ref(rev), _ctx(tenant, rev, arts))
    assert res.ok and res.text == _line(rev).text


@pytest.mark.parametrize(
    "over,reason",
    [
        ({"atom_id": "p0-l999"}, "unknown_atom"),
        ({"revision": 2}, "revision_mismatch"),
        ({"document_id": "doc_forged"}, "revision_mismatch"),
        ({"source_sha256": "0" * 64}, "source_hash_mismatch"),
        ({"artifact_id": "art_forged"}, "artifact_mismatch"),
        ({"candidate_id": "cand_forged"}, "candidate_not_attached"),
        ({"granularity": "word"}, "granularity_mismatch"),
        ({"text_stream_id": "other:text"}, "text_stream_mismatch"),
        ({"transform_chain_id": "tc_forged"}, "unknown_transform"),
        ({"polygon": [(0.0, 0.0), (5000.0, 0.0), (5000.0, 5000.0), (0.0, 5000.0)]}, "polygon_outside_atom"),
    ],
)
def test_forged_references_rejected(committed, over, reason) -> None:  # type: ignore[no-untyped-def]
    tenant, rev, arts = committed
    res = verify(_ref(rev, **over), _ctx(tenant, rev, arts))
    assert not res.ok and res.reason == reason and res.text is None


def test_cross_tenant_reference_rejected(committed) -> None:  # type: ignore[no-untyped-def]
    tenant, rev, arts = committed
    res = verify(_ref(rev), _ctx(tenant, rev, arts, caller="tenant_other"))
    assert not res.ok and res.reason == "tenant_mismatch"


def test_poisoned_cross_revision_reference(committed) -> None:  # type: ignore[no-untyped-def]
    """A reference valid for revision 1 must not verify against revision 2 — even with the same atom id."""
    tenant, rev, arts = committed
    rev2 = rev.model_copy(update={"revision": 2, "parent_revision": 1})
    res = verify(_ref(rev), _ctx(tenant, rev2, arts))
    assert not res.ok and res.reason == "revision_mismatch"


def test_swapped_render_artifact_hash_rejected(committed) -> None:  # type: ignore[no-untyped-def]
    tenant, rev, arts = committed
    swapped = {k: PageArtifact(v.artifact_id, "f" * 64) for k, v in arts.items()}
    res = verify(_ref(rev), _ctx(tenant, rev, swapped))
    assert not res.ok and res.reason == "artifact_hash_mismatch"


def test_overclaimed_localization_rejected(committed) -> None:  # type: ignore[no-untyped-def]
    tenant, rev, arts = committed
    a = _line(rev)
    est = rev.model_copy(
        update={
            "pages": [
                rev.pages[0].model_copy(
                    update={
                        "atoms": [
                            x.model_copy(update={"localization": "estimated", "error_bound_px": 4.0})
                            if x.atom_id == a.atom_id
                            else x
                            for x in rev.pages[0].atoms
                        ]
                    }
                )
            ]
        }
    )
    res = verify(_ref(est, localization="native"), _ctx(tenant, est, arts))
    assert not res.ok and res.reason == "localization_overclaimed"
    under = verify(_ref(est, localization="estimated", error_bound_px=1.0), _ctx(tenant, est, arts))
    assert not under.ok and under.reason == "error_bound_understated"


def test_registered_transform_must_belong_to_page(committed) -> None:  # type: ignore[no-untyped-def]
    tenant, rev, arts = committed
    ok = verify(_ref(rev, transform_chain_id="tc1"), _ctx(tenant, rev, arts, transforms={"tc1": 0}))
    assert ok.ok
    other = verify(_ref(rev, transform_chain_id="tc1"), _ctx(tenant, rev, arts, transforms={"tc1": 3}))
    assert not other.ok and other.reason == "unknown_transform"
