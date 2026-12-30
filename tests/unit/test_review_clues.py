from omniocr.review.clues import page_clues


def bundle(*lines):
    return dict(
        document=dict(
            pages=[
                dict(page_index=i, atoms=[dict(kind="line", polygon=[[1, 1]], text=line)])
                for i, line in enumerate(lines)
            ]
        ),
        page_artifacts={str(i): "render" for i in range(len(lines))},
    )


def test_only_fixed_terms_and_rendered_pages():
    doc = bundle("费用说明", "人民币 12345.00 元", "合同价款：98765元", "合同总价：不详", "合同金额：8888元")
    del doc["page_artifacts"]["2"]
    doc["document"]["pages"][4]["atoms"][0]["polygon"] = None
    assert page_clues(doc, "amount") == [
        {"page_index": 1, "term": "人民币"},
        {"page_index": 3, "term": "合同总价"},
        {"page_index": 0, "term": "费用"},
    ]
    assert page_clues(doc, "unknown") == []


def test_date_and_name_are_independent_bounded_searches():
    doc = bundle("签订日期：2025年5月1日", "甲方：甲公司", "乙方：乙公司", *(["合同编号：1234"] * 12))
    assert page_clues(doc, "sign_date") == [{"page_index": 0, "term": "签订日期"}]
    assert page_clues(doc, "party_a") == [{"page_index": 1, "term": "甲方"}]
    assert page_clues(doc, "party_b") == [{"page_index": 2, "term": "乙方"}]
    assert [r["page_index"] for r in page_clues(doc, "contract_no")] == list(range(3, 9))


def test_next_line_signal_does_not_cross_a_table_cell_or_page():
    doc = bundle("合同总价的30%", "合同金额", "合同价款", "人民币", "合同总价", "18,000.00元")
    for i in (2, 3):
        doc["document"]["pages"][i]["atoms"].append(
            dict(kind="line", text="18,000.00元", polygon=[[1, 1]], parent_id="other" if i == 2 else None)
        )
    assert [r["page_index"] for r in page_clues(doc, "amount")] == [3, 4, 2, 1, 0]


def test_complete_calendar_precedes_plans_and_blank_stencils():
    doc = bundle("预计签订日期：2035年12月1日", "签订日期：年 月 日", "签署日期：2035 年 12 月 3 日")
    assert [r["page_index"] for r in page_clues(doc, "sign_date")] == [2, 1, 0]


def test_tax_after_price_does_not_bury_cross_line_price_below_a_blank():
    doc = bundle("合同金额", "合同总价", "合同价款", "人民币", "合同总价的 6.00 %")
    for i, text in enumerate(["税额 123.45 元", "", "壹万 10,000.00（税率 6%）", "2024.01.02"]):
        doc["document"]["pages"][i]["atoms"].append(dict(kind="line", text=text, polygon=[[1, 1]]))
    assert [row["page_index"] for row in page_clues(doc, "amount")] == [2, 1, 3, 4, 0]


def test_prior_installment_qualifier_is_not_overridden_by_later_tax():
    doc = bundle("预付 合同总价 1,200.00 元 含税", "合同价款", "人民币 1,200.00元 税率6%")
    assert [row["page_index"] for row in page_clues(doc, "amount")] == [2, 1, 0]


def test_split_price_links_only_to_the_authorized_page_label():
    doc = bundle("合同金额（大写）", "人民币", "预付合同金额", "合同价款")
    for i, page in enumerate(doc["document"]["pages"]):
        page["atoms"][0].update(atom_id=f"label{i}", reading_order=0)
        page["atoms"].append(
            dict(
                kind="line",
                text="1,234.00元，税率6%",
                reading_order=1,
                atom_id=f"value{i}",
                polygon=[[1, 1]] if i != 3 else None,
                parent_id="other" if i == 1 else None,
            )
        )
    rows = page_clues(doc, "amount")
    assert rows[0] == {"page_index": 0, "term": "合同金额", "context_atom": "label0"}
    assert all("context_atom" not in row for row in rows[1:])


