"""Compare independent OCR with embedded text in trusted local PDFs, without a remote service.

The optional HTML includes source text and filenames. Only aggregate counts go to stdout.
Run against original SDK result JSON, never a reviewed or mixed-engine transcript.
"""

from __future__ import annotations

import argparse
import hashlib
import html
import json
import os
import re
import unicodedata
from collections import Counter
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

import pypdfium2 as pdf

from omniocr.domain.ir import DocumentRevision

MIN_CHARS = 30
NUMBER = re.compile(r"[+−-]?\d+(?:[.,，．:/-]\d+)*(?:[%％])?")


def clean(value: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKC", value) if c.isalnum())


def windows(value: str) -> Counter[str]:
    return Counter(value[i : i + 3] for i in range(len(value) - 2))


@dataclass(frozen=True)
class Comparison:
    source: Path
    page: int
    layer: str
    ocr: str

    @property
    def counts(self) -> Counter[str]:
        ref = clean(self.layer)
        if len(ref) < MIN_CHARS:
            return Counter(excluded=1)
        left, right = windows(ref), windows(clean(self.ocr))
        a, b = Counter(NUMBER.findall(self.layer)), Counter(NUMBER.findall(self.ocr))
        return Counter(
            compared=1,
            reference=left.total(),
            observed=right.total(),
            shared=(left & right).total(),
            layer_numbers=a.total(),
            ocr_numbers=b.total(),
            shared_numbers=(a & b).total(),
            number_differences=int(a != b),
        )


def load(source: Path, result: Path, engine: str, seen: set[str]) -> list[Comparison]:
    data = json.loads(result.read_bytes())
    doc = DocumentRevision.model_validate(data["document"])
    with source.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    if digest != doc.source_sha256 or digest in seen:
        raise ValueError("Source digest mismatch or duplicated input")
    if data.get("status") != "succeeded" or {c.engine_id for c in doc.candidates} != {engine}:
        raise ValueError("Expected a successful, independent single-engine OCR run")
    if len({c.candidate_id for c in doc.candidates}) != len(doc.candidates):
        raise ValueError("Repeated candidate identifier")
    # Only committed text units contribute. An unselected repair candidate or
    # a child word must not count a second time against the embedded text.
    by_id = {c.candidate_id: c for c in doc.candidates}
    if any(c.page_index >= len(doc.pages) for c in doc.candidates):
        raise ValueError("Candidate page index mismatch")
    lines: dict[int, list[str]] = {}
    for page in doc.pages:
        for atom in sorted(page.atoms, key=lambda a: a.reading_order):
            if not atom.is_text_unit or not atom.text.strip():
                continue
            if (
                not atom.text_span
                or doc.text[slice(*atom.text_span)] != atom.text
                or not any(
                    by_id[key].page_index == page.page_index
                    and by_id[key].text == atom.text
                    and by_id[key].granularity == atom.granularity
                    for key in atom.candidate_ids
                )
            ):
                raise ValueError("Unverified OCR text unit")
            lines.setdefault(page.page_index, []).append(atom.text)
    if not lines:
        raise ValueError("No grounded OCR text units")
    comparisons = []
    with closing(pdf.PdfDocument(source)) as original:
        if len(original) != len(doc.pages) or set(lines) - set(range(len(original))):
            raise ValueError("Page count or index mismatch")
        for i, page in enumerate(doc.pages):
            if page.page_index != i or page.outcome != "ok":
                raise ValueError("Missing or failed page")
            with closing(original[i]) as raw, closing(raw.get_textpage()) as text:
                comparisons.append(
                    Comparison(source, i + 1, text.get_text_bounded(), "\n".join(lines.get(i, [])))
                )
    seen.add(digest)
    return comparisons


def ratio(c: Counter[str]) -> str:
    return f"{200 * c['shared'] / (c['reference'] + c['observed']):.1f}%" if c["reference"] else "—"


def highlight(text: str, extra: Counter[str]) -> str:
    """Highlight all possible locations on the side with extra occurrences."""
    parts: list[str] = []
    cursor = 0
    for m in NUMBER.finditer(text):
        if m[0] not in extra:
            continue
        parts.extend((html.escape(text[cursor : m.start()]), "<mark>", html.escape(m[0]), "</mark>"))
        cursor = m.end()
    parts.append(html.escape(text[cursor:]))
    return "".join(parts)


def render(rows: list[Comparison], engine: str, links: bool = False) -> str:
    total = sum((r.counts for r in rows), Counter())
    body = []
    for r in rows:
        c = r.counts
        title = html.escape(r.source.name)
        ref, ocr = Counter(NUMBER.findall(r.layer)), Counter(NUMBER.findall(r.ocr))

        def tokens(extra: Counter[str]) -> str:
            return "　".join(html.escape(k) + (f" ×{n}" if n > 1 else "") for k, n in extra.items()) or "—"

        status = "文字层过短" if not c["compared"] else "数字有差异" if ref != ocr else "未发现数字差异"
        link = (
            (
                f'<a href="{html.escape(r.source.as_uri())}#page={r.page}" target="_blank" '
                'rel="noreferrer">打开原件 ↗</a>'
            )
            if links
            else ""
        )
        body.append(f"""<details class="{"check" if ref != ocr or c["excluded"] else "same"}">
<summary><span>{title} · 第 {r.page} 页</span><b>{status}</b><strong>{ratio(c)}</strong></summary>
{link}<div><section><h3>PDF 文字层</h3><p>多出的数字　{tokens(ref - ocr)}</p>
<pre>{highlight(r.layer, ref - ocr) or "本页无文字层"}</pre></section>
<section><h3>{html.escape(engine)} 图像识别</h3><p>多出的数字　{tokens(ocr - ref)}</p>
<pre>{highlight(r.ocr, ocr - ref) or "本页无行读数"}</pre></section></div></details>""")
    return f"""<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy"
content="default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'">
<title>逐页核对 · 原文与 OCR</title><style>
body{{font:16px/1.65 system-ui;color:#132f38;background:#f4f7f7;max-width:1280px;
margin:36px auto;padding:0 24px}}
details{{margin:12px 0;background:white;border:1px solid #d8e1e1;border-radius:12px;padding:14px}}
summary, label{{cursor:pointer}} summary{{display:flex;align-items:center;gap:18px}}
summary span{{flex:1;overflow-wrap:anywhere}} summary:before{{content:'＋'}}
details[open] summary:before{{content:'−'}}
strong,a,header{{color:#086760}} b{{color:#42616a;font-size:14px}} .check b{{color:#974510}}
div{{display:grid;grid-template-columns:1fr 1fr;gap:24px}}section{{min-width:0}}
mark{{color:#79330b;background:#ffdea0;border-radius:3px}}
pre, section p{{white-space:pre-wrap;overflow-wrap:anywhere;font:15px/1.75 system-ui}}
section p{{padding:10px;background:#fff3df}} input:checked ~ .same{{display:none}}
</style><header>仅限本机 · 含原文，请勿对外分享</header>
<h1>逐页核对 · {len(rows)} 页</h1>
<p>可对照 {total["compared"]} 页，文字层过短 {total["excluded"]} 页。
可对照页中 {total["number_differences"]} 页数字有差异，文字片段重合度 {ratio(total)}。</p>
<p>按页统计连续三个字母、汉字或数字组成的片段，先规范化字符并去掉空白和标点。
重合度为双方共有片段次数的两倍除以双方总次数。文字层少于 30 个有效字符时不计。
数字单独按原样比较次数，保留标点和正负号。数量较多的一侧高亮该写法的所有位置，
无法仅凭次数判断哪一处有误。排版和换行也可能造成差异。重合度不能代表准确率。</p>
<input type="checkbox" id="focus"><label for="focus">只看数字有差异或文字层过短的页面</label>
{"".join(body)}</html>"""


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--pair", nargs=2, metavar=("PDF", "RESULT"), type=Path, action="append", required=True
    )
    parser.add_argument("--engine", choices=["E01", "E04", "E09"], default="E04")
    parser.add_argument("--html", type=Path)
    parser.add_argument("--local-links", action="store_true", help="Include local file URLs in private HTML")
    args = parser.parse_args()
    seen: set[str] = set()
    rows = [r for src, result in args.pair for r in load(src.resolve(), result, args.engine, seen)]
    if args.html:
        page = render(rows, args.engine, args.local_links)
        with os.fdopen(
            os.open(args.html, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf8"
        ) as out:
            out.write(page)
    print(json.dumps(dict(files=len(seen), pages=len(rows), **sum((r.counts for r in rows), Counter()))))


if __name__ == "__main__":
    main()
