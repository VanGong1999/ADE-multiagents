from types import SimpleNamespace as Obj

import pytest

from omniocr.intake.service import OptionsRejected
from omniocr.observability.deadletter import RerunRefused, replay_options
from omniocr.operations.template_route import catalog, decide, selected_options, vote


@pytest.mark.parametrize(
    "line,label",
    [
        ("采 购 合 同\n合 同 金 额：10", "purchase_contract"),
        ("CONTRACT No. X29\nParty A: A", "purchase_contract"),
        ("发票号码\n开票日期", "vat_invoice"),
        ("证书编号\n颁发单位", "certificate"),
        ("统一社会信用代码\n法定代表人", "business_license"),
        ("文号\n印发单位", "red_header_notice"),
        ("Receipt No\nSub Total", "purchase_receipt"),
        ("收据编号\n税率", "purchase_receipt"),
        ("名称 金额 价税合计 数量 姓名", None),
        ("甲方 乙方", None),
        ("合同号：HT-2026-23\n乙方：乙", "purchase_contract"),
        ("本协议编号：HT-0002\n签订日期：2026年5月16日", "purchase_contract"),
        ("原合同号：HT-0002\n甲方：甲", None),
        ("合同号段：HT-0002\n乙方：乙", None),
        ("采购合同 合同编号", None),
        ("发票号码\n开票日期\n证书编号", None),
        ("收据编号 收据编号 收据编号", None),
    ],
)
def test_identity_and_independent_cues(line, label):
    p = vote(0, line)
    assert p.label == label
    if "Sub Total" in line:
        assert p.matches[label] == 2


def rev(*pages):
    return Obj(
        pages=[
            Obj(
                page_index=i,
                outcome="failed" if line is None else "ok",
                atoms=[Obj(text=line or "", kind="line", reading_order=0, attributes={})],
            )
            for i, line in enumerate(pages)
        ]
    )


def test_contract_continuation_and_abstention():
    title = "合同编号：TEST01\n甲方：A公司"
    annex = "第 2 页 附件条款 Annex 2"
    route = decide(rev(title, annex))
    assert route.label == "purchase_contract" and route.pages[1].continuation
    assert "TEST01" not in route.model_dump_json()
    assert decide(rev(title, annex + " 发票代码")).reason == "NO_SIGNAL"
    assert decide(rev(title, "第3页 合同附件")).reason == "NO_SIGNAL"
    assert decide(rev(title, None)).reason == "FAILED_PAGE"
    assert decide(rev(title, title)).reason == "MULTIPLE_RECORDS"
    assert decide(rev(title, "收据编号\n商户")).reason == "MIXED_DOCUMENT"
    assert decide(rev(title + "\n发票号码\n价税合计")).reason == "AMBIGUOUS"
    with pytest.raises(ValueError, match="TEMPLATE_CATALOG_CHANGED"):
        selected_options({"template_catalog": "f" * 64}, route)
    with pytest.raises(RerunRefused, match="TEMPLATE_CATALOG_CHANGED"):
        replay_options({"auto_template": True, "template_catalog": "bad"})
    assert "template_catalog" not in replay_options({"auto_template": True, "template_catalog": catalog()})


def test_no_implicit_egress_or_user_pins(app):
    for options in [
        {"skills": {}},
        {"extractors": ["DS-CHAT"]},
        {"template_catalog": catalog()},
        {"schema": {"template": "purchase_contract"}},
        {"auto_template": "yes"},
    ]:
        with pytest.raises(OptionsRejected):
            app.ctx.intake.normalize_options({"auto_template": True, **options}, app.a.scope)


def test_incidental_invoice_and_tax_id_labels():
    assert vote(0, "采购合同\n甲方：A\n付款前须开具全额增值税发票给采购人。").label == "purchase_contract"
    assert vote(0, "设备采购供货合同\n乙方：B").label == "purchase_contract"
    assert vote(0, "发票号码：\n开票日期：\n统一社会信用代码/纳税人识别号：").label == "vat_invoice"
    assert vote(0, "采购合同\n乙方：B\n增值税普通发票\n开票日期").reason == "AMBIGUOUS"
    assert vote(0, "营业执照\n统一社会信用代码\n住所").label == "business_license"


