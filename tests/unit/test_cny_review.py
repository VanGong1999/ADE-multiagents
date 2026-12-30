from tests.unit.test_crosscheck import doc

from omniocr.operations.crosscheck import crosscheck


def compare(a, b, *, right="E01", render="a"):
    left_doc, right_doc = doc("E04", *a), doc(right, *b)
    for data, digest in [(left_doc, "a"), (right_doc, render)]:
        data["pages"][0]["render_sha256"] = digest * 64
    return crosscheck(left_doc, right_doc)["pages"][0].get("cny_review")


PRICE = "服务费用人民币伍万元整（￥50000元）"
NET = "不含税金额为人民币肆万元整（￥40000元）"
PART = "支付原合同50%合同价款，即人民币贰万伍仟元整（￥25000.00元）"


def test_preserve_ambiguous_words_and_anchor_both_local_quotes():
    a = [PRICE[:-2].replace("万", "某"), "元），其中" + NET + "。", PART]
    b = [PRICE + "，其中" + NET + "。" + PART]
    report = compare(a, b)
    assert [r["cue"] for r in report["rows"]] == ["fee", "net", "percentage"]
    first, net, part = report["rows"]
    assert first["status"] == "single" and first["base"]["check"] == "unreadable"
    assert first["other"]["check"] == "match" and first["base"]["words"] == "伍某元整"
    assert net["status"] == part["status"] == "both"
    for row in report["rows"]:
        for side, lines in [("base", a), ("other", b)]:
            q = row[side]
            text = lines[int(q["atom_id"][1:])]
            assert text[slice(*q["span"])] == q["quote"]
            assert q["words"] in q["quote"] and q["digits"] in q["quote"]


def test_conflicts_and_duplicate_labels_are_not_votes():
    assert compare([PRICE], [PRICE.replace("伍", "陆")])["rows"][0]["status"] == "conflict"
    assert (
        compare([PRICE], [PRICE.replace("伍", "陆").replace("50000", "60000")])["rows"][0]["status"]
        == "conflict"
    )
    assert compare([PART], [PART.replace("50%", "60%")])["rows"][0]["status"] == "conflict"
    data = compare([PRICE, PRICE], [PRICE])
    assert len(data["rows"]) == 3 and all(r["status"] == "unpaired" for r in data["rows"])
    assert compare([PRICE], [PRICE], right="E04") is None
    assert compare([PRICE], [PRICE], render="b") is None
    assert compare([PRICE], [NET])["rows"][0]["status"] == "unpaired"


def test_no_partial_number_or_foreign_currency_and_bounded_output():
    for bad in [
        PRICE.replace("50000", "50,00"),
        PRICE.replace("元）", "万元）"),
        PRICE.replace("￥", "$"),
        PRICE[:-2],
    ]:
        assert compare([bad], [bad]) is None
    assert compare([PRICE[:-3], "0元）"], [PRICE[:-3], "0元）"]) is None
    report = compare([PRICE] * 30, [PRICE] * 30)
    assert report["limited"] and len(report["rows"]) <= 20
