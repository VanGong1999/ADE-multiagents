"""SBOM and licence inventory from the lock files (NFR-08), fully offline.

* Python: ``uv.lock`` gives exact versions and artifact hashes; the runtime set is the closure of the
  project's dependencies (including optional extras), everything else is development-only. Licences come
  from version-matched installations or verified wheel metadata (License-Expression, License, classifiers).
* Web: ``web/package-lock.json`` gives versions, integrity hashes, licence and the dev flag.

Policy: runtime packages must carry a licence on the allow list; ``REVIEW`` licences (weak copyleft)
are listed for a human decision, ``DENY`` or unknown runtime licences fail the check. Output is
deterministic (no timestamps), so two runs on the same lock files are byte-identical.

Usage: ``python tools/sbom.py [--out DIR] [--check]``."""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import re
import sys
import tomllib
import zipfile
from email.parser import BytesParser
from importlib import metadata
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
ALLOW = {
    "MIT",
    "MIT-CMU",
    "BSD-2-Clause",
    "BSD-3-Clause",
    "Apache-2.0",
    "ISC",
    "PSF-2.0",
    "Python-2.0",
    "0BSD",
    "Unlicense",
    "CC0-1.0",
    "BlueOak-1.0.0",
    "Zlib",
    "HPND",
    "CC-BY-4.0",
    "MIT-0",
}
REVIEW = {"MPL-2.0", "LGPL-2.1-or-later", "LGPL-3.0-or-later", "LGPL-3.0-only", "LGPL-2.1-only"}
DENY_RE = re.compile(r"\b(A?GPL|SSPL|BUSL|Commons-Clause|proprietary)\b", re.I)
CLASSIFIER = {
    "MIT License": "MIT",
    "BSD License": "BSD-3-Clause",
    "Apache Software License": "Apache-2.0",
    "ISC License (ISCL)": "ISC",
    "Python Software Foundation License": "PSF-2.0",
    "Mozilla Public License 2.0 (MPL 2.0)": "MPL-2.0",
    "GNU Lesser General Public License v3 (LGPLv3)": "LGPL-3.0-only",
    "GNU Library or Lesser General Public License (LGPL)": "LGPL-3.0-or-later",
    "The Unlicense (Unlicense)": "Unlicense",
    "Historical Permission Notice and Disclaimer (HPND)": "HPND",
}
ALIASES = {
    "MIT License": "MIT",
    "BSD": "BSD-3-Clause",
    "BSD License": "BSD-3-Clause",
    "Apache 2.0": "Apache-2.0",
    "Apache License 2.0": "Apache-2.0",
    "Apache Software License": "Apache-2.0",
    "Apache-2": "Apache-2.0",
    "PSF": "PSF-2.0",
    "LGPL-3.0": "LGPL-3.0-only",
    "LGPLv3": "LGPL-3.0-only",
}


def _norm(lic: str) -> str:
    lic = lic.strip()
    return ALIASES.get(lic, lic)


ORDER = ["allow", "review", "unknown", "deny"]


def _leaf(lic: str) -> str:
    lic = _norm(lic)
    if lic in ALLOW:
        return "allow"
    if lic in REVIEW or lic.startswith("LicenseRef-"):
        return "review"
    if DENY_RE.search(lic) and "LGPL" not in lic:
        return "deny"
    return "unknown"


def classify(expr: str | None) -> str:
    """allow / review / unknown / deny for an SPDX expression: OR takes the best option, AND the worst,
    AND binds tighter than OR, parentheses group."""
    if not expr:
        return "unknown"
    tokens = re.findall(r"\(|\)|[^\s()]+", expr)
    pos = 0

    def atom() -> str:
        nonlocal pos
        tok = tokens[pos]
        pos += 1
        if tok == "(":
            v = disj()
            if tokens[pos] != ")":
                raise ValueError("unclosed licence group")
            pos += 1
            return v
        if tok == ")" or tok.upper() in ("AND", "OR"):
            raise ValueError("expected licence")
        return _leaf(tok)

    def conj() -> str:
        nonlocal pos
        v = atom()
        while pos < len(tokens) and tokens[pos].upper() == "AND":
            pos += 1
            v = max(v, atom(), key=ORDER.index)
        return v

    def disj() -> str:
        nonlocal pos
        v = conj()
        while pos < len(tokens) and tokens[pos].upper() == "OR":
            pos += 1
            v = min(v, conj(), key=ORDER.index)
        return v

    if not any(t.upper() in ("AND", "OR") for t in tokens):
        return _leaf(expr)
    try:
        result = disj()
        return result if pos == len(tokens) else "unknown"
    except (IndexError, ValueError, RecursionError):
        return "unknown"