def test_adjacent_price_receipt_never_returns_an_unobserved_value():
    from omniocr.review.clues import attach_price_hints

    doc = bundle("本合同总价人民币（大写）壹仟")
    lines = doc["document"]["pages"][0]["atoms"]
    lines[0].update(atom_id="a", reading_order=0, page_index=0, parent_id="body")
    lines.append(dict(lines[0], atom_id="b", reading_order=1, text="壹佰叁拾元整（￥1,130.00），税率13%"))
    assert page_clues(doc, "amount") == [
        {"term": "人民币", "page_index": 0, "context_atom": "a", "price_hint": True}
    ]
    a, b = (line.copy() for line in lines)
    attach_price_hints(doc, [b])
    attach_price_hints(doc, [a, dict(b, text="omitted")])
    attach_price_hints(doc, [dict(a, page_index=1), b])
    assert "price_hint" not in b
    attach_price_hints(doc, [b, a])
    assert b.pop("price_hint") == {"label_atom": "a", "value": "1130.00", "raw": "1,130.00"}
    lines[1]["parent_id"] = "other"
    attach_price_hints(doc, [a, b])
    assert "price_hint" not in b
    assert not page_clues(doc, "amount")[0].get("price_hint")


def test_draft_is_only_for_unambiguous_decimal_and_never_silently_repairs_digits():
    from omniocr.review.clues import split_price

    label = "人民币（大写）"
    assert split_price(label, "1， 230．00元") == {"raw": "1， 230．00", "value": "1230.00"}
    for line in (
        "12 300.00元",
        "1,20.00元",
        "1.00元至2.00元",
        "6.00%",
        "税额1,200.00元",
        "保证金 100.00元",
        "USD 100.00元",
        "100.00万元",
        "-100.00元",
        "100.00元（不含税）",
        "100.00元，税额13.00元",
        "100.00元至200元",
    ):
        assert split_price(label, line) is None
    for prefix in ["人民币", "大写", "违约金人民币大写", "预付人民币大写", "人民币大写（税率6%）"]:
        assert split_price(prefix, "100.00元") is None


def test_wrapped_service_digits_check_grouping_but_never_draft_a_suffix():
    from omniocr.review.clues import split_price, wrapped_digits

    title = "本合同价格为人民币（大写）壹拾贰万叁仟元整（￥12"
    first = {"text": title, "polygon": [[1, 1], [100, 1], [100, 11], [1, 11]]}
    second = {"text": "3，000.00）（含税）", "polygon": [[1, 20], [100, 20], [100, 30], [1, 30]]}
    for raw, expected in [("3，000.00", "agree"), ("3.000.00", "separator"), ("4,000.00", "mismatch")]:
        line = raw + "）（含税）"
        check = wrapped_digits(first, dict(second, text=line))
        assert check and check["status"] == expected
        assert check["tail"] == raw and check["computed"] == "123000.00"
        assert split_price(title, line) is None
    for text in ["3，000.00）（不含税）", "3,000.00）（含税），分期支付", "3,000.00）（含税），另计税费"]:
        assert wrapped_digits(first, dict(second, text=text)) is None
    assert wrapped_digits(dict(first, text="预付款" + title), second) is None
    assert wrapped_digits(dict(first, text=title.replace("仟", "任")), second) is None
    assert wrapped_digits(first, dict(second, parent_id="another")) is None
    assert wrapped_digits(first, dict(second, polygon=first["polygon"])) is None
    assert wrapped_digits(first, dict(second, polygon=[[1, 100], [100, 120]])) is None


def test_split_fen_needs_a_complete_fraction_and_a_gross_service_total():
    from omniocr.review.clues import wrapped_digits

    role = "2.1服务报酬总额为：人民币（大写）壹仟元整_（￥1000"
    first = dict(text=role + ".0", polygon=[[0, 0], [100, 10]], page_index=0)
    second = dict(text="0）（含税），其中，不含税价人民币玖佰元", polygon=[[0, 12], [100, 22]], page_index=0)
    check = wrapped_digits(first, second)
    assert check == dict(status="agree", head="￥1000.0", tail="0", words="壹仟元整", computed="1000.00")
    for tail, status in [("00", "agree"), ("09", "mismatch")]:
        check = wrapped_digits(dict(first, text=role + "．"), dict(second, text=tail + "）（含税）"))
        assert check and check["status"] == status
    for other in [
        dict(second, text="00）（含税）"),
        dict(second, text="0）（含税），其中，不含税价人民币3000元"),
        dict(second, text="0）（不含税）"),
        dict(second, text="0）（含税），分期支付"),
        dict(second, page_index=1),
    ]:
        assert not wrapped_digits(first, other, allow_unreadable=True)
    assert not wrapped_digits(dict(first, text="预付" + first["text"]), second)
    assert not wrapped_digits(dict(first, text=role + "."), second)


