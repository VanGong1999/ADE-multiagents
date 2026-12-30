import pytest

from omniocr.operations.crosscheck import crosscheck


def doc(engine, *lines):
    units = [
        dict(
            atom_id=f"a{i}",
            candidate_ids=[f"c{i}"],
            kind="line",
            text=text,
            reading_order=i,
            localization="native",
        )
        for i, text in enumerate(lines)
    ]
    candidates = [
        dict(candidate_id=f"c{i}", engine_id=engine, text=text, page_index=0) for i, text in enumerate(lines)
    ]
    return dict(
        source_sha256="a" * 64, pages=[dict(page_index=0, outcome="ok", atoms=units)], candidates=candidates
    )


@pytest.mark.parametrize(
    "engine,text,status",
    [
        ("E04", "合同10", "same_engine"),
        ("PDF_TEXT", "合同10", "unverified"),
        ("E01", "合同10", "same"),
        ("E09", "合同 10", "spacing"),
        ("E01", "合同11", "digits"),
        ("E01", "合问10", "different"),
    ],
)
def test_only_distinct_sources_can_agree(engine, text, status):
    r = crosscheck(doc("E04", "合同10"), doc(engine, text))
    assert r["counts"] == {status: 1}


def test_digits_retain_both_source_locations_even_with_different_headings():
    a = doc("E04", "标题", "第一行", "单价123")
    b = doc("E01", "另一种标题", "单价133")
    hit = crosscheck(a, b)["pages"][0]
    assert hit["status"] == "digits" and hit["base"]["atom_id"] == "a2" and hit["other"]["atom_id"] == "a1"
    b["pages"][0]["atoms"][1]["text"] = "单价123"
    assert crosscheck(a, b)["counts"] == {"unverified": 1}
    b["pages"] = []
    assert crosscheck(a, b)["counts"] == {"missing": 1}
    b["source_sha256"] = "b" * 64
    assert crosscheck(a, b)["pages"] == []


def test_embedded_newlines_do_not_shift_the_difference_to_the_previous_block():
    a = doc("E04", "采购\n合同", "1元")
    b = doc("E01", "采购", "合同", "2元")
    hit = crosscheck(a, b)["pages"][0]
    assert hit["status"] == "digits"
    assert hit["base"]["excerpt"] == "1元"
    assert hit["other"]["excerpt"] == "2元"


def test_extra_digit_points_to_numeric_context_even_with_a_different_heading():
    a = doc("E04", "采购合同", "单价10")
    b = doc("E01", "合同", "单价100")
    hit = crosscheck(a, b)["pages"][0]
    assert hit["base"]["atom_id"] == hit["other"]["atom_id"] == "a1"


def test_number_review_resynchronizes_after_missing_line_and_keeps_evidence():
    a = doc("E04", "单号001", "数量12", "税额1.00", "总计11.00")
    b = doc("E01", "数量12", "税额100", "总计1100")
    row = crosscheck(a, b)["pages"][0]
    gaps = row["number_diffs"]
    assert not row["number_limited"]
    assert [g["base"]["number"] for g in gaps] == ["001", "1.00", "11.00"]
    assert gaps[0]["other"] is None
    assert [g["other"]["atom_id"] for g in gaps[1:]] == ["a1", "a2"]
    assert gaps[1]["other"]["number"] == "100"


def test_symbol_only_differences_and_repeated_numbers_keep_exact_context():
    a = doc("E04", "税率13%\n税率13% 净额−5.00")
    b = doc("E01", "税率13%\n税率13 净额5.00")
    row = crosscheck(a, b)["pages"][0]
    assert row["status"] == "different"
    first, second = row["number_diffs"]
    assert first["base"]["before"] == "税率13%\n税率"
    assert first["base"]["number"] == "13%"
    assert second["base"]["number"] == "−5.00"
    assert second["other"]["number"] == "5.00"
    assert "number_diffs" not in crosscheck(a, doc("E04", "13"))["pages"][0]


def test_numeric_review_limits_both_alignment_and_delivery():
    a = doc("E04", *["1"] * 400)
    b = doc("E01", *["2"] * 400)
    row = crosscheck(a, b)["pages"][0]
    assert row["number_limited"] and len(row["number_diffs"]) == 24


def table_reading(value):
    result = doc("E01", "项目", value, "合计10")
    head, cell, total = result["pages"][0]["atoms"]
    head.update(text_span=[0, 2])
    cell.update(
        kind="cell",
        parent_id="t",
        reading_order=0,
        text_span=[3, 3 + len(value)],
        attributes={"content": "text"},
        localization="estimated",
    )
    total.update(reading_order=1, text_span=[4 + len(value), 8 + len(value)])
    result["pages"][0]["atoms"] = [head, total, dict(atom_id="t", kind="table", reading_order=1), cell]
    return result