def _license(md: Any) -> str | None:
    if md.get("License-Expression"):
        return str(md["License-Expression"])
    found = [
        CLASSIFIER[c.split(" :: ")[-1]]
        for c in md.get_all("Classifier") or []
        if c.startswith("License ::") and c.split(" :: ")[-1] in CLASSIFIER
    ]
    if found:
        return " OR ".join(sorted(set(found)))
    raw = (md.get("License") or "").strip()
    return _norm(raw) if raw and len(raw) < 200 and "\n" not in raw else None


def _wheel_license(package: dict[str, Any], record: dict[str, str], folder: Path | None) -> str:
    """Bind the offline evidence to a locked wheel. Optional recheck never executes wheel code."""
    name = package["name"]
    if package["version"] != record["version"] or not any(
        w["hash"] == record["hash"] and w["url"].split("/")[-1] == record["wheel"]
        for w in package.get("wheels", [])
    ):
        raise ValueError(f"stale wheel evidence for {name}")
    if folder is not None:
        wheel = folder / record["wheel"]
        with wheel.open("rb") as stream:
            if "sha256:" + hashlib.file_digest(stream, "sha256").hexdigest() != record["hash"]:
                raise ValueError(f"wheel digest mismatch for {name}")
            with zipfile.ZipFile(stream) as z:
                (entry,) = [n for n in z.namelist() if n.endswith(".dist-info/METADATA")]
                data = z.read(entry)
        md = BytesParser().parsebytes(data)
        if (
            hashlib.sha256(data).hexdigest() != record["metadata_sha256"]
            or _key(md["Name"]) != _key(name)
            or md["Version"] != package["version"]
            or _license(md) != record["license"]
        ):
            raise ValueError(f"wheel metadata mismatch for {name}")
    return record["license"]