def test_numbered_contract_pages_require_complete_order_and_no_new_record():
    first = "第 1 页 共 3 页\n合同编号：XX-123\n甲方：甲\n乙方：乙"
    second = "第2页共3页\n2.1 合同金额及付款条款"
    third = "第3页共3页\n备注：双方在采购合同签订后付款，甲方验收。"
    route = decide(rev(first, second, third))
    assert route.label == "purchase_contract"
    assert [p.link_basis for p in route.pages] == [None, "pagination", "pagination"]
    assert [p.continuation for p in route.pages] == [False, True, True]
    for other in (
        "合同编号：YY-123",
        "合同号：YY-123",
        "协议编号：ZZ-123",
        "采购合同",
        "发票号码：22",
        "收据编号",
        "合同书",
        "Contract No. XX",
    ):
        assert not decide(rev(first, second + "\n" + other, third)).label
    assert not decide(rev(first, second)).label
    assert not decide(rev(first, third, second)).label
    assert not decide(rev(first, second.replace("共3", "共4"), third)).label
    assert not decide(rev(first, "第2页共3页", third)).label
    assert not decide(rev(first, second, None)).label


def test_cover_requires_same_number_and_numbered_footers():
    cover = "政府采购合同\n合同名称：文具采购合同\n合同编号：XX-123\n-\n第1页-"
    body = "协议供货采购合同\n合同编号：XX-123\n采购人（甲方）：A\n供应商（乙方）：B\n-第2页-"
    end = "售后服务条款和签章\n-第3页-"
    route = decide(rev(cover, body, end))
    assert route.label == "purchase_contract" and route.pages[1].continuation
    assert [p.link_basis for p in route.pages] == ["cover", "same_number", "footer"]
    assert route.pages[0].matches == {"purchase_contract": 1}
    stamps = "采购人(盖章)：A\n供应商(盖章)：B\n" + end
    assert decide(rev(cover, body, stamps)).label == "purchase_contract"
    assert not decide(rev(cover, body, stamps.replace("：B", "：C"))).label
    assert "XX-123" not in route.model_dump_json()
    assert not decide(rev(cover, body.replace("XX-123", "xx-123"), end)).label
    assert not decide(rev(cover, body, end.replace("3", "4"))).label
    assert not decide(rev(cover, body, "合同编号：XX-123\n" + end)).label
    assert not decide(rev(cover, body, "发票号码\n开票日期\n" + end)).label


def test_footer_page_count_must_be_complete_and_consistently_placed():
    first = "合同编号：ZZ-123\n甲方：甲\n乙方：乙\n第1页共2页"
    second = "第二条 甲方的义务\n第 2 页 共 2 页"
    route = decide(rev(first, second))
    assert route.label == "purchase_contract" and route.pages[1].link_basis == "pagination"
    assert not decide(rev(first, "第2页共2页\n正文")).label
    assert not decide(rev(first, "第2页共2页\n" + second)).label
    assert not decide(rev(first, "合同编号：BB-125\n" + second)).label
    assert not decide(rev(first, second.replace("共 2", "共 3"))).label


def invoice_pages(title="货物明细（续）", unit="元", start=11, *, block=False):
    from tests.relations.helpers import HEADER, body, line, table
    from tests.relations.helpers import rev as build

    widths = [60, 260, 120, 120]
    second = [dict(c, text=f"金额（{unit}）") if c["text"] == "金额（元）" else c for c in HEADER]
    heading = line(1, 0, title, 50, 60)
    if block:
        heading = heading.model_copy(
            update=dict(kind="block", parent_id=None, granularity="block", attributes={"text_unit": True})
        )
    return build(
        [
            [
                line(0, 0, "发票号码：12345678 开票日期：2026年03月01日", 50, 80),
                *table(0, 0, 50, 530, widths, HEADER + body(2, 10)),
            ],
            [
                heading,
                *table(1, 0, 50, 90, widths, second + body(2, 3, first=start)),
                line(1, 1, "价税合计（小写）¥80.00", 50, 300),
            ],
        ]
    )


