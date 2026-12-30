"""Validate E09 line assembly against fixed TSV word boxes and untouched word evidence."""

from pathlib import Path
from types import SimpleNamespace

import pytest

from omniocr.engines.base import PageInput
from omniocr.engines.tesseract import TesseractCliProvider, parse_tsv

pytestmark = pytest.mark.contract


def words_tsv(words, gap=12, offset=0):
    header = "level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext\n"
    left, rows = 0, []
    for n, word in enumerate(words, 1):
        thin = word in {"-", "–", "—"}
        w = len(word) * 15
        top = (12 if thin else 0) + (offset if n > 1 else 0)
        rows.append(f"5\t1\t1\t1\t1\t{n}\t{left}\t{top}\t{w}\t{4 if thin else 30}\t90.2\t{word}\n")
        left += w + gap
    return (header + f"4\t1\t1\t1\t1\t0\t0\t0\t{left}\t30\t-1\t\n" + "".join(rows)).encode()


def provider_line(monkeypatch, raw, languages="eng", layout="page"):
    engine = TesseractCliProvider()
    monkeypatch.setattr("omniocr.engines.tesseract.shutil.which", lambda _: "test")
    monkeypatch.setattr(
        "omniocr.engines.tesseract.subprocess.run", lambda *a, **kw: SimpleNamespace(returncode=0, stdout=raw)
    )
    monkeypatch.setattr(engine, "version", lambda: "test")
    page = PageInput(Path("sample.png"), 1200, 300, 200, 0, "a" * 64, languages, layout=layout)
    result = engine.recognize(page, 2)
    assert result.raw_payload == raw
    assert result.observations[1:] == parse_tsv(raw.decode())[1:]
    return result.observations[0].text


@pytest.mark.parametrize(
    "line",
    [
        "Invoice: 00654",
        "Payee: North Ltd.",
        "Rate: 5% monthly",
        "Total: $1,020.50",
        "Phone: +44 (123) 452-8765",
        "Net (taxable) amount",
        "ACME, Inc. and Bell, Ltd.",
        "Due date: 2027-06-30",
        "No. 43 (final)",
        "Copies / Units / Fees",
        "Supply & Services",
        "Report 47 - copy 2",
        "Section 24 - 09",
        "Rate — revised",
        "Delivery; warehouse",
        "Pay now. Return later.",
    ],
)
def test_restore_visible_word_gaps(monkeypatch, line):
    assert provider_line(monkeypatch, words_tsv(line.split())) == line


@pytest.mark.parametrize(
    ("tokens", "expected"),
    [
        (["Tax", "1,", "320.50"], "Tax 1,320.50"),
        (["Price", "-", "609.22"], "Price-609.22"),
        (["Total:", "-809.00"], "Total: -809.00"),
        (["Fee", "$", "4.38"], "Fee$4.38"),
        (["Ref", "1.", "02"], "Ref 1.02"),
        (["Start", "19:", "32"], "Start 19:32"),
        (["Sign", "-", "$500"], "Sign-$500"),
        (["ID", "0001-", "02"], "ID 0001-02"),
        (["Swift", "AB/", "965"], "Swift AB/965"),
        (["Tax", "6", "%"], "Tax 6%"),
        (["Due", "USD", "9", "456"], "Due USD 9 456"),
        (["2023", "-", "07", "-", "21"], "2023-07-21"),
        (["合同", "编号:", "Order", "(new)"], "合同编号:Order(new)"),
        (["001", "=", "973"], "001=973"),
    ],
)
def test_keep_numeric_tokens_and_non_latin_text(monkeypatch, tokens, expected):
    assert provider_line(monkeypatch, words_tsv(tokens)) == expected


@pytest.mark.parametrize(("gap", "offset"), [(1, 0), (-4, 0), (57, 0), (12, 26), (10, -20)])
def test_reject_unproven_separator(monkeypatch, gap, offset):
    assert provider_line(monkeypatch, words_tsv(["Reference:", "456"], gap, offset)) == "Reference:456"


@pytest.mark.parametrize(
    ("language", "layout", "expected"),
    [
        ("eng", "page", True),
        ("eng", "line", True),
        ("eng", "amount", False),
        ("chi_sim+eng", "line", True),
        ("eng+chi_sim", "page", True),
        ("chi_sim", "page", False),
    ],
)
def test_request_fingerprint_policy_tracks_provider(monkeypatch, language, layout, expected):
    from omniocr.pipeline.runner import _spacing_version

    raw = words_tsv(["Line:", "42"])
    assert provider_line(monkeypatch, raw, language, layout) == ("Line: 42" if expected else "Line:42")
    opts = {"languages": language}
    assert _spacing_version("E09", opts, layout) == ("latin-word-gaps-v1" if expected else None)
    assert _spacing_version("E10", opts, layout) is None
    opts.update(languages="chi_sim", schema={"source": "template", "name": "purchase_contract"})
    assert _spacing_version("E09", opts) == "mixed-contract-v2"