def _key(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def python_components(lock: dict[str, Any], wheel_dir: Path | None = None) -> list[dict[str, Any]]:
    records = json.loads((ROOT / "docs/licenses/wheel-metadata.json").read_text())
    pkgs = {_key(p["name"]): p for p in lock["package"]}
    root = next(p for p in lock["package"] if p.get("source", {}).get("editable") == ".")
    runtime: set[str] = set()
    todo = list(root.get("dependencies", []))
    for dependencies in root.get("optional-dependencies", {}).values():
        todo.extend(dependencies)
    while todo:
        dep = todo.pop()
        k = _key(dep["name"])
        extras = tuple(dep.get("extra", []))
        if k in runtime and not extras:
            continue
        runtime.add(k)
        p = pkgs[k]
        todo += p.get("dependencies", [])
        for ex in extras:
            todo += p.get("optional-dependencies", {}).get(ex, [])
    out = []
    for k, p in sorted(pkgs.items()):
        if p is root:
            continue
        hashes = sorted(
            {w["hash"] for w in p.get("wheels", [])} | ({p["sdist"]["hash"]} if "sdist" in p else set())
        )
        lic = None
        if k in records:
            lic = _wheel_license(p, records[k], wheel_dir)
        else:
            try:
                if metadata.version(p["name"]) != p["version"]:
                    raise ValueError(f"installed version differs from uv.lock for {k}")
                lic = _license(metadata.metadata(p["name"]))
            except metadata.PackageNotFoundError:
                pass
        out.append(
            {
                "ecosystem": "pypi",
                "name": p["name"],
                "version": p["version"],
                "scope": "runtime" if k in runtime else "dev",
                "license": lic,
                "policy": classify(lic),
                "hashes": hashes,
            }
        )
    return out


def web_components(lock: dict[str, Any]) -> list[dict[str, Any]]:
    out = []
    for path, p in sorted(lock["packages"].items()):
        if not path:
            continue
        lic = p.get("license")
        out.append(
            {
                "ecosystem": "npm",
                "name": path.split("node_modules/")[-1],
                "version": p.get("version"),
                "scope": "dev" if p.get("dev") else "runtime",
                "license": lic,
                "policy": classify(lic),
                "hashes": [p["integrity"]] if p.get("integrity") else [],
            }
        )
    return out


def _hash(value: str) -> dict[str, str]:
    if value.startswith("sha256:"):
        digest = bytes.fromhex(value[7:])
        size = 32
    elif value.startswith("sha512-"):
        digest = base64.b64decode(value[7:], validate=True)
        size = 64
    else:
        raise ValueError("unsupported lockfile digest")
    if len(digest) != size:
        raise ValueError("invalid lockfile digest size")
    return {"alg": f"SHA-{size * 8}", "content": digest.hex()}


def cyclonedx(components: list[dict[str, Any]], version: str) -> dict[str, Any]:
    def purl(c: dict[str, Any]) -> str:
        return f"pkg:{c['ecosystem']}/{c['name']}@{c['version']}"

    return {
        "bomFormat": "CycloneDX",
        "specVersion": "1.5",
        "version": 1,
        "metadata": {"component": {"type": "application", "name": "omniocr", "version": version}},
        "components": [
            {
                "type": "library",
                "name": c["name"],
                "version": c["version"],
                "purl": purl(c),
                "scope": "required" if c["scope"] == "runtime" else "excluded",
                **({"licenses": [{"expression": c["license"]}]} if c["license"] else {}),
                "hashes": [_hash(h) for h in c["hashes"]],
            }
            for c in components
        ],
    }


def _ref(c: dict[str, Any]) -> str:
    return f"{c['ecosystem']}:{c['name']}@{c['version']}"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(ROOT / "docs" / "licenses"))
    ap.add_argument("--check", action="store_true", help="exit 1 on denied or unknown runtime licences")
    ap.add_argument("--verify-wheels", type=Path, help="check pinned metadata against local wheel files")
    args = ap.parse_args(argv)
    uv = tomllib.loads((ROOT / "uv.lock").read_text())
    npm = json.loads((ROOT / "web" / "package-lock.json").read_text())
    version = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["version"]
    comps = python_components(uv, args.verify_wheels) + web_components(npm)
    if any(not c["hashes"] for c in comps):
        raise ValueError("missing lockfile artifact digest")
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "sbom.cdx.json").write_text(json.dumps(cyclonedx(comps, version), indent=1, sort_keys=True) + "\n")
    (out / "inventory.json").write_text(json.dumps(comps, indent=1, sort_keys=True) + "\n")
    lines = [
        "# 第三方许可清单 / Third-party licence inventory",
        "",
        "由 `tools/sbom.py` 从 `uv.lock` 与 `web/package-lock.json` 生成，勿手改。/ Generated; do not edit.",
        "",
        "| ecosystem | name | version | scope | license | policy |",
        "|---|---|---|---|---|---|",
        *(
            "| "
            + " | ".join(
                [c["ecosystem"], c["name"], str(c["version"]), c["scope"], c["license"] or "—", c["policy"]]
            )
            + " |"
            for c in comps
        ),
        "",
    ]
    (out / "THIRD_PARTY.md").write_text("\n".join(lines))
    runtime = [c for c in comps if c["scope"] == "runtime"]
    bad = [c for c in runtime if c["policy"] in ("deny", "unknown")]
    review = [c for c in runtime if c["policy"] == "review"]
    summary = {
        "components": len(comps),
        "runtime": len(runtime),
        "by_policy": {
            p: sum(1 for c in runtime if c["policy"] == p) for p in ("allow", "review", "unknown", "deny")
        },
        "wheel_metadata": sorted(json.loads((ROOT / "docs/licenses/wheel-metadata.json").read_text())),
        "review": [f"{_ref(c)} {c['license']}" for c in review],
        "blocking": [f"{_ref(c)} {c['license']}" for c in bad],
    }
    print(json.dumps(summary, indent=1))
    return 1 if args.check and bad else 0


if __name__ == "__main__":
    sys.exit(main())