def test_direct_table_readings_keep_document_order_and_cell_evidence():
    base = doc("E04", "项目", "12.30", "合计10")
    assert crosscheck(base, table_reading("12.30"))["counts"] == {"same": 1}
    row = crosscheck(base, table_reading("12.80"))["pages"][0]
    assert row["status"] == "digits"
    [diff] = row["number_diffs"]
    assert diff["other"]["number"] == "12.80"
    assert diff["other"]["atom_id"] == row["other"]["atom_id"] == "a1"
    assert diff["other"]["localization"] == "estimated"


def test_unresolved_table_readings_cannot_establish_agreement():
    base = doc("E04", "项目", "合计10")
    other = table_reading("12")
    cell = other["pages"][0]["atoms"][-1]
    cell["attributes"]["content"] = "conflict"
    assert crosscheck(base, other)["counts"] == {"unverified": 1}
    cell["attributes"]["content"] = "text"
    cell["text_span"] = None
    assert crosscheck(base, other)["counts"] == {"unverified": 1}


def ruled(engine, values, positions=None):
    result = doc(engine, *values)
    page = result["pages"][0]
    page.update(render_sha256="c" * 64)
    atoms = page["atoms"]

    def box(i, j):
        return [[i, 0], [j, 0], [j, 30], [i, 30]]

    table = dict(
        atom_id="t",
        kind="table",
        reading_order=0,
        polygon=box(0, len(values) * 40),
        attributes=dict(rows=1, cols=len(values), source="cv_ruled_tables"),
    )
    for i, value in enumerate(values):
        col = i if positions is None else positions[i]
        aid = f"{engine}-cell-{col}"
        atoms[i]["parent_id"] = aid
        atoms.append(
            dict(
                atom_id=aid,
                kind="cell",
                parent_id="t",
                reading_order=col,
                polygon=box(40 * col, 40 * col + 40),
                text=value,
                localization="estimated",
                attributes=dict(row=0, col=col, row_span=1, col_span=1, content="text"),
            )
        )
    atoms.append(table)
    return result


def test_table_position_conflict_even_when_flat_transcripts_match():
    a = ruled("E04", ["20", "20", "30"])
    b = ruled("E01", ["20", "20", "30"], [0, 2, 1])
    row = crosscheck(a, b)["pages"][0]
    assert row["status"] == "different"
    report = row["table_review"]
    assert report["matched"] == 1 and report["changed"] == 2 and not report["unpaired"]
    first, second = report["diffs"]
    assert (first["row"], first["col"]) == (0, 1)
    assert first["base"]["text"] == "20" and first["other"]["text"] == "30"
    assert row["other"]["atom_id"] == first["other"]["atom_id"] == "E01-cell-1"
    assert second["other"]["atom_id"] == "E01-cell-2"


@pytest.mark.parametrize("cause", ["render", "polygon", "overlap", "unread", "span", "unauthorized_text"])
def test_table_review_never_guesses_cell_pairings(cause):
    a, b = ruled("E04", ["10", "20"]), ruled("E01", ["10", "20"])
    page = b["pages"][0]
    cell = page["atoms"][2]
    if cause == "render":
        page["render_sha256"] = None
    elif cause == "polygon":
        cell["polygon"] = None
    elif cause == "overlap":
        cell["attributes"]["col"] = 1
    elif cause == "span":
        cell["attributes"]["col_span"] = 3
    elif cause == "unread":
        cell["attributes"]["content"] = "unread"
    else:
        cell["text"] = "uncorroborated"
    report = crosscheck(a, b)["pages"][0]["table_review"]
    assert report["unpaired"] or report["unverified"]
    assert not report["diffs"] and report["matched"] < 2


def test_table_review_caps_delivery_and_checks_engine_identity():
    a = ruled("E04", ["1"] * 32)
    b = ruled("E01", ["2"] * 32)
    report = crosscheck(a, b)["pages"][0]["table_review"]
    assert report["changed"] == 32 and len(report["diffs"]) == 24
    assert "table_review" not in crosscheck(a, a)["pages"][0]


def test_unpaired_grid_is_reported_separately_from_the_transcript():
    a, b = ruled("E04", ["12", "13"]), ruled("E01", ["12", "13"])
    b["pages"][0]["render_sha256"] = "e" * 64
    result = crosscheck(a, b)
    assert result["counts"] == {"same": 1}
    assert result["table_counts"] == {"matched": 0, "changed": 0, "unverified": 0, "unpaired": 2}


