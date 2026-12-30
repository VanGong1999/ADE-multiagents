"""Bilingual batch register. Values are literal strings, including numeric identifiers and amounts."""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any, Literal
from urllib.parse import quote

from omniocr.domain.ir import Atom
from omniocr.domain.source_readings import line_sources
from omniocr.domain.transcript import plain_units, transcript_atoms
from omniocr.exports.formats import (
    SHEET_CELL_CHARS,
    _cell_xml,
    _col,
    _tables,
    crossing_rows,
    package_xlsx,
    page_issues,
)
from omniocr.grounding.crossing_lines import crossing_lines
from omniocr.relations.table_header import TableModel, resolve
from omniocr.review.clues import page_clues, wrapped_digits
from omniocr.review.contract_numbers import number_sources

Language = Literal["zh-CN", "en"]
NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
MAX_CELLS = 180_000
MAX_TEXT_BYTES = 12 * 1024 * 1024


def _source_code(job: str, revision: int, page: int, atom: str | None = None) -> str:
    """Portable workbench fragment. No origin, credentials or executable workbook links."""
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", job) or not 0 < revision < 10**9 or not 0 <= page < 10**8:
        return ""
    if atom is None:
        return f"#/jobs/{job}/page/{revision}/{page}"
    encoded = _location_token(atom)
    return f"#/jobs/{job}/source/{revision}/{page}/{encoded}" if encoded else ""


def _location_token(text: str) -> str:
    if not text or len(text.encode("utf-16-le")) > 512 or re.search(r"[\x00-\x1f]", text):
        return ""
    encoded = quote(text, safe="!'()*")
    return encoded if len(encoded) <= 768 else ""