def test_expense_ceiling_remains_navigable_but_never_creates_a_total_draft():
    from omniocr.review.clues import attach_price_hints, split_price

    label = "（一）本项目费用限额为人民币（大写）壹仟"
    continuation = "贰佰元整（￥1,200.00元）（含税），服务"
    doc = bundle(label, "合同总金额：900元")
    doc["document"]["pages"][1]["atoms"][0].update(atom_id="total", page_index=1)
    lines = doc["document"]["pages"][0]["atoms"]
    lines[0].update(atom_id="a", reading_order=0, page_index=0, parent_id="body")
    lines.append(dict(lines[0], atom_id="b", reading_order=1, text=continuation))
    assert split_price(label, continuation) is None
    clues = page_clues(doc, "amount")
    assert clues[0]["page_index"] == 1
    assert clues[1]["price_limit"] and clues[1]["context_atom"] == "a"
    assert not clues[1].get("price_hint")
    hits = [a.copy() for a in lines]
    attach_price_hints(doc, hits)
    assert hits[0]["price_limit"] and not hits[1].get("price_hint")


def test_signing_clues_rank_original_and_planned_dates_after_current_document():
    doc = bundle(
        "原合同的签订日期：2024-01-01",
        "签署日期：2025-01-02（预计）",
        "签约日期：2024-01-01至2024-02-01",
        "本合同签订日期：2025-01-01，签订地点：苏州",
    )
    current, *others = page_clues(doc, "sign_date")
    assert current == {"page_index": 3, "term": "签订日期"}
    assert len(others) == 3 and all(clue["date_warning"] for clue in others)


def test_limit_warning_on_selection_is_local_and_does_not_create_a_draft():
    from omniocr.review.clues import attach_price_hints

    doc = bundle("预 算 上 限 人 民 币 （大 写）壹仟")
    lines = doc["document"]["pages"][0]["atoms"]
    lines[0].update(atom_id="a", parent_id="block", reading_order=0, page_index=0)
    tail = dict(lines[0], atom_id="b", reading_order=1, text="贰佰 元整 （ ￥ 1,200.00元）")
    lines.append(tail)
    selected = tail.copy()
    attach_price_hints(doc, [selected], drafts=False)
    assert selected == {**tail, "price_limit": True}
    for changes in ({"parent_id": "other"}, {"text": "合同总金额：￥1,200.00元"}, {"polygon": None}):
        lines[1] = {**tail, **changes}
        hit = lines[1].copy()
        attach_price_hints(doc, [hit], drafts=False)
        assert hit == lines[1]
    lines[1] = tail
    lines.insert(1, dict(tail, atom_id="aa", text="其他约定"))
    hit = tail.copy()
    attach_price_hints(doc, [hit], drafts=False)
    assert hit == tail


def test_clues_ignore_superseded_lines_and_do_not_bridge_removed_rows():
    doc = bundle("合同总价人民币（大写）壹仟", "合同金额：123元", "合同价款：123元")
    a, b, c = doc["document"]["pages"]
    line = a["atoms"][0]
    line.update(atom_id="a", reading_order=0)
    a["atoms"].extend(
        [
            dict(line, atom_id="b", reading_order=1, text="旧金额", attributes={"superseded_by": "c"}),
            dict(line, atom_id="c", reading_order=2, text="贰佰元整（￥1,200.00）"),
        ]
    )
    b["atoms"][0].update(atom_id="d", parent_id="old")
    b["atoms"].append(dict(atom_id="old", kind="block", attributes={"superseded_by": "new"}))
    c["render_artifact_id"] = "wrong"
    (clue,) = page_clues(doc, "amount")
    assert clue["page_index"] == 0 and "price_hint" not in clue and "context_atom" not in clue


def test_contract_number_clues_keep_references_after_current_number():
    doc = bundle("原合同编号：OLD-123", "《采购合同》（合同编号：OLD-456）", "本合同编号：EX-001")
    current, *others = page_clues(doc, "contract_no")
    assert current == {"page_index": 2, "term": "合同编号"}
    assert len(others) == 2 and all(clue["number_warning"] for clue in others)


