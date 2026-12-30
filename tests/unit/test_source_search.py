from omniocr.api.source_search import find_sources


def test_source_excerpts_preserve_glyphs_and_omit_removed_and_failed():
    raw = "x" * 100 + "Straße ＡＢ１２" + "y" * 100
    line = {"atom_id": "l", "kind": "line", "text": raw}
    removed = {**line, "atom_id": "old", "attributes": {"superseded_by": "l"}}
    atoms = [
        removed,
        {**line, "atom_id": "nested", "parent_id": "old"},
        {**line, "kind": "block", "atom_id": "container"},
        {**line, "kind": "block", "atom_id": "paragraph", "attributes": {"text_unit": True}},
        *[{**line, "atom_id": str(i)} for i in range(14)],
    ]
    doc = {
        "pages": [
            {"page_index": 2, "outcome": "ok", "atoms": atoms},
            {"page_index": 0, "outcome": "failed", "atoms": [line]},
        ]
    }
    result = find_sources(doc, 3, "STRASSE ab12")
    assert result["total"] == 15 and len(result["hits"]) == 12 and result["pages_with_text"] == 1
    assert result["hits"][0] == {
        "page": 2,
        "atom_id": "paragraph",
        "before": "…" + "x" * 48,
        "match": "Straße ＡＢ１２",
        "after": "y" * 64 + "…",
    }
    tail = find_sources(doc, 3, "STRASSE ab12", 12)
    assert [hit["atom_id"] for hit in tail["hits"]] == ["11", "12", "13"]
    assert tail["total"] == 15 and tail["offset"] == 12
    assert not find_sources(doc, 3, "straßeab12")["hits"]


def test_contract_questions_retrieve_verbatim_terms_and_keep_contradictions():
    def line(i, text, **attrs):
        return dict(kind="line", text=text, atom_id=str(i), attributes=attrs)

    terms = [
        line(0, "付款方式"),
        line(1, "验收后十日内结清全部货款。"),
        line(2, "补充协议规定，须在开票后３０日内支付。"),
        line(3, "仅限签约当日付款。", superseded_by="1"),
        dict(line(4, "付款时点详见附件。"), parent_id="3"),
    ]
    d = {
        "pages": [
            dict(page_index=0, outcome="ok", atoms=terms),
            dict(page_index=1, outcome="failed", atoms=[line(5, "应在三天内付款。")]),
        ]
    }
    r = find_sources(d, 2, "什么时候付款？", mode="question")
    assert r["topic"] == "payment" and r["total"] == 3 and r["pages_with_text"] == 1
    assert [h["atom_id"] for h in r["hits"]] == ["1", "2", "0"]
    assert all(h["before"] + h["match"] + h["after"] == terms[int(h["atom_id"])]["text"] for h in r["hits"])
    assert r["hits"][2]["lead"] and not r["hits"][0]["lead"]
    assert not find_sources(d, 2, "什么时候付款？")["hits"]
    for question in ("保修期是多少", "Which law applies?", "保密和付款怎么约定"):
        assert not find_sources(d, 2, question, mode="question")["hits"]


def test_questions_pagination_and_partial_evidence():
    lines = ["The supplier must repair all defects under warranty."] * 13 + [
        "保修期自验收",
        "质保期" + "甲" * 400 + "。",
    ]
    d = {
        "pages": [
            dict(
                page_index=0,
                outcome="ok",
                atoms=[dict(kind="line", text=s, atom_id=str(i)) for i, s in enumerate(lines)],
            )
        ]
    }
    r = find_sources(d, 1, "How long is the warranty?", 12, mode="question")
    assert r["topic"] == "warranty" and r["total"] == 15 and r["offset"] == 12
    assert [h["atom_id"] for h in r["hits"]] == ["12", "13", "14"]
    assert [h["lead"] for h in r["hits"]] == [False, True, True]
    assert len(r["hits"][2]["after"]) <= 65