def test_duplicate_tables_at_the_same_bounds_are_ambiguous():
    a, b = ruled("E04", ["1"]), ruled("E01", ["1"])
    atoms = a["pages"][0]["atoms"]
    atoms.extend([dict(atoms[-1], atom_id="dup"), dict(atoms[-2], atom_id="other-cell", parent_id="dup")])
    result = crosscheck(a, b)
    assert result["table_counts"]["unpaired"] == 3
    assert result["table_counts"]["matched"] == 0


def test_long_cell_disagreement_is_not_hidden_by_equal_excerpt_prefixes():
    prefix = "长" * 130
    a, b = ruled("E04", [prefix + "10"]), ruled("E01", [prefix + "11"])
    report = crosscheck(a, b)["pages"][0]["table_review"]
    assert report["changed"] == 1 and report["matched"] == 0
    [hit] = report["diffs"]
    assert hit["base"]["clipped"] and hit["other"]["clipped"]
    assert len(hit["base"]["text"]) <= 120
    assert hit["base"]["text"].endswith("10") and hit["other"]["text"].endswith("11")
    assert hit["base"]["start"] == 12 and not hit["base"]["trailing"]


def test_unverified_table_problems_are_locatable_without_claiming_matches():
    a, b = ruled("E04", ["10", "20"]), ruled("E01", ["10", "20"])
    for cell in a["pages"][0]["atoms"][2:4]:
        cell["attributes"]["content"] = "conflict"
    b["pages"][0]["atoms"][-1]["attributes"]["grid_agreement"] = False
    result = crosscheck(a, b)
    row = result["pages"][0]
    assert row["status"] == "unverified" and "table_review" not in row
    assert row["issues"] == {
        "base": [{"kind": "cell_conflict", "count": 2, "atom_id": "E04-cell-0"}],
        "other": [{"kind": "grid_mismatch", "count": 1, "atom_id": "t"}],
    }
    assert result["table_issue_pages"] == 1


def test_stamp_only_page_never_becomes_a_text_reading():
    a = doc("E01")
    a["pages"][0]["atoms"] = [
        dict(kind="stamp", atom_id="gone", attributes={"superseded_by": "s"}),
        dict(kind="stamp", atom_id="s", polygon=[[0, 0], [1, 0], [1, 1]]),
    ]
    row = crosscheck(doc("E04", "10"), a)["pages"][0]
    assert row["status"] == "missing" and row["other"] is None
    assert row["issues"] == {"other": [{"kind": "stamp_no_text", "count": 1, "atom_id": "s"}]}
    a["pages"][0]["atoms"].extend(doc("E01", "10")["pages"][0]["atoms"])
    assert "issues" not in crosscheck(doc("E04", "10"), a)["pages"][0]


def positioned(engine, *rows):
    d = doc(engine, *(text for text, _ in rows))
    page = d["pages"][0]
    page["render_sha256"] = "b" * 64
    for atom, (_, y) in zip(page["atoms"], rows, strict=True):
        atom["polygon"] = [[0, y], [100, y], [100, y + 20], [0, y + 20]]
    return d


def test_number_review_keeps_stamp_insert_separate_from_page_footer():
    a = positioned("E01", ("2", 400))
    b = positioned("E04", ("773344", 100), ("-2-", 402))
    stamp = dict(
        kind="stamp", atom_id="s", localization="native", polygon=b["pages"][0]["atoms"][0]["polygon"]
    )
    a["pages"][0]["atoms"].append(stamp)
    diffs = crosscheck(a, b)["pages"][0]["number_diffs"]
    assert len(diffs) == 2
    gap = next(x for x in diffs if x["base"] is None)
    assert gap["other"]["number"] == "773344" and gap["other"]["stamp_context"]
    pair = next(x for x in diffs if x["base"])
    assert pair["alignment"] == "region" and pair["other"]["atom_id"] == "a1"
    assert "stamp_context" not in pair["other"]
    assert "773344" not in str(pair)
    opposite = crosscheck(b, a)["pages"][0]["number_diffs"]
    assert any(x["base"]["number"] == "773344" and x["other"] is None for x in opposite)
    a["pages"][0]["render_sha256"] = "c" * 64
    diff = crosscheck(a, b)["pages"][0]["number_diffs"][0]
    assert diff["alignment"] != "region" and "stamp_context" not in diff["other"]


def test_number_review_never_pairs_disjoint_regions_or_guesses_one_of_many():
    a = positioned("E01", ("12", 400))
    for b in (positioned("E04", ("13", 100)), positioned("E04", ("13 14", 400))):
        gaps = crosscheck(a, b)["pages"][0]["number_diffs"]
        assert all((d["base"] is None) != (d["other"] is None) for d in gaps)