def test_signature_slot_outranks_boilerplate_and_finds_exact_line():
    doc = bundle(*(["经签字人签字后生效"] * 7), "须取得授权代表签字", "签名：____")
    doc["document"]["pages"][7]["atoms"].append(
        dict(kind="line", atom_id="slot", reading_order=2, polygon=[[1, 1]], text="授权代表(签字)：")
    )
    top = page_clues(doc, "signer")[:2]
    assert {r["page_index"] for r in top} == {7, 8}
    assert next(r for r in top if r["page_index"] == 7)["context_atom"] == "slot"
    assert page_clues(bundle("授权代表：王明", "签署人：唐宁"), "signer")[0]["page_index"] == 1


def test_wrapped_fee_is_context_only_and_requires_the_printed_unit():
    from omniocr.review.clues import attach_price_hints

    doc = bundle("服务费用人民币伍万元整（￥50000")
    lines = doc["document"]["pages"][0]["atoms"]
    a = lines[0]
    a.update(atom_id="a", reading_order=0, page_index=0, parent_id="body")
    b = dict(a, atom_id="b", text="元），其中不含税金额为人民币肆万元整（￥40000元）。", reading_order=1)
    lines.append(b)
    assert page_clues(doc, "amount")[0].get("service_fee")
    x, y = a.copy(), b.copy()
    attach_price_hints(doc, [x])
    attach_price_hints(doc, [x, dict(y, text="omitted")])
    attach_price_hints(doc, [x, y], drafts=False)
    assert "service_fee" not in x
    attach_price_hints(doc, [x, y])
    assert x["service_fee"] == {"words": "伍万元整", "digits": "50000", "check": "match"}
    assert "price_hint" not in y and "wrapped_digits" not in x
    for head in ("预计", "预算", "预付", "30%合同价款，", "分期", "不含税"):
        a["text"] = head + x["text"]
        assert not page_clues(doc, "amount")[0].get("service_fee")
    a["text"] = x["text"].replace("50000", "50001")
    z = a.copy()
    attach_price_hints(doc, [z, y])
    assert z["service_fee"]["check"] == "mismatch"
    for change in ({"parent_id": "other"}, {"text": "0元）"}, {"polygon": None}):
        lines[1] = dict(b, **change)
        assert not page_clues(doc, "amount")[0].get("service_fee")


def test_current_invoice_clues_precede_void_and_referenced_invoices():
    doc = bundle("原发票号码：12345678", "发票号码：98765432（作废联）", "发票号码：00123456")
    assert [r["page_index"] for r in page_clues(doc, "invoice_no")] == [2, 0, 1]


def test_both_signature_slots_are_navigable_but_not_values():
    doc = bundle("双方签字或盖章后生效", "签署页")
    page = doc["document"]["pages"][1]
    for index, line in enumerate(["授权代表（签字）", "乙方代表（签字或盖章）：唐宁", "签字后归档"]):
        page["atoms"].append(
            dict(kind="line", atom_id=f"slot{index}", reading_order=index + 1, polygon=[[1, 1]], text=line)
        )
    clues = page_clues(doc, "signer")
    assert clues[0] == dict(
        page_index=1,
        term="签字",
        context_atom="slot0",
        signature_lines=[dict(term="签字", context_atom="slot0"), dict(term="签字", context_atom="slot1")],
    )
    assert clues[1] == dict(page_index=0, term="签字")
    page["atoms"][1]["polygon"] = None
    assert page_clues(doc, "signer")[0] == dict(page_index=1, term="签字", context_atom="slot1")
    del doc["page_artifacts"]["1"]
    assert page_clues(doc, "signer") == [dict(page_index=0, term="签字")]


def test_signature_page_heading_beats_mentions_and_limits_lines():
    doc = bundle("经授权代表签字后生效", "见签署页说明", "（签署页）")
    assert page_clues(doc, "signer")[0] == dict(page_index=2, term="签署页")
    doc["document"]["pages"][2]["atoms"].extend(
        dict(kind="line", atom_id=f"s{i}", reading_order=i + 1, polygon=[[1, 1]], text="签名：")
        for i in range(20)
    )
    assert len(page_clues(doc, "signer")[0]["signature_lines"]) == 4