@pytest.mark.parametrize("block", [False, True])
def test_invoice_continuation_needs_consistent_grid_sequence_and_heading(block):
    from omniocr.operations.template_route import TemplateRoute

    route = decide(invoice_pages(block=block))
    assert route.label == "vat_invoice"
    assert route.pages[1].continuation and route.pages[1].link_basis == "invoice_table"
    assert "12345678" not in route.model_dump_json()
    assert TemplateRoute.model_validate_json(route.model_dump_json()) == route
    bad = route.model_dump()
    bad["pages"][1]["matches"] = {"vat_invoice": 2}
    with pytest.raises(ValueError):
        TemplateRoute.model_validate(bad)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"title": "手续费"},
        {"title": "Discontinued products"},
        {"title": "货物明细"},
        {"title": "发票号码：456 开票日期 货物（续）"},
        {"unit": "万元"},
        {"start": 1},
        {"start": 12},
    ],
)
def test_unrelated_or_ambiguous_invoice_tables_do_not_merge(kwargs):
    assert decide(invoice_pages(**kwargs)).label is None


@pytest.mark.parametrize(
    "changes,allowed",
    [
        ({"p0-tbl0-r2c0": "1d"}, True),
        ({"p0-tbl0-r2c0": "1d", "p0-tbl0-r3c0": "2e"}, False),
        ({"p0-tbl0-r2c0": "11"}, False),
        ({"p0-tbl0-r11c0": "10d"}, False),
        ({"p1-tbl0-r2c0": "11d"}, False),
        ({"p1-tbl0-r3c1": "发票号码：12345678"}, False),
        ({"p1-l1": "小计"}, False),
    ],
)
def test_invoice_chain_preserves_serial_source_and_requires_clean_boundary(changes, allowed):
    doc = invoice_pages()
    for page in doc.pages:
        page.atoms[:] = [
            a.model_copy(update={"text": changes[a.atom_id]}) if a.atom_id in changes else a
            for a in page.atoms
        ]
    assert (decide(doc).label == "vat_invoice") == allowed
    assert all(doc.atom_index()[aid].text == value for aid, value in changes.items())


def test_unrecognized_currency_qualifiers_cannot_disappear_during_header_matching():
    from omniocr.relations.continuation import find_continuations
    from omniocr.relations.table_header import resolve_all

    doc = invoice_pages(unit="港币")
    p = doc.pages[0]
    p.atoms[:] = [
        a.model_copy(update={"text": "金额（千美元）"}) if a.text == "金额（元）" else a for a in p.atoms
    ]
    models = resolve_all(doc.pages)
    assert models[0].columns[2] != models[1].columns[2]
    assert not find_continuations(doc, models)[0].linked
    assert decide(doc).label is None


def detailed_invoice(*, serial="I", party=True, bad="", next_number=11):
    from tests.relations.helpers import HEADER, body, line, table
    from tests.relations.helpers import rev as build

    names = [
        "购买方信息",
        "名称：甲公司 纳税人识别号：912345678901234567",
        "销售方信息",
        "名称：乙公司 纳税人识别号：913456789012345678",
    ]
    if bad == "foreign":
        names[2] = "担保方信息"
    if bad == "identity":
        names[1] = "发票号码：456"
    parties = (
        table(
            0,
            0,
            50,
            550 if bad == "overlap" else 130,
            [50, 230, 50, 230],
            [dict(row=0, col=i, text=t) for i, t in enumerate(names)],
        )
        if party
        else []
    )
    widths = [60, 260, 120, 120]
    data = body(2, 10)
    data[0]["text"] = serial
    if bad == "second":
        data[4]["text"] = "2d"
    if bad == "net":
        data[2]["text"] = "100.01"
    if bad == "tax":
        data[3]["text"] = "1 3.00"
    totals = ["合计金额：￥1,348.00", "合计税额：￥217.00", "价税合计（小写）：￥1,565.00"]
    if bad == "gross":
        totals[2] = "价税合计（小写）：￥1,565.01"
    if bad == "duplicate":
        totals.append(totals[1])
    return build(
        [
            [
                line(0, 0, "发票号码：12345678 开票日期：2026年03月01日", 50, 80),
                *parties,
                *table(0, 1, 50, 530, widths, HEADER + data),
            ],
            [
                line(1, 0, "货物明细（续）", 50, 60),
                *table(1, 0, 50, 90, widths, HEADER + body(2, 3, first=next_number)),
                *(line(1, i + 1, t, 50, 300 + i * 30) for i, t in enumerate(totals)),
            ],
        ]
    )