@pytest.mark.parametrize(
    ("left", "right", "symbol"),
    [("− 12", "12", "sign"), ("13 %", "13", "rate"), ("1.20", "120", "separator"), (".5", "5", "separator")],
)
def test_symbol_changes_with_identical_digits(left, right, symbol):
    row = crosscheck(doc("E01", left), doc("E04", right))["pages"][0]
    [diff] = row["number_diffs"]
    assert diff["symbols"] == [symbol]
    assert diff["base"]["number"] == left and diff["other"]["number"] == right


def test_chart_only_reports_regions_without_comparing_caption_digits_or_counting_table_errors():
    a = doc("E01")
    a["pages"][0]["atoms"] = [
        dict(kind="figure", atom_id="gone", attributes={"chart": True, "superseded_by": "chart"}),
        dict(kind="figure", atom_id="photo"),
        dict(kind="figure", atom_id="chart", attributes={"chart": True}, polygon=[[0, 0], [1, 0], [1, 1]]),
        dict(kind="caption", atom_id="cap", parent_id="chart", text="Figure 1. Revenue 2025"),
        dict(kind="figure", atom_id="chart2", attributes={"chart": True}),
    ]
    result = crosscheck(doc("E04", "Figure 1. Revenue 2025"), a)
    row = result["pages"][0]
    assert row["status"] == "missing" and row["other"] is None
    assert row["issues"] == {"other": [{"kind": "chart_no_text", "count": 2, "atom_id": "chart"}]}
    assert not result.get("table_issue_pages")


def matrix(engine, rows):
    width = len(rows[0])
    values = [s for row in rows for s in row]
    result = ruled(engine, values)
    atoms = result["pages"][0]["atoms"]
    atoms[-1]["attributes"].update(rows=len(rows), cols=width)
    for i, cell in enumerate(atoms[len(values) : -1]):
        r, c = divmod(i, width)
        cell["attributes"].update(row=r, col=c)
        cell["polygon"] = [
            [c * 40, r * 30],
            [c * 40 + 40, r * 30],
            [c * 40 + 40, r * 30 + 30],
            [c * 40, r * 30 + 30],
        ]
    atoms[-1]["polygon"] = [[0, 0], [width * 40, 0], [width * 40, len(rows) * 30], [0, len(rows) * 30]]
    return result


def test_same_numbers_require_matching_row_unit_and_column_context():
    a = matrix(
        "E01",
        [["项目", "金额（元）", "单位", "数量"], ["水费", "100", "吨", "2"], ["材料", "100", "件", "2"]],
    )
    b = matrix(
        "E04",
        [["项目", "金额（万元）", "单位", "数量"], ["水费", "100", "升", "2"], ["配件", "100", "件", "2"]],
    )
    result = crosscheck(a, b)
    report = result["pages"][0]["table_review"]
    assert report["matched"] == 5 and report["changed"] == 3 and report["unverified"] == 4
    assert report["context_count"] == result["table_counts"]["context_count"] == 4
    assert [(r["row"], r["col"]) for r in report["context_diffs"]] == [(1, 1), (1, 3), (2, 1), (2, 3)]
    first, second, third, last = report["context_diffs"]
    assert first["base"]["text"] == first["other"]["text"] == "100"
    assert {x["kind"] for x in first["sources"]} == {"column", "unit"}
    assert [(x["base"]["text"], x["other"]["text"]) for x in second["sources"]] == [("吨", "升")]
    assert {x["kind"] for x in third["sources"]} == {"row", "column"}
    assert last["sources"][0]["base"]["atom_id"] == "E01-cell-8"
    assert last["sources"][0]["other"]["atom_id"] == "E04-cell-8"


def test_context_is_local_to_each_row_and_only_cites_paired_readings():
    a = matrix("E01", [["项目", "单位", "结果"], ["A", "mg", "12"], ["B", "mg", "12"]])
    b = matrix("E04", [["项目", "单位", "结果"], ["A", "g", "12"], ["B", "mg", "12"]])
    report = crosscheck(a, b)["pages"][0]["table_review"]
    assert (report["matched"], report["changed"], report["unverified"]) == (7, 1, 1)
    [entry] = report["context_diffs"]
    assert entry["row"] == 1 and entry["col"] == 2
    b["pages"][0]["atoms"][9 + 4]["text"] = "uncorroborated"
    report = crosscheck(a, b)["pages"][0]["table_review"]
    assert "uncorroborated" not in str(report)
    assert report["unverified"] == 2
    assert report["context_diffs"][0]["sources"][0]["other"] is None
    b["pages"][0]["render_sha256"] = "d" * 64
    assert "context_diffs" not in crosscheck(a, b)["pages"][0]["table_review"]


