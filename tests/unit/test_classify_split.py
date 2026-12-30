"""FR-21.4 split rules: half-open ranges, inherited continuation pages, ambiguity never merged."""

from omniocr.operations.classify import HEADING, PageClass, document_label, split


def pc(i, label=None, reason=None):
    return PageClass(i, label, 0.5 if label else 0.0, {}, reason)


def test_continuation_pages_inherit_and_ambiguity_stays_alone() -> None:
    pages = [
        pc(0, "invoice"),
        pc(1, reason="NO_SIGNAL"),
        pc(2, reason="AMBIGUOUS"),
        pc(3, "contract"),
        pc(4, "contract"),
        pc(5, "invoice"),
    ]
    r = [x.to_json() for x in split(pages)]
    assert [(x["start"], x["end"], x["label"]) for x in r] == [
        (0, 2, "invoice"),
        (2, 3, None),
        (3, 5, "contract"),
        (5, 6, "invoice"),
    ]
    assert r[0]["inherited_pages"] == [1] and r[1]["reason"] == "AMBIGUOUS" and r[1]["status"] == "unresolved"
    assert document_label(pages) == (None, "MIXED_DOCUMENT")


def test_leading_unlabelled_pages_are_not_guessed() -> None:
    r = split([pc(0, reason="NO_SIGNAL"), pc(1, reason="NO_SIGNAL"), pc(2, "invoice")])
    assert [(x.start, x.end, x.label) for x in r] == [(0, 2, None), (2, 3, "invoice")]
    assert document_label([pc(0, reason="NO_SIGNAL")]) == (None, "NO_SIGNAL")


def test_heading_patterns() -> None:
    for s in ("第一条 合同标的", "第3章 附则", "一、总则", "2.1 交付", "IV. Scope"):
        assert HEADING.match(s), s
    for s in ("2024年5月", "金额：100.00", "1234567", "20.00", "91.50", "1.23%", "3.01.2026", "3.14.15"):
        assert not HEADING.match(s), s


def test_aliases_do_not_dilute_or_multiply_the_field_signal():
    from types import SimpleNamespace as Obj

    from omniocr.operations.classify import classify_pages

    def schema(*labels):
        return Obj(leaves=lambda: [Obj(semantics=Obj(labels=ls)) for ls in labels])

    page = Obj(
        page_index=0,
        outcome="ok",
        atoms=[Obj(kind="line", attributes={}, text="合同金额（小写）", reading_order=0)],
    )
    rev = Obj(pages=[page])
    primary = schema(["金额"], ["甲方"])
    aliases = schema(["金额", "合同金额", "合同金额（小写）", "合同总价", "小写金额"], ["甲方"])
    a, b = [classify_pages(rev, {"contract": s})[0] for s in (primary, aliases)]
    assert a == b and a.score == 0.5
