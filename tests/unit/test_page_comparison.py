"""The batch summary must preserve the independent-lineage join semantics."""

from omniocr.agent_runtime.joins import BranchResult, JoinSpec, settle
from omniocr.observability.trace import comparison_summary


def test_summary_never_counts_repeated_sources_as_independent_or_blank_as_agreement():
    targets = tuple(f"page_text:{i}" for i in range(6))
    report = settle(
        JoinSpec(1, "independent_evidence", (), targets),
        [
            BranchResult(f"branch{i}-{j}", targets[i], "ok", 0.0, lineage=source, value=text)
            for i, pairs in enumerate(
                [
                    [("one", "A"), ("two", "A")],
                    [("one", "B"), ("one", "B")],
                    [("one", "A"), ("one", "B")],
                    [("one", "A"), ("two", "B")],
                    [("one", None), ("two", None)],
                    [(None, "A")],
                ]
            )
            for j, (source, text) in enumerate(pairs)
        ],
    ).to_json()
    physical = settle(
        JoinSpec(1, "all_required", tuple(f"physical_page:{i}" for i in range(6))), []
    ).to_json()
    assert comparison_summary("ordered_lines_v1", [physical, report]) == {
        "agree": 1,
        "conflict": 2,
        "single_lineage": 1,
        "no_comparable_text": 1,
        "optional_missing": 1,
        "multiple_lineages": 2,
        "pages": 6,
    }
    assert comparison_summary(None, [physical, report]) is None
    assert comparison_summary("ordered_lines_v1", [physical]) is None
    report["uncertain"][0]["reason"] = "unknown"
    assert comparison_summary("ordered_lines_v1", [physical, report]) is None


def test_first_read_coverage_excludes_mock_empty_failed_and_duplicate_lineages():
    from omniocr.domain.first_read import first_read_coverage

    def reading(engine, lineage, **extra):
        return dict(engine=engine, lineage=lineage, status="ok", scope="offline_real", observations=2) | extra

    pdf = reading("PDF_TEXT", "native_text_layer")
    mobile = reading("E04", "ppocrv5", cache="hit")
    tess = reading("E09", "tesseract")
    pages = {
        "0": {"PDF_TEXT": pdf},
        "1": {"E04": mobile, "E09": tess, "PDF_TEXT": pdf},
        "2": {"E04": mobile, "E09": dict(tess, lineage="ppocrv5")},
        "3": {"E04": mobile, "E09": dict(tess, status="failed")},
        "4": {"E04": mobile, "E09": dict(tess, observations=0)},
        "5": {"E04": mobile, "E09": dict(tess, scope="mock")},
        "6": {"E04": mobile, "E09": dict(tess, observations=True)},
        "7": {"E04": mobile, "E09": dict(tess, engine="E04")},
        "8": {"E04": mobile, "E09": dict(tess, lineage=None), "free text": tess},
    }
    assert first_read_coverage(pages, 9) == {
        "pages": 9,
        "issues": {"affected": 2, "failed": 1, "empty": 1, "unread": 0},
        "dual_ocr_pages": 1,
        "engine_pages": {"PDF_TEXT": 2, "E04": 8, "E09": 3},
    }
    for invalid in (None, {}, [], {"x": {}}, {"00": {}}, {"1": None}, {"0": {"FIXTURE": mobile}}):
        assert first_read_coverage(invalid, 1) is None