def test_column_context_has_a_bounded_preview_and_keeps_all_affected_counts():
    a = matrix("E01", [["部门", "金额(元)"]] + [[str(i), "10"] for i in range(36)])
    b = matrix("E04", [["部门", "金额(万元)"]] + [[str(i), "10"] for i in range(36)])
    report = crosscheck(a, b)["pages"][0]["table_review"]
    assert report["context_count"] == 36
    assert len(report["context_diffs"]) == 12
    assert report["matched"] == 37 and report["changed"] == 1 and report["unverified"] == 36


def test_other_numeric_differences_are_not_automatically_labels():
    a = matrix("E01", [["10", "30"], ["40", "40"]])
    b = matrix("E04", [["20", "30"], ["40", "40"]])
    report = crosscheck(a, b)["pages"][0]["table_review"]
    assert report["matched"] == 3 and "context_diffs" not in report


def test_merged_header_unit_affects_each_covered_column_and_no_other_table():
    def grouped(engine, label):
        d = matrix(engine, [["项目", label, "drop"], ["drop", "预算", "结算"], ["水费", "15", "15"]])
        page = d["pages"][0]
        cells = page["atoms"][9:]
        cells[0]["attributes"]["row_span"] = 2
        cells[0]["polygon"] = [[0, 0], [40, 0], [40, 60], [0, 60]]
        cells[1]["attributes"]["col_span"] = 2
        cells[1]["polygon"] = [[40, 0], [120, 0], [120, 30], [40, 30]]
        page["atoms"] = [x for x in page["atoms"] if x.get("text") != "drop"]
        return d

    a, b = grouped("E01", "费用（元）"), grouped("E04", "费用（万元）")
    report = crosscheck(a, b)["pages"][0]["table_review"]
    assert report["context_count"] == 2
    assert report["matched"] == 4 and report["unverified"] == 2
    assert [d["col"] for d in report["context_diffs"]] == [1, 2]
    for d in report["context_diffs"]:
        assert d["sources"][0]["base"]["atom_id"] == "E01-cell-1"
        assert d["sources"][0]["other"]["atom_id"] == "E04-cell-1"


def test_unlinked_context_cannot_imply_agreement_even_when_the_page_text_matches():
    a = matrix("E01", [["项目", "单位", "结果"], ["A", "mg", "12"]])
    b = matrix("E04", [["项目", "单位", "结果"], ["A", "mg", "12"]])
    b["pages"][0]["atoms"][6 + 4]["text"] = "unlinked"
    result = crosscheck(a, b)
    assert result["counts"] == {"unverified": 1}
    assert "unlinked" not in str(result)
    assert result["table_counts"]["context_count"] == 1


def split_row():
    d = ruled("E09", ["AC", "12"])
    atoms = d["pages"][0]["atoms"]
    meta = dict(
        engine_id="E09",
        engine_version="5",
        attempt_id="attempt",
        raw_artifact_id="raw",
        page_index=0,
        localization="native",
    )
    d["candidates"] = [
        dict(**meta, granularity="line", text="AC 12", candidate_id="orig", polygon=atoms[-1]["polygon"])
    ]
    for i, span in enumerate([[10, 12], [13, 15]]):
        line = atoms[i]
        line.update(
            text_span=span,
            polygon=atoms[2 + i]["polygon"],
            candidate_ids=["orig"],
            attributes={"split_by": "word_boxes", "split_from": "l"},
        )
        word = dict(
            line,
            kind="word",
            attributes={},
            parent_id=line["atom_id"],
            atom_id=f"word{i}",
            candidate_ids=[f"wc{i}"],
            page_index=0,
        )
        atoms.append(word)
        d["candidates"].append(
            dict(
                **meta, granularity="word", polygon=word["polygon"], text=word["text"], candidate_id=f"wc{i}"
            )
        )
    return d


def test_verified_split_lines_compare_using_the_original_row_and_its_words():
    row = crosscheck(ruled("E04", ["AC", "12"]), split_row())["pages"][0]
    assert row["status"] == "same" and row["table_review"]["matched"] == 2
    assert row["engines"] == [["E04"], ["E09"]]


