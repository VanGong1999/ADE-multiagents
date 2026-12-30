"""Evidence-bound holds for ambiguous amount readings."""

from omniocr.domain.ir import DocumentRevision

DIGIT_ALERT = "AMOUNT_DIGIT_COUNT_MISMATCH"
PREFIX_ALERT = "AMOUNT_PREFIX_AMBIGUOUS"
AMOUNT_ALERTS = frozenset({DIGIT_ALERT, PREFIX_ALERT})


def suspect_amount_atoms(
    rev: DocumentRevision, candidates: set[str] | None = None
) -> dict[tuple[int, str], str]:
    flagged: dict[tuple[int, str], str] = {}
    for page in rev.pages:
        lines: dict[str, str] = {}
        for a in page.atoms:
            if a.kind != "line":
                continue
            if a.attributes.get("amount_digit_alert") is True or (
                candidates and a.candidate_ids and a.candidate_ids[0] in candidates
            ):
                lines[a.atom_id] = DIGIT_ALERT
            elif a.attributes.get("amount_prefix_alert") is True:
                lines[a.atom_id] = PREFIX_ALERT
        if lines:
            for a in page.atoms:
                if reason := lines.get(a.atom_id) or lines.get(a.parent_id or ""):
                    flagged[page.page_index, a.atom_id] = reason
    return flagged