def _field_code(job: str, revision: int, index: int, name: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", job) or not 0 < revision < 10**9 or not 0 <= index < 10**9:
        return ""
    encoded = _location_token(name)
    return f"#/jobs/{job}/field/{revision}/{index}/{encoded}" if encoded else ""


def _styles() -> str:
    fills = "".join(
        f'<fill><patternFill patternType="solid"><fgColor rgb="FF{rgb}"/>'
        '<bgColor indexed="64"/></patternFill></fill>'
        for rgb in ("105D55", "EFF6F5", "FFF1D7", "DAF2E9", "E1ECFF")
    )
    styles = "".join(
        f'<xf numFmtId="49" fontId="{int(i == 2)}" fillId="{i}" borderId="0" xfId="0"'
        ' quotePrefix="1" applyNumberFormat="1" applyFill="1" applyAlignment="1">'
        '<alignment vertical="center" wrapText="1"/></xf>'
        for i in (0, 2, 3, 4, 5, 6)
    )
    return (
        f'<styleSheet xmlns="{NS}"><fonts count="2"><font><sz val="11"/><name val="Calibri"/></font>'
        '<font><b/><color rgb="FFFFFFFF"/><sz val="11"/><name val="Calibri"/></font></fonts>'
        '<fills count="7"><fill><patternFill patternType="none"/></fill>'
        '<fill><patternFill patternType="gray125"/></fill>'
        f'{fills}</fills><borders count="1"><border/></borders>'
        '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>'
        f'<cellXfs count="7"><xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>{styles}</cellXfs>'
        '<cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles></styleSheet>'
    )


@dataclass
class Limits:
    cells: int = 0
    size: int = 0

    def check(self, values: Sequence[str]) -> None:
        self.cells += len(values)
        if self.cells > MAX_CELLS or len(values) > 16384:
            raise ValueError("workbook exceeds cell limit")
        for value in values:
            if len(value.encode("utf-16-le")) > 2 * SHEET_CELL_CHARS:
                raise ValueError("workbook cell exceeds Excel text limit")
            self.size += len(value.encode())
            if self.size > MAX_TEXT_BYTES:
                raise ValueError("workbook exceeds text limit")


_READ_FAILURES = {
    "memory": (
        "内存不足",
        "Memory limit",
        "释放内存后单独重跑该文件，或降低分辨率。",
        "Free memory and retry this file alone, or lower the resolution.",
    ),
    "timeout": (
        "识别超时",
        "Timeout",
        "先查看后续重试结果。仍未识别时可拆分文件或换引擎。",
        "Check later attempts. If still unread, split the file or switch engines.",
    ),
    "limited": (
        "引擎限流",
        "Rate limited",
        "稍后检查重试结果，避免重复提交。",
        "Check the retry result later. Avoid duplicate uploads.",
    ),
    "unavailable": (
        "引擎不可用",
        "Engine unavailable",
        "检查模型服务是否启动，试读样张后再重跑。",
        "Check the service and test a sample before retrying.",
    ),
    "config": (
        "配置或版本异常",
        "Configuration or version issue",
        "核对模型版本和服务配置，再试读样张。",
        "Check the version and service settings, then test a sample.",
    ),
    "invalid": (
        "返回格式异常",
        "Invalid response",
        "用样张检查模型返回格式，必要时换引擎。",
        "Check the response format with a sample or switch engines.",
    ),
    "truncated": (
        "输出被截断",
        "Truncated output",
        "缩小识别范围或换用支持长输出的引擎。",
        "Use a smaller region or an engine that supports longer output.",
    ),
    "unsupported": (
        "不支持此输入",
        "Unsupported input",
        "检查页面大小和语言，换用支持此输入的引擎。",
        "Check page size and language, then select a compatible engine.",
    ),
    "rejected": (
        "引擎拒绝请求",
        "Request rejected",
        "核对模型服务的请求要求并试读样张。",
        "Check service requirements and test a sample.",
    ),
}


@dataclass
class Sheet:
    title: str
    widths: list[int]
    limits: Limits
    rows: list[str] = field(default_factory=list)

    def add(self, values: Sequence[Any], color: dict[int, int] | None = None) -> None:
        row = ["" if v is None else str(v) for v in values]
        self.limits.check(row)
        index = len(self.rows) + 1
        base = 2 if index == 1 else 1 if index % 2 == 0 else 3
        cells = "".join(
            _cell_xml(f"{_col(c)}{index}", v, (color or {}).get(c, base)) for c, v in enumerate(row)
        )
        self.rows.append(f'<row r="{index}" ht="28" customHeight="1">{cells}</row>')

    def xml(self) -> tuple[str, str]:
        cols = "".join(
            f'<col min="{i}" max="{i}" width="{w}" customWidth="1"/>' for i, w in enumerate(self.widths, 1)
        )
        end = f"{_col(len(self.widths) - 1)}{len(self.rows)}"
        return self.title, (
            f'<worksheet xmlns="{NS}"><sheetViews><sheetView workbookViewId="0">'
            '<pane xSplit="2" ySplit="1" topLeftCell="C2" activePane="bottomRight" state="frozen"/>'
            f"</sheetView></sheetViews><cols>{cols}</cols><sheetData>{''.join(self.rows)}</sheetData>"
            f'<autoFilter ref="A1:{end}"/></worksheet>'
        )


ZH = {
    "accepted": "已接受",
    "needs_review": "待核对",
    "provisional": "暂定",
    "missing": "缺失",
    "unsupported": "证据不足",
    "correct": "已更正",
    "reject": "已驳回",
    "accept": "已确认",
    "open": "待处理",
    "claimed": "已认领",
    "in_progress": "处理中",
    "awaiting_second_review": "待第二人复核",
    "current": "当前版本",
    "historical": "历史版本",
    "skipped": "暂未提取",
    "extracted": "已提取",
    "incomplete": "提取不完整",
    "match": "一致",
    "mismatch": "不一致",
    "unreadable": "无法比对",
}


REASONS = {
    "AMBIGUOUS_NUMBER": (
        "核对数字间空白、分栏和特殊数字",
        "Check digit spacing, columns and special numerals",
    ),
    "INVOICE_REFERENCE": (
        "请核对本票信息，勿误用原票或作废票的读数",
        "Check the current invoice against referenced or voided invoices",
    ),
    "INVOICE_QUANTITY_OVERLAP": (
        "数量格有重叠读数，请核对原图和行号",
        "Overlapping quantity readings. Check the image and row.",
    ),
    "INVOICE_NET_MISMATCH": ("明细不含税金额之和与合计金额不符", "Net line items differ from the net total"),
    "INVOICE_ROWS_INCOMPLETE": (
        "明细不完整或归属不清，核对原表",
        "Check incomplete or misaligned invoice items",
    ),
    "RECEIPT_CURRENCY_UNVERIFIED": ("总计币种未确认", "Total currency unverified"),
    "RECEIPT_HOLD": ("收据原文或复算异常，需复核", "Verify the receipt and its arithmetic"),
    "RECEIPT_ROW_UNCERTAIN": ("检查明细是否漏行或串列", "Check missing or misaligned items"),
    "RECEIPT_RATE_CONFLICT": ("税率与税额不符", "Check the tax rate and amount"),
    "DERIVATION_INVALIDATED": (
        "复核更改了输入，原计算已失效",
        "Review changed an input. Calculation withdrawn.",
    ),
    "DERIVATION_WITHHELD": ("输入不可见，计算已隐藏", "Calculation hidden because inputs are unavailable"),
    "DERIVATION_MISMATCH": ("票面读数与复算不符", "Printed and computed values disagree"),
    "AMOUNT_FRAGMENTED_DIGITS": (
        "金额数字之间有空白，可能来自不同栏。请核对原图后更正或驳回",
        "Spaces may separate columns. Check the original digits before correcting or rejecting.",
    ),
    "AMOUNT_CLAUSE_CONTINUES": (
        "金额条款尚未结束，请查看下一行的税费和付款条件",
        "Check the next line for tax or payment terms before confirming this amount.",
    ),
    "CNY_WORDS_ONLY": (
        "仅按大写换算，请核对原文及含税标记",
        "Verify the written total and tax-inclusive label. No numeric pair.",
    ),
    "AMOUNT_FORM_REVIEW": (
        "金额前有填空线，请对照原图核实首位数字",
        "Form line before amount. Check the first digit against the source.",
    ),
    "DATE_MIXED_SEPARATORS": (
        "签署日期分隔符不一致，请核对原图",
        "Check the mixed date separators against the original",
    ),
    "DATE_SEPARATOR_MISSING": (
        "日期缺一个分隔点，请核对八位原文",
        "Verify all eight digits of the compact date",
    ),
    "DATE_STENCIL_REVIEW": ("日期含填空线，请核查原图", "Check date against the original form"),
    "CNY_WORDS_WRAPPED": ("大写金额分两行，请核对两段原文", "Check both parts of the written amount"),
    "CNY_CURRENCY_WRAP": (
        "货币符号在上一行，请核对数字起点",
        "Check the currency mark on the preceding line",
    ),
    "CNY_TAX_MARKER_SEPARATE": (
        "含税标记单列，请核对所属金额",
        "Verify which amount the separate tax label belongs to",
    ),
    "CNY_AGREEMENT_SCOPE": (
        "核对协议费用总额、两处金额和税务说明，不可直接采纳",
        "Check the fee scope, figures, written amount and tax terms before correction",
    ),
    "CNY_SERVICE_SCOPE": (
        "含税服务费仅见大写，请核对服务范围和未税金额",
        "Check service scope and net price against the written gross total",
    ),
    "CNY_VARIANT_WORDS": (
        "跨行大写中有一个非标准数字，须核对原文",
        "Verify the mixed written numeral on both lines",
    ),
    "CNY_COST_SCOPE": ("核对总价包含的费用及下一行条款", "Check included costs and the next line"),
    "CNY_NET_CONTINUATION": ("下一段为未税金额，请核对税额", "Check tax in the following net clause"),
    "CNY_TAX_MISMATCH": ("不含税价与税额之和不等于总价", "Net plus tax differs from the printed total"),
    "CNY_WORDS_MISMATCH": ("大小写金额不同，请对照原图", "Check the conflicting written and numeric amounts"),
    "CNY_WORDS_UNREADABLE": ("无法比对大小写金额，请核对原图", "Check both amounts against the image"),
    "AMOUNT_PREFIX_AMBIGUOUS": ("金额前缀不清，核对币种和数字", "Check unclear currency sign and digits"),
    "AMOUNT_DIGIT_COUNT_MISMATCH": ("疑似金额漏位，核对首位和币种", "Check the leading digit and currency"),
    "OCR_SOURCE_CONFLICT": ("同页识别来源存在分歧", "Recognition sources disagree"),
    "AMOUNT_PRICING_FORMULA": (
        "计价条款待核对，不能直接作为总价",
        "Check the pricing basis before recording a total",
    ),
    "CONTRACT_SIGNING_ROLE": ("核对签署人姓名和所属方", "Check the signatory and party"),
    "OCR_NUMBER_CONFLICT": ("不同识别来源的数字不一致", "Numbers differ between sources"),
    "OCR_OVERLAPPING_ROW": ("核对跨栏重叠读数", "Check overlapping rows across columns"),
    "OCR_OVERLAPPING_NUMBER": ("跨栏读数含数字分歧", "Check digits in overlapping rows"),
    "SOURCE_ROW_GAP": (
        "前面有未提取的表格行，已保留原行号",
        "Earlier rows skipped, source row numbers preserved",
    ),
    "FIELD_NOT_FOUND": ("未找到字段，检查原图", "Field missing, check the image"),
    "LEADING_GLYPH_DROPPED": ("读数开头有字符未计入", "Leading glyph omitted"),
    "ALTERNATIVES_TRUNCATED": ("候选列表已截断，请核对全文", "Check additional readings in the full text"),
    "ALTERNATIVE_FORMAT": ("其他候选格式异常，请核对原件", "Check other readings against the original"),
    "IDENTIFIER_FORMAT": ("核对编号前缀及分隔符", "Check identifier prefixes and separators"),
    "DIGITS_EXPECTED": ("应为纯数字，请核对字形", "Expected digits only"),
    "DATE_INVALID": ("日期无效，请核对年月日", "Check the invalid calendar date"),
    "DATE_ISOLATED_HEADING": ("先核对单独列出的签署日期", "Check the standalone signing date first"),
    "DATE_SEPARATOR_VARIANT": ("日期分隔符异常，请核对原件", "Unusual date separator. Check the original."),
    "DATE_UNPARSEABLE": ("核对日期格式", "Check date format"),
    "CONTRACT_NUMBER_PARTY_ONLY": (
        "请核对单方编号是否为合同编号",
        "Check whether this party’s reference is the contract number.",
    ),
    "DATE_SIGNATORY_ONLY": (
        "请核实单方签署日期是否适用于整份合同",
        "Check whether this party's signing date applies to the entire contract.",
    ),
    "DATE_PRECISION_MONTH": ("仅识别到年月，勿补日", "Month precision only. Do not infer the day."),
    "CONSTRAINT_PATTERN": ("核对模板指定格式", "Check the template pattern"),
    "FIELD_CONFLICT": ("字段候选值不一致", "Field candidates disagree"),
    "CRITICAL_FIELD_REQUIRES_REVIEW": ("关键字段需人工确认", "Critical field requires review"),
}


ColumnKey = tuple[str, str, str]
SummaryRow = tuple[list[Any], dict[ColumnKey, tuple[str | None, str, int]]]


def _headings(table: dict[str, Any], cells: list[dict[str, Any]]) -> TableModel | None:
    """Only derive headings for bounded, unambiguous physical grids."""
    attrs = table.get("attributes", {})
    if attrs.get("irregular") or attrs.get("straddling_lines") or attrs.get("grid_agreement") is False:
        return None
    rows, cols = attrs.get("rows"), attrs.get("cols")
    if (
        type(rows) is not int
        or type(cols) is not int
        or not (0 < rows <= 4096 and 0 < cols <= 512 and rows * cols <= 100000)
    ):
        return None
    area = 0
    for cell in cells:
        a = cell["attributes"]
        r, c, rs, cs = a.get("row"), a.get("col"), a.get("row_span", 1), a.get("col_span", 1)
        if a.get("content") == "conflict" or any(type(v) is not int for v in (r, c, rs, cs)):
            return None
        if not (0 <= r < r + rs <= rows and 0 <= c < c + cs <= cols):
            return None
        area += rs * cs
        if area > rows * cols:
            return None
    if area != rows * cols:
        return None
    model = resolve(Atom.model_validate(table), [Atom.model_validate(c) for c in cells])
    return None if model.problems else model


class BatchWorkbook:
    """Append one document at a time without retaining page images or whole revision bundles."""

    def __init__(
        self, locale: Language, *, include_table_cells: bool = False, include_ocr_conflicts: bool = False
    ):
        self.zh = locale == "zh-CN"
        self.limits = Limits()
        self.columns: dict[ColumnKey, None] = {}
        self.overview: list[SummaryRow] = []
        self.record_columns: dict[ColumnKey, None] = {}
        self.records: list[SummaryRow] = []
        self.item_columns: dict[ColumnKey, None] = {}
        self.items: list[SummaryRow] = []

        def sheet(en: str, zh: str, widths: list[int], english: str, chinese: str) -> Sheet:
            tab = Sheet(zh if self.zh else en, [8, 32, *widths], self.limits)
            tab.add(self.header(chinese, english))
            return tab

        self.issue_numbers: list[str] = []
        self.issues = sheet(
            "Page issues",
            "异常页面",
            [12, 17, 12, 16, 38, 48, 32],
            "Revision|Version|Physical page|Outcome|Reason code|Next step|Job ID",
            "版本号|版本状态|物理页|页面状态|原因代码|处理建议|任务 ID",
        )
        self.unassigned = sheet(
            "Unassigned lines",
            "跨格原文",
            [12, 17, 10, 15, 26, 52, 32, 28, 40],
            "Revision|Version|Page|Table|Overlapping cells|Unassigned text|Line ID|Status|Job ID",
            "版本号|版本状态|物理页|表格|重叠单元格|未分配原文|原文行 ID|核对提示|任务 ID",
        )
        self.table_cells = (
            sheet(
                "Table cells",
                "表格单元格",
                [12, 17, 10, 15, 12, 12, 12, 17, 40, 36, 14, 34, 40],
                "Revision|Version|Page|Table|Cell|Row span|Col span|Reading status|Original reading|"
                "Heading path (verify)|Unit (verify)|Cell ID|Job ID",
                "版本号|版本状态|物理页|表格|位置|占用行数|占用列数|读数状态|原始读数|"
                "表头路径（须核对）|单位（须核对）|单元格 ID|任务 ID",
            )
            if include_table_cells
            else None
        )
        self.numbers = sheet(
            "Party contract IDs",
            "各方合同编号",
            [12, 15, 28, 14, 26, 35, 12, 30, 22, 40],
            "Revision|Version|Field|Party|Source label|Original reading (verify)|Page|Atom|Decision|Job ID",
            "版本|版本状态|字段|归属|原文标签|原始读数（须核对）|物理页|原文锚点|字段审核决定|任务 ID",
        )
        self.lookup = sheet(
            "Field lookup",
            "缺失字段定位",
            [12, 24, 14, 28, 72, 40, 40],
            "Revision|Field|Possible page|Search term|Review guidance only|Review ID|Job ID",
            "版本|字段|可能相关页|搜索词|核对提示（仅供定位）|审核 ID|任务 ID",
        )
        self.wrapped = sheet(
            "Split amount review",
            "跨行金额核对",
            [12, 12, 31, 19, 19, 36, 33, 40, 40, 40, 40],
            "Revision|Page|Review only|First fragment|Next fragment|Original words|"
            "From words only (not extracted)|First atom|Next atom|Review ID|Job ID",
            "版本|物理页|仅供核对|首行片段|续行片段|大写原文|"
            "大写独立换算（非提取值）|首行 ID|续行 ID|审核 ID|任务 ID",
        )
        self.details = sheet(
            "Fields",
            "字段明细",
            [27, 17, 26, 29, 26, 14, 14, 24, 18, 46, 18, 38, 24, 40, 52],
            "Field|Status|Current value|Source raw|Source normalized|Unit|Type|"
            "Provenance|Decision|Reason codes|Original CNY check|Amount in words|Converted CNY|Decision ID|"
            "Field code (paste in Job center)",
            "字段|状态|当前值|原始读数|原始规范化值|单位|类型|来源|审核决定|原因代码|"
            "原文大小写核对|大写原文|大写换算（元）|决定 ID|字段定位码（粘贴到任务中心）",
        )
        self.queue = sheet(
            "Pending",
            "待审核",
            [30, 23, 48, 44, 28, 40],
            "Target|Status|Review guidance|Reason codes|Source atom|Review ID",
            "目标|状态|核对提示|原因代码|原文锚点|审核项 ID",
        )
        self.refs = sheet(
            "Evidence",
            "证据定位",
            [25, 19, 12, 27, 16, 19, 48, 40, 42, 52],
            "Field|Evidence role|Page|Atom|Granularity|Localization|Polygon (source px)|"
            "Candidate ID|Artifact ID|Source code (paste in Job center)",
            "字段|证据用途|物理页|原文锚点|粒度|定位方式|多边形（原图像素）|候选 ID|材料 ID|"
            "原文定位码（粘贴到任务中心）",
        )
        self.conflicts = (
            sheet(
                "OCR conflicts",
                "OCR 分歧",
                [12, 12, 19, 22, 30, 46, 21, 46, 22, 30, 42, 32, 32, 26, 52],
                "Revision|Page|Review status|Check|Line ID|Document line|Source|Reading|Reading scope|"
                "Candidate ID|Candidate polygon (source px)|Review ID|Job ID|Engine version|"
                "Source code (paste in Job center)",
                "版本号|物理页|审核状态|核对范围|原文锚点|文档行|来源|来源读数|读数范围|"
                "候选 ID|候选多边形（原图像素）|审核 ID|任务 ID|引擎版本|原文定位码（粘贴到任务中心）",
            )
            if include_ocr_conflicts
            else None
        )
        self.has_sources = False
        self.sources = sheet(
            "First pass",
            "首读来源",
            [12, 18, 14, 30, 29, 20, 20, 42],
            "Revision|Version|Physical page|OCR coverage|Sources with readings|Failed|Empty output|Job ID",
            "版本号|版本状态|物理页|OCR 覆盖|有读数的来源|识别失败|返回空结果|任务 ID",
        )
        self.failure_details = sheet(
            "First pass failures",
            "首读失败原因",
            [12, 18, 14, 32, 32, 72, 42, 42],
            "Revision|Version|Physical page|Failed engine|Reason|Next step|Sources with readings|Job ID",
            "版本号|版本状态|物理页|失败引擎|首读失败原因|处理建议|有读数的来源|任务 ID",
        )
        self.versions = sheet(
            "Versions",
            "版本记录",
            [12, 18, 40, 40, 68, 40, 68],
            "Revision|Version|Job ID|Document ID|Revision SHA-256|Export ID|File SHA-256",
            "版本号|版本状态|任务 ID|文档 ID|版本 SHA-256|导出 ID|文件 SHA-256",
        )

    def header(self, zh: str, en: str) -> list[str]:
        return (("序号|文件名|" + zh) if self.zh else ("No.|Filename|" + en)).split("|")

    def label(self, value: str) -> str:
        return ZH.get(value, value) if self.zh else value.replace("_", " ").capitalize()

    def append(
        self,
        meta: dict[str, Any],
        bundle: dict[str, Any],
        pending: list[tuple[str | None, str, list[Any], str | None, str]],
        current: bool,
        readings: list[dict[str, Any]] | None = None,
    ) -> None:
        prefix = [len(self.overview) + 1, meta["source_filename"]]
        self.versions.add(
            [
                *prefix,
                meta["revision"],
                self.label("current" if current else "historical"),
                meta["job_id"],
                meta["document_id"],
                meta["revision_sha256"],
                meta["export_id"],
                meta["sha256"],
            ]
        )
        identity = [*prefix, meta["revision"], self.label("current" if current else "historical")]
        issues = page_issues(bundle)
        self.issue_numbers.append(", ".join(str(p["page_number"]) for p in issues))
        for issue in issues:
            code = issue["reason"]
            if code in {"IMAGE_TOO_LARGE", "PIXEL_BUDGET_EXCEEDED"}:
                tip = "缩小该页或分区导出" if self.zh else "Resize this page or export it in sections"
            elif code in {"DOCUMENT_PIXEL_BUDGET_EXCEEDED", "RENDER_TIME_BUDGET_EXCEEDED"}:
                tip = "按章节拆分后重新上传" if self.zh else "Split by chapter and upload again"
            else:
                tip = "对照原件并查看处理步骤" if self.zh else "Check the source and processing timeline"
            state = issue["outcome"]
            if self.zh:
                state = {"failed": "失败", "partial": "部分完成", "skipped": "已跳过"}[state]
            self.issues.add([*identity, issue["page_number"], state, code, tip, meta["job_id"]], {5: 4})
        self._table_rows(identity, meta["job_id"], bundle["document"]["pages"])
        if readings:
            self.has_sources = True
            for page in readings:
                sources = page["readings"]
                for eid in page["failed"]:
                    reason = page.get("failure_reasons", {}).get(eid)
                    if reason in _READ_FAILURES:
                        zh, en, zh_tip, en_tip = _READ_FAILURES[reason]
                        self.failure_details.add(
                            [
                                *identity,
                                page["page_index"] + 1,
                                eid,
                                zh if self.zh else en,
                                zh_tip if self.zh else en_tip,
                                ", ".join(sources),
                                meta["job_id"],
                            ],
                            {6: 4},
                        )
                n = sum(eid != "PDF_TEXT" for eid in sources)
                if page["dual"]:
                    status = "双 OCR" if self.zh else "Dual OCR"
                elif n >= 2:
                    status = "独立性未确认" if self.zh else "Independence unconfirmed"
                elif n:
                    status = "单路 OCR" if self.zh else "Single OCR"
                elif sources:
                    status = "仅文字层" if self.zh else "PDF text only"
                else:
                    status = "无有效读数" if self.zh else "No usable readings"
                colors = {i: 4 for i, k in ((7, "failed"), (8, "empty")) if page[k]}
                if not sources or (n >= 2 and not page["dual"]):
                    colors[5] = 4
                self.sources.add(
                    [
                        *identity,
                        page["page_index"] + 1,
                        status,
                        ", ".join(sources),
                        ", ".join(page["failed"]),
                        ", ".join(page["empty"]),
                        meta["job_id"],
                    ],
                    colors,
                )
        else:
            self.sources.add(
                [*identity, None, "无记录" if self.zh else "Unavailable", None, None, None, meta["job_id"]],
                {5: 4},
            )
        if current and self.conflicts is not None:
            self._conflict_rows(prefix, meta, bundle, pending)
        open_fields = {
            target: rid for target, _, _, _, rid in pending if target and target.startswith("field:")
        }
        states = {}
        for target, status, reasons, atom, review_id in pending:
            states[target] = status
            guidance = (" · " if self.zh else " / ").join(
                pair[0 if self.zh else 1]
                for code, pair in REASONS.items()
                if code in reasons and code != "CRITICAL_FIELD_REQUIRES_REVIEW"
            )
            if not guidance:
                guidance = (
                    REASONS["CRITICAL_FIELD_REQUIRES_REVIEW"][0 if self.zh else 1]
                    if "CRITICAL_FIELD_REQUIRES_REVIEW" in reasons
                    else ("查看审核项及原图" if self.zh else "Inspect the review and source image")
                )
            self.queue.add(
                [*prefix, target, self.label(status), guidance, ", ".join(reasons), atom, review_id],
                {3: 6 if status == "awaiting_second_review" else 4},
            )
        scalar: dict[ColumnKey, tuple[str | None, str, int]] = {}
        record_rows: dict[str, SummaryRow] = {}
        if split := bundle.get("split"):
            for segment in split["ranges"]:
                path = f"records[{segment['index']}]"
                state = (
                    "skipped"
                    if segment["template"] is None
                    else ("incomplete" if segment["failures"] else "extracted")
                )
                row: SummaryRow = (
                    [
                        *prefix,
                        meta["revision"],
                        self.label("current" if current else "historical"),
                        segment["index"] + 1,
                        segment["start"] + 1,
                        segment["end"],
                        segment["template"],
                        self.label(state),
                        segment["fields"],
                        path,
                        split["source_revision"],
                    ],
                    {},
                )
                self.records.append(row)
                record_rows[path] = row
        item_rows: dict[str, SummaryRow] = {}
        item_pages: dict[str, set[int]] = {}
        fields = bundle["fields"]
        # Match the workbench transcript. A visual-only citation cannot identify a text line.
        pages = {
            page["page_index"]: page
            for page in bundle["document"]["pages"]
            if "page_index" in page and page.get("outcome") != "failed"
        }
        units: dict[int, set[str]] = {}

        def evidence_code(ev: dict[str, Any]) -> str:
            number = ev["page_index"]
            if number not in pages:
                return ""
            if number not in units:
                active = transcript_atoms(pages[number].get("atoms", []))
                units[number] = {a["atom_id"] for a in plain_units(active) if a.get("page_index") == number}
            atom = ev.get("atom_id")
            return _source_code(
                meta["job_id"], meta["revision"], number, atom if atom in units[number] else None
            )

        for index, f in enumerate(fields):
            name = f["name"]
            review = f.get("review") or {}
            decision = review.get("decision")
            status = states.get("field:" + name) or decision or f["disposition"]
            style = (
                6
                if status == "awaiting_second_review"
                else 5
                if status in ("correct", "accept", "accepted")
                else 4
            )
            value = f.get("normalized")
            words = f.get("cny_check") or {}
            if (
                current
                and not decision
                and not value
                and not f.get("raw")
                and not f.get("evidence")
                and f["disposition"] in ("missing", "unsupported")
                and name in {"contract_no", "amount", "party_a", "party_b", "sign_date", "signer"}
                and (lookup_id := open_fields.get("field:" + name))
            ):
                self._lookup_rows(prefix, meta, bundle, name, lookup_id)
            if (
                current
                and not decision
                and not value
                and not f.get("raw")
                and name == "amount"
                and f.get("unit") == "CNY"
                and f.get("type") in ("money", "number")
                and f["disposition"] in ("missing", "unsupported", "needs_review")
            ):
                for target, _, _, _, rid in pending:
                    if target == "field:amount":
                        self._wrapped_rows(prefix, meta, bundle, rid)
                        break
            if name == "contract_no" or name.endswith(".contract_no"):
                for atom_id, source in number_sources(bundle, f).items():
                    is_a = source["party"] == "party_a"
                    party = ("甲方" if is_a else "乙方") if self.zh else ("Party A" if is_a else "Party B")
                    self.numbers.add(
                        [
                            *identity,
                            name,
                            party,
                            source["label"],
                            source["raw"],
                            source["page_index"] + 1,
                            atom_id,
                            decision,
                            meta["job_id"],
                        ]
                    )
            pair = review.get("amount_pair")
            if pair:
                words = {
                    "status": "match",
                    "raw": pair["words"],
                    "computed": pair["value"],
                    "citation": pair["words_citation"],
                }
            self.details.add(
                [
                    *prefix,
                    name,
                    self.label(status),
                    value,
                    review.get("source_raw", f.get("raw")),
                    review.get("source_normalized", value),
                    f.get("unit"),
                    f.get("type"),
                    (f.get("provenance") or {}).get("kind"),
                    decision,
                    ", ".join(f.get("reasons", [])),
                    self.label(words.get("status", "")),
                    words["raw"] + "\n" + words["continuation"]["raw"]
                    if words.get("continuation")
                    else words["raw"] + "\n" + words["ending_raw"]
                    if "ending_raw" in words
                    else words.get("raw"),
                    words.get("computed"),
                    review.get("decision_id"),
                    _field_code(meta["job_id"], meta["revision"], index, name),
                ],
                {3: style},
            )
            # Distinct logical records each own a row,
            # including skipped ranges, so repeated identifiers cannot overwrite each other.
            root, _, local_name = name.partition(".")
            if root in record_rows:
                values = record_rows[root][1]
                columns = self.record_columns
            else:
                local_name = name
                values = scalar
                columns = self.columns
            item = f.get("item")
            item_prefix = None
            if isinstance(item, dict) and type(item.get("index")) is int and item.get("array"):
                item_name = f"{item['array']}[{item['index']}]"
                if local_name.startswith(item_name + "."):
                    record = record_rows.get(root)
                    item_prefix = f"{root}.{item_name}" if record else item_name
                    if item_prefix not in item_rows:
                        item_rows[item_prefix] = (
                            [
                                *prefix,
                                meta["revision"],
                                self.label("current" if current else "historical"),
                                record[0][4] if record else None,
                                item["array"],
                                item["index"] + 1,
                                item_prefix,
                                None,
                            ],
                            {},
                        )
                        item_pages[item_prefix] = set()
                    values = item_rows[item_prefix][1]
                    columns = self.item_columns
                    local_name = local_name[len(item_name) + 1 :]
            if item_prefix or (item is None and "[" not in local_name):
                key = (local_name, f.get("type") or "", f.get("unit") or "")
                if key in values:
                    raise ValueError("duplicate scalar field in workbook")
                columns[key] = None
                values[key] = (value, self.label(status), style)
            groups = [
                ("当前引用" if self.zh else "Current", f.get("evidence", [])),
                ("原始引用" if self.zh else "Original", review.get("source_evidence", [])),
            ]
            if pair:
                groups[0:1] = [
                    ("小写首段" if self.zh else "Figure start", f["evidence"][:1]),
                    ("小写续行" if self.zh else "Figure continued", f["evidence"][1:]),
                ]
            if words:
                groups.append(("大写金额" if self.zh else "Amount in words", [words["citation"]]))
                if tail := words.get("continuation"):
                    groups.append(("大写续行" if self.zh else "Written amount continued", [tail["citation"]]))
                if marker := words.get("tax_marker"):
                    groups.append(("含税标记" if self.zh else "Tax-inclusive label", [marker["citation"]]))
                if header := words.get("header"):
                    groups.append(("金额条款" if self.zh else "Price clause", [header["citation"]]))
                if "ending_citation" in words:
                    label = "大写尾字" if self.zh else "Amount ending"
                    if "ending_raw" in words:
                        label = "大写续行" if self.zh else "Amount continuation"
                    groups.append((label, [words["ending_citation"]]))
            if clause := review.get("gross_clause"):
                groups.append(("含税总价条款" if self.zh else "Gross total clause", [clause]))
            if review.get("visual_region"):
                groups.append(("人工选区" if self.zh else "Visual region", [review["visual_region"]]))
            for role, refs in groups:
                for ev in refs:
                    if item_prefix:
                        item_pages[item_prefix].add(ev["page_index"] + 1)
                    poly = ev.get("polygon")
                    self.refs.add(
                        [
                            *prefix,
                            name,
                            role,
                            ev["page_index"] + 1,
                            ev.get("atom_id"),
                            ev.get("granularity"),
                            ev.get("localization"),
                            json.dumps(poly, separators=(",", ":")) if poly else None,
                            ev.get("candidate_id"),
                            ev.get("artifact_id"),
                            evidence_code(ev),
                        ]
                    )
        for path, (identity, row_values) in item_rows.items():
            identity[-1] = ", ".join(str(page) for page in sorted(item_pages[path])) or None
            self.items.append((identity, row_values))
        self.overview.append(
            (
                [
                    *prefix,
                    meta["revision"],
                    self.label("current" if current else "historical"),
                    len(bundle["document"]["pages"]),
                    len(fields),
                    len(pending) if current else None,
                ],
                scalar,
            )
        )

    def _table_rows(self, identity: list[Any], job_id: str, pages: list[dict[str, Any]]) -> None:
        for page in pages:
            if not page.get("atoms"):
                continue
            crossings = crossing_lines(page)
            if not crossings and self.table_cells is None:
                continue
            by_id = {a["atom_id"]: a for a in page["atoms"]} if crossings else {}
            for number, (table, cells) in enumerate(_tables(page), 1):
                page_number = page["page_index"] + 1
                prefix = [*identity, page_number, f"p{page_number}_t{number}"]
                if conflict := crossings.get(table["atom_id"]):
                    for refs, text, line, status in crossing_rows(conflict, by_id):
                        if self.zh:
                            status = "回查原文" if status == "check_source" else "定位不完整，请核对整页"
                        self.unassigned.add([*prefix, refs, text, line, status, job_id], {9: 4})
                if self.table_cells is None or not cells:
                    continue
                model = _headings(table, cells)
                for cell in cells:
                    a = cell["attributes"]
                    r, c = a.get("row"), a.get("col")
                    address = (
                        f"{_col(c)}{r + 1}"
                        if type(r) is int and type(c) is int and 0 <= r < 1048576 and 0 <= c < 16384
                        else None
                    )
                    status = a.get("content") or ("text" if cell.get("text") else "unread")
                    info = model.cells.get(cell["atom_id"]) if model else None
                    if info and info.role != "data":
                        info = None
                    label = (
                        {"empty": "空白", "unread": "未读", "conflict": "冲突", "text": "已读"}.get(
                            status, status
                        )
                        if self.zh
                        else status
                    )
                    self.table_cells.add(
                        [
                            *prefix,
                            address,
                            a.get("row_span") or 1,
                            a.get("col_span") or 1,
                            label,
                            cell.get("text"),
                            " / ".join(info.header_path) if info else None,
                            info.unit if info else None,
                            cell["atom_id"],
                            job_id,
                        ],
                        {9: 4} if status not in ("text", "empty") or not address else {},
                    )

    def _conflict_rows(
        self,
        prefix: list[Any],
        meta: dict[str, Any],
        bundle: dict[str, Any],
        pending: list[tuple[str | None, str, list[Any], str | None, str]],
    ) -> None:
        if self.conflicts is None:
            return
        groups = {
            (r["target"], r.get("atom_id")): r
            for r in bundle.get("verification", {}).get("reviews", [])
            if "OCR_SOURCE_CONFLICT" in r.get("reasons", [])
        }
        requests = []
        for target, status, reasons, anchor, rid in pending:
            if not target or "OCR_SOURCE_CONFLICT" not in reasons:
                continue
            page = target.removeprefix("page:")
            if not target.startswith("page:") or not page.isdecimal():
                continue
            group = groups.get((target, anchor), {})
            # An order-only difference has no localized erroneous line.
            atoms = group.get("source_atoms") or []
            if "OCR_PAGE_COMPARISON" in reasons or not atoms:
                requests.append((int(page), status, None, rid))
            else:
                for atom in dict.fromkeys(atoms):
                    requests.append((int(page), status, atom, rid))
        if not requests:
            return
        doc = bundle["document"]
        wanted = {(number, aid) for number, _, aid, _ in requests if aid}
        lines = {
            a["atom_id"]: a
            for p in doc["pages"]
            for a in p["atoms"]
            if a["kind"] == "line"
            and (p["page_index"], a["atom_id"]) in wanted
            and a["page_index"] == p["page_index"]
        }
        sources, spanning = line_sources(doc, list(lines.values()))
        for number, status, aid, rid in requests:
            base = [*prefix, meta["revision"], number + 1, self.label(status)]
            if aid is None:
                label = "核对整页及行序" if self.zh else "Page and reading order"
                code = _source_code(meta["job_id"], meta["revision"], number)
                self.conflicts.add([*base, label, *([None] * 7), rid, meta["job_id"], None, code], {5: 4})
                continue
            line = lines.get(aid)
            code = _source_code(meta["job_id"], meta["revision"], number, aid) if line else ""
            label = "逐行核对" if self.zh else "Compare line"
            for c in sources.get(aid, []) or [{}]:
                shared = c.get("candidate_id") in spanning
                scope = (
                    ("跨多个区域" if self.zh else "Multiple regions")
                    if shared
                    else ("单行" if self.zh else "Line")
                )
                if not c:
                    scope = "无可用读数" if self.zh else "Unavailable"
                self.conflicts.add(
                    [
                        *base,
                        label,
                        aid,
                        (line or {}).get("text"),
                        c.get("engine_id"),
                        c.get("text"),
                        scope,
                        c.get("candidate_id"),
                        json.dumps(c["polygon"], separators=(",", ":")) if c.get("polygon") else None,
                        rid,
                        meta["job_id"],
                        c.get("engine_version"),
                        code,
                    ],
                    {10: 4} if shared or not c else {},
                )

    def _lookup_rows(
        self, prefix: list[Any], meta: dict[str, Any], bundle: dict[str, Any], name: str, rid: str
    ) -> None:
        clues = page_clues(bundle, name)
        for clue in clues or [{}]:
            if clue.get("price_limit"):
                tip = ("限额或预算，请另查约定总价", "Limit or budget. Look for the agreed total elsewhere.")
            elif clue.get("price_warning") == "mismatch":
                tip = (
                    "大小写金额不一致，请核对两行原图",
                    "Amount differs from words. Check both source lines.",
                )
            elif clue.get("price_warning") == "unreadable":
                tip = ("大写金额无法核算，请核对两行原图", "Cannot verify amount in words. Check both lines.")
            elif clue.get("service_fee"):
                tip = (
                    "服务费的单位在下一行，请另核对合同总价",
                    "The fee unit wraps. Verify the contract total separately.",
                )
            elif clue.get("wrapped_digits"):
                tip = (
                    "小写金额跨行，请核对两行原图和分隔符",
                    "Split digits. Check both lines and separators.",
                )
            elif clue.get("number_warning"):
                tip = ("可能引用其他合同，请核对本合同编号", "Check for a reference to another contract.")
            elif clue.get("date_lines"):
                count = len(clue["date_lines"])
                tip = (
                    f"签字栏附近有 {count} 处日期，请逐栏核对原图",
                    f"Check each date near the signatures ({count} found) against the image.",
                )
            elif clue.get("date_warning"):
                tip = ("可能是计划或历史日期，请确认本次签订日期", "Check for a planned or earlier date.")
            elif name == "signer" and clue.get("signature_lines"):
                count = len(clue["signature_lines"])
                tip = (
                    f"请逐处核对 {count} 个签字栏，不能凭联系人或公章认定签字人",
                    f"Check {count} signature lines. A contact or seal alone is insufficient.",
                )
            elif name == "signer":
                tip = (
                    "核对签字栏，不能凭联系人或公章认定签字人",
                    "Check the signature. A contact or seal alone is insufficient.",
                )
            elif not clue:
                tip = (
                    "未定位到关键词，请对照原件确认是否有此字段",
                    "No keyword located. Check whether the source contains this field.",
                )
            elif name == "amount":
                tip = (
                    "核对金额归属、币种与单位，勿将分期款当总额",
                    "Verify currency, units and total versus instalment.",
                )
            else:
                tip = (
                    "请在原页确认字段归属及完整内容",
                    "Verify the role and complete value on the original page.",
                )
            self.lookup.add(
                [
                    *prefix,
                    meta["revision"],
                    name,
                    clue["page_index"] + 1 if clue else None,
                    clue.get("term"),
                    tip[0 if self.zh else 1],
                    rid,
                    meta["job_id"],
                ],
                {6: 4},
            )

    def _wrapped_rows(
        self, prefix: list[Any], meta: dict[str, Any], bundle: dict[str, Any], rid: str
    ) -> None:
        """Keep the two observations separate, and never join across a removed line."""
        labels = {
            "agree": ("数字相符，仍需核对", "Digits agree, verify source"),
            "separator": ("分隔符异常", "Check separators"),
            "unreadable": ("大写疑字", "Unclear amount in words"),
            "mismatch": ("大小写不符", "Digits and words differ"),
        }
        doc = bundle["document"]
        for index, page in enumerate(doc["pages"]):
            if (
                page.get("outcome") != "ok"
                or page["page_index"] != index
                or not page.get("render_artifact_id")
                or bundle.get("page_artifacts", {}).get(str(index)) != page["render_artifact_id"]
            ):
                continue
            atoms = page["atoms"]
            live = {a["atom_id"] for a in transcript_atoms(atoms)}
            lines = sorted((a for a in atoms if a["kind"] == "line"), key=lambda a: a["reading_order"])
            for a, b in zip(lines, lines[1:], strict=False):
                if b["reading_order"] != a["reading_order"] + 1:
                    continue
                check = wrapped_digits(a, b, allow_unreadable=True)
                if not check:
                    continue
                for line in (a, b):
                    span = line.get("text_span")
                    if (
                        not span
                        or line["page_index"] != index
                        or line["atom_id"] not in live
                        or line["localization"] not in ("native", "aligned")
                        or not 0 <= span[0] < span[1] <= len(doc["text"])
                        or doc["text"][span[0] : span[1]] != line["text"]
                    ):
                        break
                else:
                    if (
                        a["text_span"][1] > b["text_span"][0]
                        or doc["text"][a["text_span"][1] : b["text_span"][0]].strip()
                    ):
                        continue
                    self.wrapped.add(
                        [
                            *prefix,
                            meta["revision"],
                            index + 1,
                            labels[check["status"]][0 if self.zh else 1],
                            check["head"],
                            check["tail"],
                            check["words"],
                            check.get("computed"),
                            a["atom_id"],
                            b["atom_id"],
                            rid,
                            meta["job_id"],
                        ],
                        {4: 4},
                    )

    def _summary(
        self,
        title: str,
        widths: list[int],
        header: list[str],
        keys: dict[ColumnKey, None],
        rows: list[SummaryRow],
    ) -> Sheet:
        for name, kind, unit in keys:
            label = " · ".join(v for v in (name, kind, unit) if v)
            header.extend([label, label + (" · 状态" if self.zh else " · Status")])
        summary = Sheet(title, widths + [26, 25] * len(keys), self.limits)
        summary.add(header)
        for base, scalar in rows:
            values = list(base)
            colors = {}
            for key in keys:
                if key in scalar:
                    value, status, style = scalar[key]
                    colors[len(values) + 1] = style
                    values.extend([value, status])
                else:
                    values.extend([None, None])
            summary.add(values, colors)
        return summary

    def render(self) -> bytes:
        widths = [8, 32, 12, 19, 10, 11, 18]
        header = self.header(
            "版本号|版本状态|页数|字段数|待审核项", "Revision|Version|Pages|Fields|Pending reviews"
        )
        overview = self.overview
        if any(self.issue_numbers):
            widths.append(24)
            header.append("异常页码" if self.zh else "Pages with issues")
            overview = [
                ([*base, numbers or None], values)
                for (base, values), numbers in zip(self.overview, self.issue_numbers, strict=True)
            ]
        tabs = [
            self._summary(
                "批次总览" if self.zh else "Overview",
                widths,
                header,
                self.columns,
                overview,
            )
        ]
        if any(self.issue_numbers):
            tabs.append(self.issues)
        if self.records:
            tabs.append(
                self._summary(
                    "分段单据" if self.zh else "Records",
                    [8, 32, 12, 19, 11, 12, 12, 24, 18, 10, 20, 18],
                    self.header(
                        "版本号|版本状态|单据序号|起始页|末页|模板|提取状态|字段数|字段前缀|来源版本",
                        "Revision|Version|Record|First page|Last page|Template|Extraction|Fields|"
                        "Field prefix|Source revision",
                    ),
                    self.record_columns,
                    self.records,
                )
            )
        if self.items:
            tabs.append(
                self._summary(
                    "行项目" if self.zh else "Line items",
                    [8, 32, 12, 19, 12, 25, 12, 42, 16],
                    self.header(
                        "版本号|版本状态|单据序号|数组路径|行序号|字段前缀|来源页",
                        "Revision|Version|Record|Array|Item|Field prefix|Source pages",
                    ),
                    self.item_columns,
                    self.items,
                )
            )
        tabs.extend([self.queue, self.details, self.refs, self.versions])
        if len(self.lookup.rows) > 1:
            tabs.append(self.lookup)
        if self.has_sources:
            tabs.append(self.sources)
        if len(self.failure_details.rows) > 1:
            tabs.append(self.failure_details)
        if self.conflicts is not None and len(self.conflicts.rows) > 1:
            tabs.append(self.conflicts)
        if len(self.wrapped.rows) > 1:
            tabs.append(self.wrapped)
        if len(self.numbers.rows) > 1:
            tabs.append(self.numbers)
        if len(self.unassigned.rows) > 1:
            tabs.append(self.unassigned)
        if self.table_cells is not None and len(self.table_cells.rows) > 1:
            tabs.append(self.table_cells)
        return package_xlsx([tab.xml() for tab in tabs], _styles())