def test_adjacent_price_rejects_qualified_suffix_and_clipped_amount():
    from omniocr.review.clues import split_price

    for line in (
        "100.00元，作为预付款",
        "100.00元（未税）",
        "100.00元/天",
        "100.00元—200元",
        "100.00元，另加税费",
        "100.00元，尾款另付",
        "100.00元，上限为200元",
        "100.00元，折后80元",
    ):
        assert split_price("合同总价人民币（大写）壹佰元整", line) is None
    for label in (
        "人民币（大写）壹仟元整（小写）1",
        "人民币大写壹仟元整（￥１２",
        "人民币（大写）壹仟元整（￥1,",
    ):
        assert split_price(label, "000.00元") is None


def test_adjacent_price_conflict_is_navigation_only_and_requires_both_lines():
    from omniocr.review.clues import attach_price_hints, split_price

    for words, status in [("壹仟", "mismatch"), ("壹任", "unreadable")]:
        doc = bundle("合同总价人民币（大写）" + words)
        lines = doc["document"]["pages"][0]["atoms"]
        lines[0].update(atom_id="a", page_index=0, reading_order=0)
        lines.append(dict(lines[0], atom_id="b", reading_order=1, text="壹佰叁拾元整（￥1,180.00）（含税）"))
        assert split_price(lines[0]["text"], lines[1]["text"]) is None
        clue = page_clues(doc, "amount")[0]
        assert clue == dict(page_index=0, term="人民币", context_atom="a", price_warning=status)
        a, b = [dict(line) for line in lines]
        attach_price_hints(doc, [b])
        attach_price_hints(doc, [a, b], drafts=False)
        assert "price_warning" not in b
        attach_price_hints(doc, [a, b])
        assert b["price_warning"] == status and "price_hint" not in b


def _date_doc(*lines):
    doc = bundle("")
    doc["document"]["pages"][0]["atoms"] = [
        dict(kind="line", polygon=[[1, 1]], text=text, atom_id=f"a{i}", reading_order=i, parent_id="p")
        for i, text in enumerate(lines)
    ]
    return doc


def test_signature_dates_are_separate_navigation_only_with_ocr_noise():
    doc = _date_doc(
        "法定代表人或授权代表", "印迹", "２０２５年 03 月 01 日", "授权代表（签字/签章）：", "2025年03月>2日"
    )
    links = [{"term": "月", "context_atom": a} for a in ("a2", "a4")]
    assert page_clues(doc, "sign_date") == [
        dict(page_index=0, date_context="signature", date_lines=links, **links[0])
    ]
    assert len(page_clues(_date_doc(*(["签字：", "2025年03月02日"] * 6)), "sign_date")[0]["date_lines"]) == 4


def test_signature_dates_respect_boundaries_and_explicit_labels():
    for key, value in (("parent_id", "other"), ("polygon", None)):
        doc = _date_doc("授权代表", "印迹", "2025年03月01日")
        doc["document"]["pages"][0]["atoms"][1][key] = value
        assert not page_clues(doc, "sign_date")
    assert not page_clues(bundle("签字", "2025年03月01日"), "sign_date")
    assert not page_clues(_date_doc("授权代表", "2025年03月??日"), "sign_date")
    assert not page_clues(_date_doc("授权代表", "截止2025年03月01日"), "sign_date")
    assert page_clues(_date_doc("签字", "2025年03月01日", "签订日期：2025年03月02日"), "sign_date") == [
        dict(page_index=0, term="签订日期")
    ]


def test_narrative_dates_are_warned_and_rank_after_explicit_dates():
    from omniocr.extraction.contract_date import date_warning

    for text in ("鉴于双方于2023年9月10日签订《原合同》", "甲乙双方2023年09月10签订服务合同"):
        doc = _date_doc(text)
        doc["document"]["pages"].append(
            dict(page_index=1, atoms=[dict(kind="line", polygon=[[1, 1]], text="签订日期：2025年03月01日")])
        )
        doc["page_artifacts"]["1"] = "render"
        assert date_warning(text)
        assert page_clues(doc, "sign_date") == [
            dict(page_index=1, term="签订日期"),
            dict(page_index=0, term="签订", context_atom="a0", date_warning=True, date_context="reference"),
        ]
    assert not date_warning("2025年02月01日 签订日期：2025年02月02日")
