"""Repaired regions retain the original observations but expose one current transcript."""

from omniocr.domain.transcript import transcript_atoms
from omniocr.exports.service import render_markdown, searchable_spec


def test_mixed_granularity_and_superseded_descendants() -> None:
    def atom(aid: str, kind: str, parent: str | None = None) -> dict:
        return dict(
            atom_id=aid,
            text=aid,
            kind=kind,
            granularity=kind,
            parent_id=parent,
            polygon=[[0, 0], [4, 0], [4, 5], [0, 5]],
            localization="aligned",
            attributes={},
        )

    old = atom("old", "line")
    old["attributes"]["superseded_by"] = "repair"
    atoms = [
        atom("old-word", "word", "old"),
        old,
        atom("original", "line"),
        atom("known-word", "word", "original"),
        atom("repair", "line"),
    ]
    page = dict(page_index=0, outcome="ok", render_artifact_id="render", atoms=atoms)
    bundle = dict(document=dict(pages=[page], document_id="doc", revision=1), fields=[])
    assert [a["atom_id"] for a in transcript_atoms(atoms)] == ["original", "known-word", "repair"]
    assert [w["text"] for w in searchable_spec(bundle)["pages"][0]["words"]] == ["known-word", "repair"]
    markdown = render_markdown(bundle).decode()
    assert "original" in markdown and "repair" in markdown and "old" not in markdown
    assert len(atoms) == 5 and old["attributes"]["superseded_by"] == "repair"


def test_partial_word_coordinates_retain_whole_line_or_report_gap() -> None:
    box = [[1, 1], [10, 1], [10, 5], [1, 5]]
    line = dict(
        atom_id="line", kind="line", granularity="line", localization="native", polygon=box, text="A B"
    )
    word = dict(
        atom_id="a",
        parent_id="line",
        kind="word",
        granularity="word",
        localization="native",
        polygon=box,
        text="A",
    )
    missing = dict(word, atom_id="b", polygon=None, text="B")
    page = dict(page_index=0, render_artifact_id="img", atoms=[line, word, missing])
    bundle = dict(document=dict(pages=[page]))
    spec = searchable_spec(bundle)
    assert spec["pages"][0]["words"] == [dict(text="A B", polygon=box)]
    assert spec["unplaced"] == 0
    line["polygon"] = None
    spec = searchable_spec(bundle)
    assert spec["pages"][0]["words"] == [dict(text="A", polygon=box)]
    assert spec["unplaced"] == 1
