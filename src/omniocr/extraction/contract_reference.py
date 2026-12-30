"""Keep references to other contracts out of the current number slot."""

import re

from omniocr.extraction.normalize import nfkc


def referenced_contract(prefix: str) -> bool:
    prefix = "".join(nfkc(prefix[-128:]).lower().split())
    qualifier = prefix[-64:].rstrip(":(【[")
    return prefix.endswith(("》(", "》【", "》[")) or bool(
        re.search(
            r"(?:(?:变更|调整|修改|更正|修订|更新)前|关联|被引用|作废|原有?|原始|旧|此前|上次|前次|历史|(?<!业)主|original|previous|prior|master)"
            r"[)】\]]?(?:的|采购|服务|销售|技术|框架|补充|合同|协议|书|甲方|乙方|contract|agreement){0,8}$",
            qualifier,
        )
    )


def number_warning(text: str) -> bool:
    return any(
        referenced_contract(text[max(0, m.start() - 128) : m.start()])
        for m in re.finditer(r"(?:甲方|乙方)?合同(?:编[号码]|号码?)|协议编号|Contract No", text[:2048], re.I)
    )
