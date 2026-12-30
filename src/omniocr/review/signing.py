"""Bind date highlights to the exact Unicode span of an already visible review hit."""

from typing import Any


def attach_signing_spans(bundle: dict[str, Any], hits: list[dict[str, Any]]) -> None:
    field = next((f for f in bundle["fields"] if f["name"] == "sign_date"), None)
    if not field or "REDACTED_BY_ACL" in field["reasons"]:
        return
    observed = {(h["page_index"], h["atom_id"]): h for h in hits if h["kind"] in ("line", "cell")}
    atoms = {
        key: atom
        for page in bundle["document"]["pages"]
        for atom in page["atoms"]
        if (key := (page["page_index"], atom["atom_id"])) in observed
    }
    party = "DATE_SIGNATORY_ONLY" in field["reasons"]
    sources = [(field.get("raw"), ref, True, party) for ref in field["evidence"]]
    sources.extend(
        (alt.get("raw"), alt.get("citation"), False, bool(alt.get("party_only")))
        for alt in field.get("alternatives", [])[:10]
    )
    for raw, ref, primary, party_only in sources:
        if not ref or not raw or not ref.get("text_span"):
            continue
        key = (ref["page_index"], ref["atom_id"])
        atom, hit = atoms.get(key), observed.get(key)
        if not atom or not hit or not atom.get("text_span") or atom.get("text") != hit["text"]:
            continue
        lo, hi = atom["text_span"]
        a, b = ref["text_span"]
        if lo < 0 or not lo <= a < b <= hi or hi - lo != len(hit["text"]):
            continue
        if hit["text"][a - lo : b - lo] == raw:
            span = [a - lo, b - lo]
            hit.setdefault("signing_spans", []).append(span)
            hit.setdefault("signing_roles", []).append(
                {"span": span, "primary": primary, "party_only": party_only}
            )


def signing_hold(field: dict[str, Any], bundle: dict[str, Any], hits: list[dict[str, Any]]) -> str | None:
    """Check the same evidence at display and decision time. A crop cannot vote for itself."""
    if field.get("name") != "sign_date" or not field.get("normalized"):
        return None
    if "DATE_SIGNATORY_ONLY" in field.get("reasons", []):
        return "party"
    if "DATE_SEPARATOR_MISSING" in field.get("reasons", []):
        return "separator"
    regions = bundle.get("repair", {}).get("date_bands", [])
    if not regions:
        return None
    shown = {(h["page_index"], h["atom_id"]): h["date_band"] for h in hits if h.get("date_band")}
    if len(shown) != len(regions):
        return "unverified"
    for region in regions:
        band = shown.get((region["page_index"], region["atom_id"]))
        if not band:
            return "unverified"
        if band.get("comparison") == "mismatch":
            return "different"
        if band.get("status") == "multiple" or band.get("options"):
            return "multiple"
        if band.get("status") != "day" or band.get("comparison") != "match":
            return "unverified"
        if band.get("normalized") != field["normalized"]:
            return "different"
    return None