@pytest.mark.parametrize("party", [True, False])
def test_invoice_three_sums_can_support_an_unreadable_first_serial(party):
    from omniocr.operations.template_route import TemplateRoute

    doc = detailed_invoice(party=party)
    route = decide(doc)
    assert route.label == "vat_invoice"
    assert route.pages[1].link_basis == "invoice_reconciled"
    assert TemplateRoute.model_validate_json(route.model_dump_json()) == route
    assert "甲公司" not in route.model_dump_json()
    assert doc.atom_index()["p0-tbl1-r2c0"].text == "I"


def test_separate_party_grid_with_clean_numbers_still_detects_a_printed_discrepancy():
    route = decide(detailed_invoice(serial="1", bad="gross"))
    assert route.label == "vat_invoice" and route.pages[1].link_basis == "invoice_table"


@pytest.mark.parametrize(
    "kwargs",
    [{"bad": bad} for bad in ("second", "foreign", "identity", "overlap", "net", "tax", "gross", "duplicate")]
    + [{"serial": "2"}, {"serial": "11"}, {"serial": "①2"}, {"serial": "首期"}, {"next_number": 1}],
)
def test_unreadable_first_number_does_not_override_conflicts(kwargs):
    assert decide(detailed_invoice(**kwargs)).label is None


@pytest.mark.parametrize("bad", ["", "empty", "wide", "duplicate_id", "partial"])
def test_party_grid_before_vertical_ocr_is_not_a_second_detail_table(bad):
    from tests.relations.helpers import box

    doc = detailed_invoice()
    page = doc.pages[0]
    for ix, atom in enumerate(page.atoms):
        if atom.atom_id in {"p0-tbl0-r0c0", "p0-tbl0-r0c2"}:
            if bad == "partial" and atom.atom_id.endswith("c2"):
                continue
            x = atom.polygon[0][0]
            page.atoms[ix] = atom.model_copy(
                update=dict(
                    text="",
                    text_span=None,
                    attributes={**atom.attributes, "content": "empty" if bad == "empty" else "unread"},
                    polygon=box(x, 130, x + (50 if bad == "wide" else 10), 160),
                )
            )
        if bad == "duplicate_id" and atom.atom_id == "p0-tbl0-r0c3":
            page.atoms[ix] = atom.model_copy(
                update=dict(text="名称：乙公司 纳税人识别号：912345678901234567")
            )
    page.atoms[:] = [a for a in page.atoms if a.parent_id not in {"p0-tbl0-r0c0", "p0-tbl0-r0c2"}]
    assert (decide(doc).label == "vat_invoice") == (bad == "")


@pytest.mark.parametrize(
    "title,amount",
    [
        ("RECEIPT", "Total 350.00"),
        ("Receipt", "GRAND TOTAL: USD 1,235.80"),
        ("ＲＥＣＥＩＰＴ", "Ｔｏｔａｌ：３５０．００"),
        ("收 据", "总计：￥350.00"),
        ("收据", "含税合计 350.00元"),
    ],
)
def test_short_receipt_needs_both_title_and_amount(title, amount):
    text = f"{title}\nItem 3\n{amount}"
    assert vote(0, text).label == "purchase_receipt"
    assert vote(0, text + "\n合同编号：TEST01\n甲方：测试").reason == "AMBIGUOUS"
    route = decide(rev(text, text))
    assert route.reason == "MULTIPLE_RECORDS" and not route.label
    assert [p.label for p in route.pages] == ["purchase_receipt"] * 2


@pytest.mark.parametrize(
    "text",
    [
        "RECEIPT\nSubtotal 350.00",
        "Send receipt\nTotal 350.00",
        "Total 350.00\nReceipt",
        "Receipt\nTotal quantity 350",
        "Receipt\nTotal 350.00 kg",
        "Receipt\nTotal",
        "RECEIPT\nTotal 12,34.00",
        "收据\n总计 350人",
        "收据\n小计 300元",
        "RECEIPT\nTotal 350.00\nRECEIPT\nTotal 200.00",
    ],
)
def test_weak_or_conflicting_receipt_does_not_assign(text):
    assert vote(0, text).label is None
