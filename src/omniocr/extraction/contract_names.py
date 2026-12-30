"""Literal name slots for the purchase contract. Offsets always refer to one source line."""

from __future__ import annotations

import re
from dataclasses import dataclass

from omniocr.domain.source_readings import joined_company

NAME_PATHS = frozenset({"party_a", "party_b", "signer"})
_SIGNING_LABELS = ("签署人", "签约人")
# Do not infer a signer from an officer title alone. The role and action must
# occur together in a single label and the literal name must be inline.
_REPRESENTATIVE_SLOTS = tuple(
    f"{role}（{action}）"
    for role in ("授权代表", "代表", "法定代表人", "授权代理人", "委托代理人")
    for action in ("签字", "签名")
)
# These additional labels are also used on blank forms and in instructions.
# Only admit an inline, delimited personal name as a review candidate.
_SIGNING_EXCLUDE = re.compile(
    r"签[字署约名章]|盖章|代表|代理|法人|公司|单位|双方|[甲乙]方|姓名|填写|本人|负责人|授权|"
    r"经理|董事|主任|总监|部长|委托|受托|自然人|个人|公章|部门|身份证|经办|联系|日期|"
    r"主管|先生|女士|小姐|代签|盖印|附件|章程|签收|签订|盖公章|等$|盖章处|^空$|"
    r"请|见|另|空白|不详|不适用|无此|^待|^未|^暂无|^没有|^同上|^应当|^应由|^应填|^略$"
)
_PERSON = re.compile(r"[一-鿿]{2,4}|[一-鿿]{1,8}(?:·[一-鿿]{1,8}){1,3}")
_LATIN_NAME = re.compile(r"[A-Za-zÀ-ÖØ-öø-ÿ]+(?:(?:\. ?|[ ’'\-])[A-Za-zÀ-ÖØ-öø-ÿ]+){0,7}")
_LATIN_PLACEHOLDER = re.compile(
    r"\b(?:n/?a|none|null|tbd|pending|unknown|blank|sign(?:ature|ed)?|date|name|representative|"
    r"manager|director|company|ltd|inc|llc|agent|address|witness|officer|ceo|authorized|title|stamp)\b",
    re.I,
)


def _personal_name(text: str, *, legacy: bool) -> bool:
    compact = "".join(text.split())
    if _PERSON.fullmatch(compact):
        return not _SIGNING_EXCLUDE.search(compact)
    return bool(
        legacy and len(compact) > 1 and _LATIN_NAME.fullmatch(text) and not _LATIN_PLACEHOLDER.search(text)
    )


_QUALIFIERS = {
    "甲方": ("买方", "采购人", "采购单位", "采购方", "购方", "需方", "购买方", "买受人"),
    "乙方": ("卖方", "供货方", "供应商", "供方", "销售方", "供货商", "出卖人"),
    "签字人": ("甲方", "乙方"),
    "Party A": ("Buyer",),
    "Party B": ("Seller",),
    "Signed by": ("Party A", "Party B"),
}
# A service title alone never establishes which party signed. Require the A/B marker.
_SERVICE = {
    "甲方": ("委托人", "委托方", "委托单位", "发包方", "发包人", "建设单位", "定作人", "服务接受方"),
    "乙方": ("受托人", "受托方", "受托单位", "承包方", "承包人", "承揽人", "服务方", "服务商", "服务提供方"),
}
_SERVICE_ORG = re.compile(
    r"[一-鿿A-Za-z0-9（）()·\- ]{2,60}(?:公司|分公司|中心|研究院|研究所|大学|事务所|合作社)"
)
_TRIM = " \t\u3000"
_SEPARATOR = _TRIM + "；;，,|｜”"
# A second key can be outside the schema. Do not treat arbitrary colons inside a
# candidate as a reliable boundary. Unknown pairs are rejected as a whole.
_CONTACT = (
    "联系人",
    "联系电话",
    "电话",
    "联系地址",
    "地址",
    "邮箱",
    "开户行",
    "银行账号",
    "统一社会信用代码",
    "法定代表人",
    "授权代表",
    "代表",
    "盖章",
    "签章",
    "Contact",
    "Address",
    "Phone",
    "Email",
)
_NON_NAME = re.compile(r"^(?:应当|应在|应于|须|负责|不得|同意|必须|承诺|保证在|shall\b|must\b|[-—_]+$)", re.I)
_BRACKETS = str.maketrans("(〈《<〔【)〉》>〕】", "（（（（（（））））））")


@dataclass(frozen=True)
class NameSlot:
    path: str
    label: str
    start: int
    end: int
    stacked: bool


def _value(text: str, start: int, stop: int) -> tuple[int, int] | None:
    value = text[start:stop].strip(_TRIM)
    if not value or len(value) > 160 or _NON_NAME.match(value):
        return None
    if not any(c.isalpha() for c in value) or any(c in value for c in ":：；;。\n|｜"):
        return None
    if value in _CONTACT or value.startswith(("（签", "(签", "（盖", "(盖", "乙方应", "甲方应", "签字人应")):
        return None
    start += len(text[start:stop]) - len(text[start:stop].lstrip(_TRIM))
    return start, start + len(value)


