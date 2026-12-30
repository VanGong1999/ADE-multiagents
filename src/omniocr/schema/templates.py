"""Built-in schema templates (FR-16.6). Each template is a plain, closed 2020-12 document with
OmniOCR semantics; every sample value used in tests is fictitious."""

from __future__ import annotations

from typing import Any

from omniocr.schema.compiler import DIALECT

YEAR_CONTRACT_ID = r"(?:（[12][0-9]{3}）|\([12][0-9]{3}\))[一-鿿]{1,12}第[0-9]{1,12}号"
VARIANT_CONTRACT_ID = r"[A-Za-z0-9][A-Za-z0-9\-_/]{1,63}(?:（[A-Z]）|\([A-Z]\))"
CONTRACT_ID_PATTERN = rf"^(?:[A-Za-z0-9][A-Za-z0-9\-_/]{{1,63}}|{YEAR_CONTRACT_ID}|{VARIANT_CONTRACT_ID})$"


def _s(aliases: list[str], **kw: Any) -> dict[str, Any]:
    sem: dict[str, Any] = {"aliases": aliases}
    sem.update({k: v for k, v in kw.items() if k not in ("type", "format", "pattern", "maxLength")})
    node: dict[str, Any] = {"type": kw.get("type", "string"), "x-omniocr": sem}
    for k in ("format", "pattern", "maxLength"):
        if k in kw:
            node[k] = kw[k]
    return node


def _obj(title: str, props: dict[str, Any], required: list[str]) -> dict[str, Any]:
    return {
        "$schema": DIALECT,
        "$id": f"urn:omniocr:template:{title}",
        "title": title,
        "type": "object",
        "additionalProperties": False,
        "properties": props,
        "required": required,
    }


CONTRACT = _obj(
    "purchase_contract",
    {
        "contract_no": _s(
            [
                "合同编号",
                "合同编码",
                "合同号码",
                "合同号",
                "甲方合同号",
                "乙方合同号",
                "协议编号",
                "甲方合同编号",
                "乙方合同编号",
                "合同编号（甲方）",
                "合同编号（乙方）",
            ],
            labels_en=["Contract No"],
            critical=True,
            normalizer="identifier",
            pattern=CONTRACT_ID_PATTERN,
        ),
        "party_a": _s(["甲方"], labels_en=["Party A"], role="buyer"),
        "party_b": _s(["乙方"], labels_en=["Party B"], role="seller"),
        "amount": _s(
            [
                "金额",
                "合同金额",
                "合同总金额",
                "合同总价",
                "合同含税总价",
                "合同含税总金额",
                "合同价税合计",
                "合同价款",
                "合同价格",
                "技术服务报酬总额",
                "技术咨询报酬总额",
                "技术服务费总额",
                "合同总价（含税）",
                "合同金额（含税）",
                "合同价款（含税）",
                "合同总价（小写）",
                "合同价款（小写）",
                "合同金额（小写）",
                "合同总金额（小写）",
                "金额（小写）",
            ],
            type="number",
            labels_en=["Amount"],
            critical=True,
            unit="CNY",
            normalizer="decimal",
        ),
        "sign_date": _s(
            ["签订日期", "签约日期", "签署日期", "签订时间", "签约时间", "签署时间"],
            format="date",
            labels_en=["Date"],
            normalizer="date_iso",
        ),
        "signer": _s(["签字人"], labels_en=["Signed by"]),
    },
    ["contract_no", "amount"],
)

INVOICE = _obj(
    "vat_invoice",
    {
        "invoice_code": _s(["发票代码"], critical=True, normalizer="digits", pattern=r"^\d{10,12}$"),
        "invoice_no": _s(["发票号码"], critical=True, normalizer="digits", pattern=r"^\d{8,20}$"),
        "issue_date": _s(["开票日期"], format="date", normalizer="date_iso"),
        "buyer_name": _s(["购买方名称", "名称"], role="buyer", context=["购买方", "购方", "买方"]),
        "seller_name": _s(["销售方名称", "名称"], role="seller", context=["销售方", "销方", "卖方"]),
        "amount_ex_tax": _s(
            ["金额", "合计金额"], type="number", unit="CNY", normalizer="decimal", role="net"
        ),
        "tax_rate": _s(["税率"], normalizer="trim", role="rate"),
        "tax_amount": _s(["税额", "合计税额"], type="number", unit="CNY", normalizer="decimal", role="tax"),
        "total": _s(
            ["价税合计（小写）", "价税合计", "小写"],
            type="number",
            unit="CNY",
            critical=True,
            normalizer="decimal",
            derived_from=["amount_ex_tax", "tax_amount"],
            derivation="sum",
        ),
        "line_items": {
            "type": "array",
            "x-omniocr": {"key": ["name", "amount"], "cardinality": "many"},
            "items": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "name": _s(["货物或应税劳务、服务名称", "项目名称"]),
                    "quantity": _s(["数量"], type="number", normalizer="decimal"),
                    "unit_price": _s(["单价"], type="number", normalizer="decimal"),
                    "amount": _s(
                        ["金额", "不含税金额", "不含税"],
                        type="number",
                        normalizer="decimal",
                        regions=["table_cell"],
                        relations=[{"kind": "same_row", "with": "line_items[].name"}],
                    ),
                },
                "required": ["name"],
            },
        },
    },
    ["invoice_no", "total"],
)