@pytest.mark.parametrize(
    "fault",
    [
        "gap",
        "words",
        "origin",
        "page",
        "box",
        "timestamp",
        "missing",
        "duplicate",
        "label",
        "span",
        "home",
        "hidden",
    ],
)
def test_broken_split_provenance_never_votes(fault):
    d = split_row()
    c = d["candidates"]
    atoms = d["pages"][0]["atoms"]
    if fault == "gap":
        c[0]["text"] = "AC-12"
    elif fault == "words":
        c[1]["text"] = "AB"
    elif fault == "origin":
        c[1]["raw_artifact_id"] = "another"
    elif fault == "page":
        c[1]["page_index"] = 1
    elif fault == "box":
        c[1]["polygon"] = atoms[1]["polygon"]
    elif fault == "timestamp":
        c[1]["attempt_id"] = "other"
    elif fault == "missing":
        del atoms[-1]
    elif fault == "duplicate":
        atoms[-1]["candidate_ids"] = ["wc0"]
    elif fault == "label":
        atoms[1]["attributes"]["split_from"] = "unrelated"
    elif fault == "span":
        atoms[-1]["text_span"] = [11, 13]
    elif fault == "home":
        atoms[2]["polygon"] = atoms[1]["polygon"]
    else:
        atoms[-1]["attributes"]["superseded_by"] = "new"
    row = crosscheck(ruled("E04", ["AC", "12"]), d)["pages"][0]
    assert row["status"] == "unverified" and "table_review" not in row


def test_ocr_line_may_be_shorter_than_its_word_boxes_but_not_a_different_row():
    other = split_row()
    line = other["candidates"][0]
    line["polygon"] = [[0, 4], [80, 4], [80, 23], [0, 23]]
    assert crosscheck(ruled("E04", ["AC", "12"]), other)["counts"] == {"same": 1}
    line["polygon"] = [[0, 25], [80, 25], [80, 45], [0, 45]]
    assert crosscheck(ruled("E04", ["AC", "12"]), other)["counts"] == {"unverified": 1}


def test_parenthesis_width_retains_the_header_difference_without_a_false_unit_alarm():
    a = matrix("E01", [["项目", "价格（元）"], ["水费", "15"]])
    b = matrix("E04", [["项目", "价格(元)"], ["水费", "15"]])
    report = crosscheck(a, b)["pages"][0]["table_review"]
    assert report["changed"] == 1 and report["matched"] == 3 and not report.get("context_count")


def test_unregistered_family_cannot_establish_agreement_by_distinct_engine_ids():
    a = doc("X_first_123456789abc", "总额100")
    b = doc("X_second_23456789abcd", "总额100")
    assert crosscheck(a, b)["counts"] == {"unverified": 1}
    diff = crosscheck(a, doc("E04", "总额120"))
    assert diff["counts"] == {"digits": 1}
    assert diff["unconfirmed_changes"] == 1
    assert diff["pages"][0]["source_issue"] == "unknown_family"
    assert diff["pages"][0]["number_diffs"][0]["other"]["number"] == "120"


@pytest.mark.parametrize(
    "first,second,reason",
    [
        ("100元", "100万元", "scale"),
        ("100 万 元", "100亿元", "scale"),
        ("100元", "100美元", "currency"),
        ("¥100", "$100", "currency"),
        ("USD 100", "EUR 100", "currency"),
        ("−￥100", "￥100", "sign"),
        ("100元/月", "100元/年", "basis"),
        ("100万元", "100", "scale"),
    ],
)
def test_monetary_context_is_a_difference_even_if_digits_match(first, second, reason):
    row = crosscheck(doc("E01", "订金100元", first, "税率13%"), doc("E04", "订金100元", second, "税率13%"))[
        "pages"
    ][0]
    [diff] = row["number_diffs"]
    assert diff["money"] and reason in diff["symbols"]
    for key, expected in (("base", first), ("other", second)):
        item = diff[key]
        assert item["atom_id"] == "a1" and item["before"] + item["number"] + item["after"] == expected


def test_currency_markers_do_not_jump_lines_or_turn_kilograms_into_money():
    for first, second in [
        ("USD\n100", "EUR\n100"),
        ("￥100", "¥100"),
        ("100元", "100 元"),
        ("100千克", "100公斤"),
    ]:
        row = crosscheck(doc("E01", first), doc("E04", second))["pages"][0]
        assert not row["number_diffs"]
    row = crosscheck(doc("E01", "100元"), doc("E04", "120元"))["pages"][0]
    [diff] = row["number_diffs"]
    assert diff["money"] and "symbols" not in diff