# An empty signature box often precedes the printed date or a sealing instruction.
# Apply the same exclusions when grounding a model's proposed substring.
_NOT_SIGNER = re.compile(
    r"\d|年\s*月\s*日|[〇零一二三四五六七八九]{4}年|签字|签名|签章|盖章|公章|"
    r"^(?:请在|请填|法定代表人|授权代表|联系人)|(?:公司|研究院|事务所|委员会|合作社|大学|医院)$|"
    r"\b(?:date|signature|signed by|sign here|limited|ltd|inc|llc|corp)\b",
    re.I,
)


_STAMP_ORG = re.compile(
    r"[一-鿿A-Za-z0-9（）()·\- ]{2,60}(?:公司|中心|研究院|大学|学校|厅|局|委员会|医院|政府|办事处)"
)


class ContractNames:
    """Parse declared aliases plus compatible bracketed role descriptions only."""

    def __init__(self, owners: dict[str, set[str]]) -> None:
        keys: dict[str, str] = {}
        self.service_labels: set[str] = set()
        for key, paths in owners.items():
            if len(paths) != 1 or not paths & NAME_PATHS:
                continue
            path = next(iter(paths))
            keys[key] = path
            for role in (*_QUALIFIERS.get(key, ()), *_SERVICE.get(key, ())):
                for left, right in ((key, role), (role, key)):
                    # OCR occasionally doubles the opening bracket. Never fold the value.
                    for opener in ("（", " （", "（（"):
                        tag = f"{left}{opener}{right}）"
                        keys[tag] = path
                        if role in _SERVICE.get(key, ()):
                            self.service_labels.add(tag)
            if key in {"甲方", "乙方"}:
                keys[key + "名称"] = path
                keys[key + "（盖章）"] = path
            if key == "签字人":
                for role in _REPRESENTATIVE_SLOTS:
                    for side in ("", "甲方", "乙方"):
                        keys[side + role] = path
                for title in (key, *_SIGNING_LABELS):
                    keys[title] = path
                    for party in ("甲方", "乙方"):
                        keys[party + title] = path
                        keys[f"{title}（{party}）"] = path
                        keys[f"{party}（{title}）"] = path
        self.paths = keys
        boundary = sorted({*keys, *owners, *_CONTACT}, key=lambda k: (-len(k), k))
        self.pattern = re.compile(
            r"(?P<key>" + "|".join(map(re.escape, boundary)) + r")(?P<sep>[ \t　]*[:：][ \t　]*|[ \t　]+|$)"
        )

    @staticmethod
    def signing_label(label: str) -> bool:
        return any(t in label for t in ("Signed by", *_SIGNING_LABELS, "签字", "签名"))

    def service_label(self, label: str) -> bool:
        return label.translate(_BRACKETS) in self.service_labels

    def slots(self, line: str, following: str | None = None) -> list[NameSlot]:
        joined_name = joined_company(line)
        if joined_name and joined_name[1] in self.paths:
            label = joined_name[1]
            return [NameSlot(self.paths[label], label, *joined_name.span(2), False)]
        folded = line.translate(_BRACKETS)
        matches = list(self.pattern.finditer(folded))
        result = []
        for i, m in enumerate(matches):
            key = m["key"]
            joined = (
                i > 0
                and matches[i - 1]["key"] in self.paths
                and m["sep"].strip()
                and matches[i - 1]["sep"].strip()
            )
            if key not in self.paths or (m.start() and line[m.start() - 1] not in _SEPARATOR and not joined):
                continue
            label = line[m.start() : m.end("key")]
            stop = len(line)
            if i + 1 < len(matches):
                stop = matches[i + 1].start()
                if line[stop - 1] not in _SEPARATOR and not (
                    m["sep"].strip() and matches[i + 1]["sep"].strip()
                ):
                    continue
                while stop > m.end() and line[stop - 1] in _SEPARATOR:
                    stop -= 1
            stacked = m.end() == len(line)
            if stacked:
                if (
                    following is None
                    or self.pattern.search(following.translate(_BRACKETS))
                    or following.lstrip().startswith(("甲方", "乙方", "签字人"))
                ):
                    continue
                span = _value(following, 0, len(following))
            else:
                span = _value(line, m.end(), stop)
            if key.endswith("（盖章）") and (
                stacked or not span or not m["sep"].strip() or not _STAMP_ORG.fullmatch(line[slice(*span)])
            ):
                continue
            if span and self.paths[key] == "signer":
                legacy = "签字人" in key or "Signed by" in key
                if not legacy and (stacked or not m["sep"].strip()):
                    continue
                target = following if stacked else line
                if (
                    not target
                    or _NOT_SIGNER.search(target[slice(*span)])
                    or not _personal_name(target[slice(*span)], legacy=legacy)
                ):
                    continue
            if span and key in self.service_labels:
                target = following if stacked else line
                if not target or not _SERVICE_ORG.fullmatch(target[slice(*span)]):
                    continue
            if span:
                result.append(NameSlot(self.paths[key], label, *span, stacked))
        return result