CERTIFICATE = _obj(
    "certificate",
    {
        "certificate_no": _s(["证书编号", "编号"], critical=True, normalizer="identifier"),
        "holder": _s(["获奖者", "持证人", "姓名"], role="recipient"),
        "issuer": _s(["颁发单位", "发证机关"], role="issuer"),
        "issue_date": _s(["颁发日期", "发证日期"], format="date", normalizer="date_iso"),
        "title": _s(["荣誉称号", "证书名称"]),
    },
    ["certificate_no"],
)

BUSINESS_LICENSE = _obj(
    "business_license",
    {
        "uscc": _s(["统一社会信用代码"], critical=True, normalizer="upper", pattern=r"^[0-9A-Z]{18}$"),
        "name": _s(["名称"]),
        "legal_representative": _s(["法定代表人"]),
        "registered_capital": _s(["注册资本"]),
        "established": _s(["成立日期"], format="date", normalizer="date_iso"),
        "address": _s(["住所", "地址"]),
    },
    ["uscc", "name"],
)

NOTICE = _obj(
    "red_header_notice",
    {
        "doc_no": _s(["文号"], critical=True, normalizer="trim"),
        "issuer": _s(["发文机关", "印发单位"], role="issuer"),
        "title": _s(["标题"]),
        "issue_date": _s(["印发日期", "成文日期"], format="date", normalizer="date_iso"),
        "recipient_address": _s(["收件地址"], labels_en=["Recipient address"], role="recipient"),
        "sender_address": _s(["发件地址"], labels_en=["Sender address"], role="sender"),
    },
    ["doc_no"],
)


def _receipt_line(aliases: list[str], en: str, unit: str | None = "CNY") -> dict[str, Any]:
    return _s(
        aliases,
        labels_en=[en, en.upper()],
        type="number",
        critical=True,
        normalizer="decimal",
        **({"unit": unit} if unit else {}),
        regions=["table_cell"],
        relations=[{"kind": "same_row", "with": "line_items[].name"}],
    )


RECEIPT = _obj(
    "purchase_receipt",
    {
        "merchant": _s(
            ["商户名称", "商戶名稱", "商戶名称", "商户名稱", "商户", "商戶", "商家"],
            labels_en=["Merchant", "MERCHANT"],
        ),
        "address": _s(["商户地址", "商戶地址", "地址"], labels_en=["Address", "ADDRESS"]),
        "receipt_no": _s(
            ["收据编号", "单据号"], labels_en=["Receipt No", "RECEIPT NO"], normalizer="identifier"
        ),
        "subtotal": _s(
            ["未税小计", "小计"],
            labels_en=["Subtotal", "SUBTOTAL", "Sub Total"],
            role="net",
            critical=True,
            type="number",
            unit="CNY",
            normalizer="decimal",
        ),
        "tax_rate": _s(
            ["税率"], labels_en=["Tax Rate", "TAX RATE", "TaxRate", "TAXRATE"], role="rate", normalizer="trim"
        ),
        "tax_amount": _s(
            ["税额"],
            labels_en=["Tax", "TAX"],
            role="tax",
            critical=True,
            type="number",
            unit="CNY",
            normalizer="decimal",
        ),
        "total": _s(
            ["含税合计", "含税总计", "总计"],
            labels_en=["Grand Total", "Total", "TOTAL", "GRAND TOTAL"],
            role="gross",
            critical=True,
            type="number",
            unit="CNY",
            normalizer="decimal",
        ),
        "line_items": {
            "type": "array",
            "x-omniocr": {"key": ["name", "amount"], "cardinality": "many"},
            "items": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "name": _s(["品名", "商品名称", "设备名称"], labels_en=["Item", "ITEM"]),
                    "quantity": _receipt_line(["数量"], "Qty", None),
                    "unit_price": _receipt_line(["单价"], "Unit Price"),
                    "amount": _receipt_line(["行金额", "金额"], "Amount"),
                },
                "required": ["name", "quantity", "unit_price", "amount"],
            },
        },
    },
    ["merchant", "subtotal", "tax_amount", "total", "line_items"],
)


TEMPLATES: dict[str, dict[str, Any]] = {
    t["title"]: t for t in (CONTRACT, INVOICE, CERTIFICATE, BUSINESS_LICENSE, NOTICE, RECEIPT)
}