def test_first_read_includes_unrendered_pages_and_never_promotes_retries():
    from omniocr.domain.first_read import first_read_coverage, first_read_pages

    def ok(engine, lineage):
        return dict(engine=engine, lineage=lineage, status="ok", observations=2, scope="offline_real")

    a, b = ok("E04", "mobile"), ok("E09", "tesseract")
    data = {
        "0": {"E04": a, "E09": b},
        "2": {"PDF_TEXT": ok("PDF_TEXT", "native_text_layer")},
        "3": {"E04": a, "E09": dict(b, status="failed", error="not for display")},
        "4": {"E04": a, "E09": dict(b, observations=0)},
        "5": {"E04": a, "E09": dict(b, lineage="mobile")},
    }
    assert first_read_coverage(data, 6) == {
        "pages": 6,
        "issues": {"affected": 3, "failed": 1, "empty": 1, "unread": 1},
        "dual_ocr_pages": 1,
        "engine_pages": {"PDF_TEXT": 1, "E04": 4, "E09": 2},
    }
    assert first_read_coverage(data, 5) is None
    assert first_read_coverage(data, True) is None
    rows = first_read_pages(data, 6)
    assert [r["page_index"] for r in rows] == list(range(6))
    assert [r["dual"] for r in rows] == [True, False, False, False, False, False]
    assert rows[1]["readings"] == []
    assert rows[3]["failed"] == ["E09"]
    assert rows[4]["empty"] == ["E09"]
    assert rows[5]["readings"] == ["E04", "E09"]
    assert "not for display" not in str(rows)


def test_issue_totals_count_overlapping_failures_only_once_per_page():
    from omniocr.domain.first_read import first_read_coverage

    failed = {"engine": "E04", "status": "failed"}
    empty = {"engine": "E09", "status": "ok", "observations": 0, "scope": "offline_real"}
    engines = {"0": {"E04": failed, "E09": empty, "E01": dict(failed, engine="E01")}}
    assert first_read_coverage(engines, 2) == {
        "pages": 2,
        "dual_ocr_pages": 0,
        "engine_pages": {},
        "issues": {"affected": 2, "failed": 1, "empty": 1, "unread": 2},
    }
    assert first_read_coverage({"0": {"E04": dict(failed, scope="mock")}}, 2) is None


def test_first_read_failure_reasons_are_safe_and_count_pages_not_engines():
    from omniocr.domain.first_read import first_read_coverage, first_read_pages

    def failed(engine, error, **kw):
        return dict(engine=engine, status="failed", error=error, **kw)

    engines = {
        "0": {
            "E01": failed("E01", "ENGINE_TIMEOUT"),
            "E09": failed("E09", "ENGINE_TIMEOUT"),
            "E04": failed("E04", "ENGINE_MEMORY_LIMIT"),
        },
        "1": {"E04": failed("E04", "ENGINE_TIMEOUT"), "E09": failed("E09", "ENGINE_TIMEOUT: private")},
        "2": {"E04": failed("E04", ["private"]), "E01": failed("E01", "ENGINE_MEMORY_LIMIT", scope="mock")},
        "3": {
            "E04": dict(
                engine="E04", status="ok", observations=3, scope="offline_real", error="ENGINE_TIMEOUT"
            )
        },
    }
    pages = first_read_pages(engines, 4)
    assert pages[0]["failure_reasons"] == {"E01": "timeout", "E09": "timeout", "E04": "memory"}
    assert pages[1]["failure_reasons"] == {"E04": "timeout"}
    assert all("failure_reasons" not in page for page in pages[2:])
    summary = first_read_coverage(engines, 4)
    assert summary["failure_pages"] == {"timeout": 2, "memory": 1}
    assert summary["issues"]["failed"] == 3
    assert "private" not in str([pages, summary])


def test_mobile_adapters_share_a_family_for_first_read_and_review():
    from omniocr.domain.first_read import first_read_pages
    from omniocr.operations.ocr_sources import source_issue

    def reading(engine, lineage):
        return dict(engine=engine, lineage=lineage, status="ok", scope="offline_real", observations=1)

    mobile = reading("E10", "ppocrv5-mobile")
    pages = {
        "0": {"E10": mobile, "E04": reading("E04", "ppocrv5")},
        "1": {"E10": mobile, "E09": reading("E09", "tesseract")},
    }
    first, second = first_read_pages(pages, 2)
    assert first["readings"] == ["E04", "E10"] and not first["dual"]
    assert second["readings"] == ["E09", "E10"] and second["dual"]
    assert source_issue(0, "E04", "E10", None) == "shared_family"
    assert source_issue(1, "E09", "E10", None) is None