def test_single_sided_text_regions_keep_exact_revision_and_ignore_superseded_lines():
    a = positioned("E04", ("共同标题", 10), ("自动续签", 60), ("旧行", 100))
    a["pages"][0]["atoms"][2]["attributes"] = {"superseded_by": "retry"}
    b = positioned("E09", ("共同标题", 10), ("违约责任", 160))
    row = crosscheck(a, b)["pages"][0]
    assert row["region_gaps"] == [
        {"side": "base", "atom_id": "a1", "excerpt": "自动续签", "clipped": False},
        {"side": "other", "atom_id": "a1", "excerpt": "违约责任", "clipped": False},
    ]
    assert row["status"] == "different"
    assert "旧行" not in str(row)


def test_same_text_at_disjoint_positions_does_not_confirm_region():
    row = crosscheck(positioned("E04", ("甲方", 0)), positioned("E09", ("甲方", 200)))["pages"][0]
    assert row["status"] == "unverified"
    assert len(row["region_gaps"]) == 2


@pytest.mark.parametrize("cause", ["unknown_box", "changed_image", "same_engine", "split", "partial"])
def test_region_check_requires_comparable_boxes_and_sources(cause):
    a = positioned("E04", ("原件", 10))
    b = positioned("E04" if cause == "same_engine" else "E09", ("标记", 10), ("签名", 120))
    if cause == "unknown_box":
        a["pages"][0]["atoms"][0]["localization"] = "unavailable"
    if cause == "changed_image":
        a["pages"][0]["render_sha256"] = "f" * 64
    if cause == "split":
        a["pages"][0]["atoms"][0]["polygon"] = [[0, 10], [100, 10], [100, 135], [0, 135]]
    if cause == "partial":
        a["pages"][0]["outcome"] = "partial"
    assert "region_gaps" not in crosscheck(a, b)["pages"][0]


def test_region_check_bounds_excerpts_and_surfaces_truncation():
    a = positioned("E04", *(("甲" * 200, i * 40) for i in range(30)))
    b = positioned("E09", ("乙", 3000))
    row = crosscheck(a, b)["pages"][0]
    assert row["region_limited"] and len(row["region_gaps"]) == 12
    assert row["region_gaps"][0]["clipped"] and len(row["region_gaps"][0]["excerpt"]) == 96
    assert {r["side"] for r in row["region_gaps"]} == {"base", "other"}


def test_region_budget_is_shared_across_pages_and_disclosed(monkeypatch):
    monkeypatch.setattr("omniocr.operations.crosscheck.MAX_REGION_PAIRS", 1)
    a = positioned("E04", ("条款", 0))
    b = positioned("E09", ("附件", 100))
    for d in (a, b):
        original = d["pages"][0]
        unit = dict(original["atoms"][0], atom_id="next", candidate_ids=["c1"])
        d["pages"].append(dict(original, page_index=1, atoms=[unit]))
        d["candidates"].append(dict(d["candidates"][0], page_index=1, candidate_id="c1"))
    pages = crosscheck(a, b)["pages"]
    assert len(pages[0]["region_gaps"]) == 2
    assert pages[1]["region_limited"] and "region_gaps" not in pages[1]


def test_unconfirmed_custom_pair_cannot_report_single_sided_locations():
    a = positioned("X_first_0123456789ab", ("条款", 0))
    b = positioned("X_second_abcdef123456", ("附件", 100))
    shared = ({(0, "X_first_0123456789ab"): "glm-ocr"}, {(0, "X_second_abcdef123456"): "glm-ocr"})
    row = crosscheck(a, b, shared)["pages"][0]
    assert row["source_issue"] == "shared_family"
    assert "region_gaps" not in row


def test_year_and_child_header_conflicts_have_separate_citations():
    def grouped(engine, year, cost):
        d = matrix(
            engine, [[year, "drop", "2025", "drop"], [cost, "实付", "预算", "实付"], ["20", "30", "20", "30"]]
        )
        page = d["pages"][0]
        for i in (0, 2):
            cell = page["atoms"][12 + i]
            cell["attributes"]["col_span"] = 2
            cell["polygon"] = [[40 * i, 0], [40 * i + 80, 0], [40 * i + 80, 30], [40 * i, 30]]
        page["atoms"] = [x for x in page["atoms"] if x.get("text") != "drop"]
        return d

    a, b = grouped("E04", "2024", "预算"), grouped("E09", "2023", "结算")
    report = crosscheck(a, b)["pages"][0]["table_review"]
    assert report["context_count"] == 2 and report["matched"] == 6
    first, second = report["context_diffs"]
    assert [(i["row"], i["col"]) for i in (first, second)] == [(2, 0), (2, 1)]
    assert [(s["base"]["text"], s["other"]["text"]) for s in first["sources"]] == [
        ("2024", "2023"),
        ("预算", "结算"),
    ]
    assert [s["row"] for s in second["sources"]] == [0]
    assert [s["base"]["text"] for s in second["header_path"]] == ["2024", "实付"]
    assert [s["other"]["text"] for s in second["header_path"]] == ["2023", "实付"]
    assert [s["col"] for s in second["header_path"]] == [0, 1]


