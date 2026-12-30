"""Project only counts from the audited synthetic runs into the offline benchmark panel."""

import argparse
import hashlib
import json
from datetime import datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
REPORTS = ROOT / "docs/audit/evidence"
TARGET = ROOT / "web/src/assets/eval/extraction-study.json"
FIELDS = ("contract_no", "party_a", "party_b", "amount", "sign_date", "signer")
TEMPLATES = ("purchase_receipt", "purchase_contract", "vat_invoice")


def count(n: int) -> int:
    if type(n) is not int or n < 0:
        raise ValueError("expected nonnegative count")
    return n


def orientation_pairs(series: str, rotated: str, upright: str, start: int) -> list[dict[str, object]]:
    """Bind rotated inputs to their upright controls by exact generator id and targets."""
    expected = {
        "purchase_receipt": ["receipt_no", "subtotal", "total"],
        "purchase_contract": ["contract_no", "amount"],
        "vat_invoice": ["invoice_no", "total"],
    }
    pairs: list[dict[str, object]] = []
    for control, filename in [(False, rotated), (True, upright)]:
        data = json.loads((REPORTS / "phase-46" / (filename + ".json")).read_text())
        if data["series"] != series or data["upright"] is not control or len(data["rows"]) != 9:
            raise ValueError("wrong orientation control group")
        for i, row in enumerate(sorted(data["rows"], key=lambda r: r["seed"])):
            template = ("purchase_contract", "vat_invoice", "purchase_receipt")[i % 3]
            ext = ("pdf", "png", "jpeg")[i // 3]
            angle = 0 if control else (90, 180, 270)[(i // 3 + i % 3) % 3]
            targets = expected[template]
            turns = row["orientation"]
            if (
                row["seed"] != start + i
                or row["extension"] != ext
                or row["template"] != template
                or row["targets"] != targets
                or row["rotation"] != angle
                or turns["method"] != "cv01-numeric-v1"
                or row["before"]["applied_turn"] != 0
                or row["after"]["applied_turn"] != (turns["clockwise"] or 0)
                or row["correct_view"] != ((angle + row["after"]["applied_turn"]) % 360 == 0)
            ):
                raise ValueError("inconsistent page pair")
            values = {}
            for mode in ("before", "after"):
                result = row[mode]
                measured = [*result["matched"], *result["wrong"]]
                if (
                    len(measured) != len(set(measured))
                    or not set(measured) <= set(targets)
                    or type(result["template"]) is not bool
                ):
                    raise ValueError("unpaired fields")
                values[mode] = dict(
                    matched=len(result["matched"]), wrong=len(result["wrong"]), template=result["template"]
                )
            adv = row["advisory"]
            if not set(adv) <= set(targets) - set(row["after"]["matched"]) or any(
                type(v) is not bool for v in adv.values()
            ):
                raise ValueError("review counted as an extraction")
            pairs.append(
                dict(
                    template=template,
                    format=ext,
                    angle=angle,
                    turn=turns["clockwise"],
                    total=len(targets),
                    suggestions=len(adv),
                    confirmed=sum(adv.values()),
                    **values,
                )
            )
    return pairs


def text_comparison(path: Path, start: int, samples: int, *, standalone: bool) -> dict[str, object]:
    """Only project complete historical runs. Broker grants alone cannot prove successful calls."""
    chat = json.loads(path.read_text())
    inputs = chat["inputs"]
    if (
        chat["model"] != "deepseek-flash"
        or inputs["synthetic_contracts"] != samples
        or inputs["seeds"] != [start, start + samples - 1]
        or chat.get("stopped")
    ):
        raise ValueError("unexpected model or sample")
    keys = ["rules", "DS-CHAT", "rules+DS-CHAT"] if standalone else ["rules", "rules+DS-CHAT"]
    if set(chat["modes"]) != set(keys):
        raise ValueError("unexpected comparison modes")
    injected = count(inputs["with_injected_instructions"])
    if injected > samples:
        raise ValueError("invalid instruction control")
    modes = []
    for key in keys:
        mode = chat["modes"][key]
        outcomes = mode["outcomes"]
        summary = mode["fields"]
        requests = count(mode["broker_egress_decisions"]["allow"])
        succeeded = count(outcomes.get("remote_succeeded", 0))
        if (
            requests != succeeded
            or requests != (0 if key == "rules" else samples)
            or mode["broker_egress_decisions"]["deny"]
            or outcomes["job_succeeded"] != samples
            or any(k.startswith("remote_") and k != "remote_succeeded" and n for k, n in outcomes.items())
        ):
            raise ValueError("incomplete delivery history")
        fields = {k: count(mode["per_field"][k].get("correct", 0)) for k in FIELDS}
        total = count(summary["expected"])
        hits = count(summary["correct"])
        clean = count(outcomes["clean:correct"])
        adversarial = count(outcomes["injected:correct"])
        if (
            total != len(FIELDS) * samples
            or hits != sum(fields.values())
            or max(fields.values()) > samples
            or clean + adversarial != hits
            or adversarial > injected * len(FIELDS)
            or clean > (samples - injected) * len(FIELDS)
            or hits + count(summary["missing"]) + count(summary["wrong_published"]) != total
        ):
            raise ValueError("inconsistent counts")
        usage = mode["usage"]
        tokens = count(usage.get("total_tokens", 0))
        if tokens != count(usage.get("prompt_tokens", 0)) + count(usage.get("completion_tokens", 0)) or bool(
            tokens
        ) != bool(requests):
            raise ValueError("inconsistent usage")
        modes.append(
            dict(
                method=key,
                correct=hits,
                total=total,
                fields=fields,
                requests=requests,
                succeeded=succeeded,
                tokens=tokens,
                injected_matches=adversarial,
                clean_matches=clean,
            )
        )
    return dict(
        model="deepseek-flash",
        date=datetime.fromisoformat(chat["observed_at"]).date().isoformat(),
        samples=samples,
        injected=injected,
        modes=modes,
    )


def retry_comparison(path: Path) -> dict[str, object]:
    """Recompute paired denominators, including missing pages and unsuccessful attempts."""
    from collections import Counter

    data = json.loads(path.read_text())
    pairs = data["pairs"]
    cases = [(None, None, 0)] * 2 + [
        (code, page, 1) for code in ("ENGINE_UNAVAILABLE", "ENGINE_TIMEOUT") for page in (0, 1)
    ]
    cases += [("ENGINE_MALFORMED_RESPONSE", 0, 1), ("ENGINE_UNAVAILABLE", 0, 2)]
    if (
        len(pairs) != len(cases)
        or len({p["sha256"] for p in pairs}) != len(cases)
        or data["options"]
        != {
            "engines": ["E09"],
            "schema": {"template": "purchase_contract"},
            "languages": "auto",
            "dpi": 250,
            "native_text": "off",
            "repair": "off",
        }
    ):
        raise ValueError("unexpected retry inputs")
    result: dict[str, object] = {}
    for mode in ("control", "scoped_retry"):
        groups = []
        scores: Counter[str] = Counter()
        statuses: Counter[str] = Counter()
        for i, (p, case) in enumerate(zip(pairs, cases, strict=True)):
            r = p[mode]
            b = r["budget"]
            fields = r["fields"]
            pages = r["received_pages"]
            if (
                (p["fault"], p["page_index"], p["fail_first"]) != case
                or p["seed"] != 48000 + i
                or r["source"] != p["sha256"]
                or r["version"] != pairs[0]["control"]["version"]
                or set(fields) != {"contract_no", "amount"}
                or not set(fields.values())
                <= {"correct_located", "wrong", "missing", "unlocated", "conflict"}
                or pages not in ([], [0], [1], [0, 1])
                or len(pages) != count(r["received"])
                or len(r["attempts"]) != 2
                or b["limit_units"] != 5000
                or count(b["settle"]) > b["limit_units"]
            ):
                raise ValueError("unpaired retry observations")
            for index, n in enumerate(r["attempts"]):
                eligible = (
                    mode == "scoped_retry"
                    and index == case[1]
                    and case[0] in {"ENGINE_TIMEOUT", "ENGINE_UNAVAILABLE"}
                )
                if count(n) > 1 + int(eligible):
                    raise ValueError("attempt outside retry target")
            scores.update(fields.values())
            statuses[r["status"]] += 1
            groups.append(
                dict(
                    received=len(pages),
                    located=list(fields.values()).count("correct_located"),
                    attempts=sum(r["attempts"]),
                    units=b["settle"],
                )
            )
        total = {key: sum(g[key] for g in groups) for key in groups[0]}
        summary = data["summary"][mode]
        if (
            summary["documents"] != 8
            or summary["pages"] != 16
            or summary["expected_fields"] != 16
            or summary["status"] != dict(statuses)
            or summary["fields"] != dict(scores)
            or summary["received"] != total["received"]
            or summary["attempts"] != total["attempts"]
        ):
            raise ValueError("inconsistent retry totals")
        result[mode] = dict(groups=groups, total=total)
    return result


def engine_comparison(directory: Path) -> dict[str, object]:
    """Keep raw line scoring, workflow outcomes and reviewer suggestions on separate denominators."""
    import re
    from collections import Counter

    data = json.loads((directory / "engines.json").read_text())
    rows = data["rows"]
    engines = ("E01", "E02", "E09", "dual")
    keys = ("contract_no", "amount", "words")
    styles = ("sans24", "serif36", "sans44")
    if len(rows) != 36 or len({r["source"] for r in rows}) != 36:
        raise ValueError("incomplete or repeated control")
    for i, row in enumerate(rows):
        if (
            row["index"] != i + 36
            or row["group"] != styles[i // 12]
            or row["expected"] != ("mismatch" if i % 2 else "match")
            or not re.fullmatch("[0-9a-f]{64}", row["source"])
        ):
            raise ValueError("control identity")
        png = ROOT / f"web/src/assets/eval/cny/control-{i + 36}.png"
        if hashlib.sha256(png.read_bytes()).hexdigest() != row["source"]:
            raise ValueError("control image does not match scored source")
        for e in engines[:-1]:
            if not re.fullmatch("[0-9a-f]{64}", row[e]["response"]) or any(
                row[e][k] not in ("wrong", "exact", "missing") for k in keys
            ):
                raise ValueError("invalid engine score")
        if row["E02"]["located_lines"] != 0:
            raise ValueError("unexpected GLM geometry")
        for key in keys:
            a, b = row["E01"][key], row["E02"][key]
            valid = {"missing"} if "missing" in (a, b) else ({"disagree"} if a != b else {a})
            if a == b == "wrong":
                valid.add("disagree")
            if row["dual"][key] not in valid:
                raise ValueError("invalid joint score")
    totals = {e: {k: dict(Counter(r[e][k] for r in rows)) for k in keys} for e in engines}
    if totals != data["counts"]:
        raise ValueError("inconsistent raw totals")
    groups = {}
    for style in ("all", *styles):
        group = [r for r in rows if style == "all" or r["group"] == style]
        groups[style] = dict(
            samples=len(group),
            conflicts=sum(r["expected"] == "mismatch" for r in group),
            scores={e: {k: sum(r[e][k] == "exact" for r in group) for k in keys} for e in engines},
        )

    workflow = json.loads((directory / "dual.json").read_text())
    before = workflow["before"]
    after = workflow["after"]
    by_id = {r["index"]: r for r in rows}
    if (
        before["status"] != "partial"
        or before["index"] != 37
        or before["source"] != by_id[37]["source"]
        or sorted(r["index"] for r in after) != [38, 47, 48, 53, 55, 68, 69]
    ):
        raise ValueError("invalid workflow cohort")
    for row in after:
        ref = by_id[row["index"]]
        if (
            row["source"] != ref["source"]
            or row["status"] != "succeeded"
            or row["comparison"] != ref["expected"]
            or row["engines"] != [["E01", "succeeded"], ["E02", "succeeded"]]
            or row["review"] != "needs_review"
            or row["pages"][0]["comparison"] != "agree"
            or row["waves"] != [["E01"], ["E02"]]
            or not all(
                row[k] is True for k in ("correct_number", "correct_digits", "correct_words", "located")
            )
            or row["normalized_held"] is not (ref["expected"] == "mismatch")
        ):
            raise ValueError("inconsistent workflow result")

    glyphs = {}
    for name, size in (("development", 20), ("confirmation", 36)):
        run = json.loads((directory / f"{name}.json").read_text())
        samples = run["rows"]
        if (
            run["series"] != name
            or len(samples) != size
            or len({(r["format"], r["case"], r["expected"]) for r in samples}) != size
            or any(
                r["disposition"] != "needs_review" or (r["first"] != "missing" and r["advisory"] != "missing")
                for r in samples
            )
            or run["counts"]
            != {
                k: dict(Counter(r[k] for r in samples))
                for k in ("first", "advisory", "status", "disposition")
            }
        ):
            raise ValueError("inconsistent suggestion metrics")
        glyphs[name] = dict(
            samples=size,
            first=sum(r["first"] == "correct" for r in samples),
            additional=sum(r["advisory"] == "correct" for r in samples),
            abstain=sum(r["first"] == r["advisory"] == "missing" for r in samples),
        )
    return dict(
        groups=groups,
        samples=[
            dict(
                id=row["index"],
                style=row["group"],
                conflict=row["expected"] == "mismatch",
                grades={e: [row[e][k] for k in keys] for e in engines[:-1]},
            )
            for row in rows
        ],
        glyphs=glyphs,
        workflow=dict(samples=len(after), held=sum(r["normalized_held"] for r in after)),
    )


def language_comparison(directory: Path) -> dict[str, object]:
    """Group the same sources by format and script. Never publish OCR text or source hashes."""
    import re
    from collections import Counter
    from typing import Any

    fields = ("merchant", "receipt_no", "address", "subtotal", "tax_rate", "tax_amount", "total")

    def summarize(rows: list[dict[str, Any]], mode: str) -> dict[str, int]:
        results = [r[mode] for r in rows]
        grades = Counter(g for a in results for g in a["fields"].values())
        return dict(
            pages=len(rows),
            classified=sum(a["classified"] for a in results),
            expected=sum(r["expected"] for r in rows),
            exact=grades["exact"],
            wrong=grades["wrong"],
            missing=grades["missing"],
            unlocated=grades["unlocated"],
            false_fills=grades["false_fill"],
            language_match=sum(r[mode]["language"] == r["script"] for r in rows),
            clean_totals=sum(not r["conflict"] and r[mode]["normalized_total"] for r in rows),
            clean=sum(not r["conflict"] for r in rows),
            conflict_held=sum(r["conflict"] and r[mode]["total_held"] for r in rows),
            conflicts=sum(r["conflict"] for r in rows),
            auto_accepted=sum(a["total_accepted"] for a in results),
        )

    sources = set()
    studies: dict[str, object] = {}
    for name, start in (("development", 5201), ("confirmation", 7601)):
        report = json.loads((directory / f"{name}.json").read_text())
        rows = report["rows"]
        if (
            report["method"] != "latin-shapes-v1"
            or report["series"] != name
            or report["start"] != start
            or len(rows) != 12
        ):
            raise ValueError("unexpected language study")
        for i, r in enumerate(rows):
            if (
                r["format"] != ("pdf", "png", "jpeg")[i // 4]
                or r["script"] != ("eng" if i % 2 else "chi_sim")
                or r["conflict"] is not (i in (6, 7))
                or count(r["expected"]) != (6 if i in (8, 9) else 7)
                or not re.fullmatch("[0-9a-f]{64}", r["source"])
                or r["source"] in sources
            ):
                raise ValueError("unpaired language evaluation")
            sources.add(r["source"])
            for mode in ("chi_sim", "auto"):
                a = r[mode]
                analysis = a["analysis"]
                if (
                    mode == "auto"
                    and (
                        not analysis
                        or analysis["method"] != report["method"]
                        or analysis["language"] != a["language"]
                        or a["language"] not in ("eng", "chi_sim")
                    )
                ) or (mode == "chi_sim" and (analysis is not None or a["language"] != "chi_sim")):
                    raise ValueError("inconsistent language route")
                if (
                    a["status"] not in ("succeeded", "partial")
                    or set(a["fields"]) != set(fields)
                    or any(
                        type(a[k]) is not bool
                        for k in ("classified", "normalized_total", "total_held", "total_accepted")
                    )
                    or any(
                        a["fields"][k]
                        not in (
                            ("false_fill", "absent")
                            if k == "tax_rate" and i in (8, 9)
                            else ("exact", "wrong", "unlocated", "missing")
                        )
                        for k in fields
                    )
                ):
                    raise ValueError("invalid language scores")
        groups = {}
        for selection in ("all", "pdf", "png", "jpeg", "chi_sim", "eng"):
            cohort = [r for r in rows if selection in ("all", r["format"], r["script"])]
            groups[selection] = {mode: summarize(cohort, mode) for mode in ("chi_sim", "auto")}
        if report["totals"] != groups["all"]:
            raise ValueError("inconsistent language totals")
        studies[name] = groups
    return studies


def deskew_comparison(directory: Path) -> dict[str, object]:
    """Validate the tilted scans and their upright twins before publishing counts."""
    fields = {
        "purchase_contract": {"contract_no", "amount"},
        "vat_invoice": {"invoice_no", "total"},
        "purchase_receipt": {"receipt_no", "subtotal", "total"},
    }
    angles = (1.5, -3.2, 5.8, -7.0, -4.5, 2.3, -6.1, 3.5, 8.0, -2.2, -4.1, 5.0)
    groups: dict[str, Any] = {}
    seen: set[str] = set()
    for upright in (False, True):
        pair: dict[str, list[dict[str, Any]]] = {}
        suffix = "-upright" if upright else ""
        for mode in ("baseline", "deskew"):
            report = json.loads((directory / f"confirmation-{mode}{suffix}.json").read_text())
            rows = report["rows"]
            if (
                report["series"] != "confirmation"
                or report["mode"] != mode
                or report["upright"] is not upright
                or len(rows) != len(angles)
                or report["version"] != "tesseract 4.1.1"
                or report["scope"] != "synthetic CPU scans, fixed templates, 250 DPI, no native text"
            ):
                raise ValueError("wrong deskew population")
            for i, row in enumerate(rows):
                label = ("purchase_contract", "vat_invoice", "purchase_receipt", "purchase_receipt")[i % 4]
                if (
                    row["seed"] != 674021 + i
                    or row["format"] != ("png", "jpeg", "pdf")[i // 4]
                    or row["label"] != label
                    or set(row["fields"]) != fields[label]
                    or row["skew"] != (0 if upright else angles[i])
                    or type(row["template"]) is not bool
                    or count(row["accepted"]) != 0
                    or any(
                        len(row[k]) != 64 or any(c not in "0123456789abcdef" for c in row[k])
                        for k in ("source", "render")
                    )
                ):
                    raise ValueError("invalid deskew controls")
                if mode == "baseline":
                    if row["source"] in seen or any(
                        row[k] is not None for k in ("reason", "correction", "original")
                    ):
                        raise ValueError("duplicate or corrected baseline")
                    seen.add(row["source"])
                else:
                    old = pair["baseline"][i]
                    if (
                        row["source"] != old["source"]
                        or row["original"] != old["render"]
                        or bool(row["correction"]) != (row["reason"] == "corrected")
                        or bool(row["correction"]) != (old["render"] != row["render"])
                        or (upright and (row["correction"] != 0 or row["fields"] != old["fields"]))
                    ):
                        raise ValueError("deskew result does not match control")
            grades = [v for r in rows for v in r["fields"].values()]
            totals = dict(
                samples=len(rows),
                templates=sum(r["template"] for r in rows),
                targets=len(grades),
                corrected=sum(bool(r["correction"]) for r in rows),
                accepted=0,
            )
            scores = {k: grades.count(k) for k in ("exact", "wrong", "held", "unlocated")}
            if sum(scores.values()) != len(grades) or report["totals"] != totals | scores:
                raise ValueError("deskew score mismatch")
            pair[mode] = rows
        for fmt in ("all", "png", "jpeg", "pdf"):
            group = groups.setdefault(fmt, {})
            entry = group["upright" if upright else "tilted"] = {}
            for mode, rows in pair.items():
                selected = [r for r in rows if fmt in ("all", r["format"])]
                grades = [v for r in selected for v in r["fields"].values()]
                entry[mode] = dict(
                    pages=len(selected),
                    corrected=sum(bool(r["correction"]) for r in selected),
                    exact=grades.count("exact"),
                    total=len(grades),
                    held=grades.count("held"),
                    wrong=grades.count("wrong"),
                    unlocated=grades.count("unlocated"),
                )
    return groups


def recovery_comparison(directory: Path) -> dict[str, object]:
    """Validate matched controls before displaying any recovery figures."""
    from collections import Counter

    baseline = (TARGET.parent / "augment12/results.json").read_bytes()
    reference = json.loads(baseline)
    before = {(r["source"], r["variant"]): r for r in reference["rows"]}
    checks = {
        (seed, v)
        for seed in range(854020, 854023)
        for v in ("original", "motion_blur", "vertical", "stamp", "rotation")
    }
    seen: set[str] = set()
    result: dict[str, object] = {}
    for group, expected in [("development", set(before)), ("confirmation", checks)]:
        doc = json.loads((directory / f"{group}.json").read_bytes())
        rows = doc["rows"]
        if (
            doc["options"] != reference["options"]
            or doc["version"] != reference["version"]
            or doc["group"] != group
            or doc["method"] != "scan-recovery-v1"
            or doc["baseline_sha256"]
            != (hashlib.sha256(baseline).hexdigest() if group == "development" else None)
            or len(before) != 39
            or len(rows) != len(expected)
            or {(r["source"], r["variant"]) for r in rows} != expected
        ):
            raise ValueError("unpaired recovery population")
        for r in rows:
            source = r["sha256"]
            if len(source) != 64 or source in seen or r["accepted"] != 0:
                raise ValueError("invalid scan or acceptance")
            seen.add(source)
            if group == "development":
                original = before[(r["source"], r["variant"])]
                if r["before"] != original["fields"] or source != original["sha256"]:
                    raise ValueError("changed baseline")
            for side in ("before", "after"):
                fields = r[side]
                if set(fields) != {"contract_no", "amount"}:
                    raise ValueError("missing target")
                for k, v in fields.items():
                    hidden = k == "amount" and r["variant"] == "occlusion"
                    if v not in ({"masked", "unsafe"} if hidden else {"exact", "wrong", "held", "unlocated"}):
                        raise ValueError("invalid visibility or grade")
            op = r["recovery"]
            if op["method"] != doc["method"] or bool(r["input_sha256"]) != (
                op["reason"] in ("red_stamp", "horizontal", "vertical")
            ):
                raise ValueError("missing recovery input")

        def summary(part: list[dict[str, Any]]) -> dict[str, Any]:
            pairs = [(r["before"][k], r["after"][k]) for r in part for k in ("contract_no", "amount")]
            return dict(
                before=dict(Counter(a for a, _ in pairs)),
                after=dict(Counter(b for _, b in pairs)),
                gained=sum(a != "exact" and b == "exact" for a, b in pairs),
                lost=sum(a == "exact" and b != "exact" for a, b in pairs),
            )

        if summary(rows) != doc["totals"]:
            raise ValueError("score drift")
        groups = {}
        for variant in dict.fromkeys(r["variant"] for r in rows):
            part = [r for r in rows if r["variant"] == variant]
            groups[variant] = dict(
                **summary(part),
                samples=len(part),
                applied=sum(bool(r["input_sha256"] or r["angle_ccw"]) for r in part),
            )
        result[group] = dict(total=doc["totals"], variants=groups)
    return result


def compute() -> dict[str, object]:
    recent = text_comparison(REPORTS / "phase-22/synthetic-chat.json", 81000, 3, standalone=False)
    standalone = text_comparison(REPORTS / "live/deepseek-extract-eval.json", 33000, 20, standalone=True)
    data = json.loads((REPORTS / "phase-41/paired.json").read_text())
    if data["split"] != "synthetic_dev":
        raise ValueError("expected synthetic development data")
    result = []
    sources = None
    for native, dpi in [("auto", 200), ("off", 200), ("off", 250)]:
        (run,) = [x for x in data["runs"] if (x["native"], x["dpi"]) == (native, dpi)]
        ids = [(row["source"], row["page"], row["expected"], row["targets"]) for row in run["rows"]]
        if sources is None:
            sources = ids
        if sources != ids or len(ids) != 12:
            raise ValueError("unpaired evaluation")
        summary = {}
        for template in TEMPLATES:
            rows = [r for r in run["rows"] if r["expected"] == template]
            summary[template] = dict(
                correct=sum(len(r["matched"]) for r in rows), total=sum(len(r["targets"]) for r in rows)
            )
        if (
            sum(v["correct"] for v in summary.values()) != run["matched"]
            or sum(v["total"] for v in summary.values()) != run["targets"]
        ):
            raise ValueError("inconsistent extraction metrics")
        result.append(
            dict(
                native=native,
                dpi=dpi,
                correct=count(run["matched"]),
                total=count(run["targets"]),
                templates=summary,
                foreign=count(run["foreign"]),
            )
        )
    # This is a separate installed-wheel check of the held contract amount.
    # Never add review-only proposals to automatically extracted values.
    package = json.loads((REPORTS / "phase-43/initial-package.json").read_text())
    check = package["installed_cpu_batch"]["prefix_review"]
    if (
        check["split_pages"] != 4
        or check["auto_accepted"] is not False
        or not all(
            check[k] is True
            for k in (
                "source_pages_reused",
                "proposal_matches_truth",
                "normalized_held",
                "pending_in_workbook",
            )
        )
    ):
        raise ValueError("inconsistent amount review fixture")
    return dict(
        recovery=recovery_comparison(REPORTS / "phase-54"),
        deskew=deskew_comparison(REPORTS / "phase-51"),
        language=language_comparison(REPORTS / "phase-50"),
        engines=engine_comparison(REPORTS / "phase-49"),
        retries=retry_comparison(REPORTS / "phase-48/paired.json"),
        orientation={
            "confirmation": orientation_pairs("confirmation", "confirmation", "confirmation-upright", 731601),
            "replication": orientation_pairs("replication", "after-repair", "after-upright", 526401),
        },
        amount_review=dict(checked=1, proposal_matches=1, automatic_accepts=0),
        **recent,
        standalone=standalone,
        runs=result,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--check", action="store_true", help="Check every study in the full repository")
    modes.add_argument(
        "--check-deskew", action="store_true", help="Check the scan comparison in a source distribution"
    )
    args = parser.parse_args()
    if args.check_deskew:
        if json.loads(TARGET.read_bytes())["recovery"] != recovery_comparison(REPORTS / "phase-54"):
            raise SystemExit("mismatched scan recovery results")
        if json.loads(TARGET.read_bytes())["deskew"] != deskew_comparison(REPORTS / "phase-51"):
            raise SystemExit("scan counts do not match the paired evidence")
        raise SystemExit(0)
    text = json.dumps(compute(), indent=2) + "\n"
    if args.check:
        if TARGET.read_text() != text:
            raise SystemExit("run tools/build_extraction_study.py to refresh the synthetic summary")
    else:
        TARGET.write_text(text)