@pytest.mark.parametrize(
    "first,second,amount",
    [
        ("￥100 $99", "￥100 €99", "99"),
        ("100USD 33USD", "100EUR 33USD", "100"),
        ("100 万美元 200", "100 万欧元 200", "100"),
        ("100 ￥ 200", "100 ＄ 200", "200"),
        ("100 USD 200", "100 EUR 200", "200"),
    ],
)
def test_one_currency_change_does_not_spread_to_adjacent_amounts(first, second, amount):
    row = crosscheck(doc("E04", first), doc("E09", second))["pages"][0]
    [diff] = row["number_diffs"]
    assert diff["money"] and diff["symbols"] == ["currency"]
    assert diff["base"]["number"] == diff["other"]["number"] == amount


def test_swapped_scales_cite_both_original_lines_instead_of_missing_values():
    a = positioned("E04", ("定金100元", 10), ("尾款100万元", 60))
    b = positioned("E09", ("定金100万元", 12), ("尾款100元", 62))
    for left, right in ((a, b), (b, a)):
        first, second = crosscheck(left, right)["pages"][0]["number_diffs"]
        for index, change in enumerate((first, second)):
            assert change["alignment"] == "region" and change["symbols"] == ["scale"]
            assert change["base"]["atom_id"] == change["other"]["atom_id"] == f"a{index}"


def test_matching_transcript_with_physically_swapped_prices_is_not_agreement():
    a = positioned("E04", ("100元", 10), ("900元", 60))
    b = positioned("E09", ("100元", 62), ("900元", 12))
    report = crosscheck(a, b)
    assert report["counts"] == {"digits": 1}
    row = report["pages"][0]
    assert row["base"]["atom_id"] == "a0" and row["other"]["atom_id"] == "a1"
    assert [(d["base"]["number"], d["other"]["number"]) for d in row["number_diffs"]] == [
        ("100", "900"),
        ("900", "100"),
    ]
    b["pages"][0]["render_sha256"] = "c" * 64
    assert crosscheck(a, b)["counts"] == {"same": 1}


def test_reordered_lines_do_not_imply_price_changes_at_matching_positions():
    a = positioned("E04", ("100元", 10), ("900元", 60))
    b = positioned("E09", ("900元", 62), ("100元", 12))
    row = crosscheck(a, b)["pages"][0]
    assert row["status"] == "digits" and not row["number_diffs"]


def test_changed_scales_keep_ordinal_evidence_without_a_shared_render():
    a = doc("E04", "定金100元", "尾款100万元")
    b = doc("E09", "定金100万元", "尾款100元")
    changes = crosscheck(a, b)["pages"][0]["number_diffs"]
    assert [(c["alignment"], c.get("symbols")) for c in changes] == [
        ("order", ["scale"]),
        ("order", ["scale"]),
    ]


def test_equal_sequences_with_changed_rate_are_not_digit_edits_or_confirmed():
    a = positioned("E04", ("12%", 10), ("12‰", 60))
    b = positioned("E09", ("12%", 62), ("12‰", 12))
    # Atom identifiers are local to a revision. Matching labels do not imply matching reading order.
    for atom, name in zip(b["pages"][0]["atoms"], ("a1", "a0"), strict=True):
        atom["atom_id"] = name
    result = crosscheck(a, b)
    assert result["counts"] == {"different": 1}
    first, second = result["pages"][0]["number_diffs"]
    assert first["symbols"] == second["symbols"] == ["rate"]


def test_identical_adjacent_currency_markers_remain_distinct():
    row = crosscheck(doc("E04", "100USD USD200"), doc("E09", "100USD EUR200"))["pages"][0]
    [change] = row["number_diffs"]
    assert change["symbols"] == ["currency"] and change["base"]["number"] == "200"


def test_unavailable_regions_use_order_for_scale_swaps_without_claiming_coordinates():
    a = doc("E04", "定金100元", "尾款100万元")
    b = doc("E09", "定金100万元", "尾款100元")
    for d in (a, b):
        d["pages"][0]["render_sha256"] = "b" * 64
    changes = crosscheck(a, b)["pages"][0]["number_diffs"]
    assert [(c["alignment"], c.get("symbols")) for c in changes] == [
        ("order", ["scale"]),
        ("order", ["scale"]),
    ]
