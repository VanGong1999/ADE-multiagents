"""Secret and internal-address scan over git-tracked files (NFR-08, AGENTS: no keys, internal addresses or
private configuration in the repository).

Findings are reported as ``path:line:rule`` only - the matched text is never printed. Files that must
contain look-alike values (SSRF tests use RFC 1918 literals; redaction tests use fake key shapes) are
allowlisted per file and rule in ``ALLOW`` with the reason; anything else fails the scan."""

from __future__ import annotations

import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RULES: dict[str, re.Pattern[str]] = {
    "private_key": re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH |DSA |ENCRYPTED )?PRIVATE KEY-----"),
    "openai_style_key": re.compile(r"\bsk-[A-Za-z0-9]{32,}\b"),
    "aws_access_key": re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    "github_token": re.compile(r"\bgh[pousr]_[A-Za-z0-9]{36,}\b"),
    "dsn_password": re.compile(r"\b[a-z+]+://[^/\s:@'\"]+:[^@\s/'\"]{3,}@"),
    "bearer_literal": re.compile(r"Bearer [A-Za-z0-9._\-]{40,}"),
    "private_ipv4": re.compile(
        r"\b(?:10\.\d{1,3}|172\.(?:1[6-9]|2\d|3[01])|192\.168|100\.(?:6[4-9]|[7-9]\d|1[01]\d|12[0-7]))\.\d{1,3}\.\d{1,3}\b"
    ),
    "reserved_service_port": re.compile(r"(?:[\w.-]*[.-][\w.-]+|localhost|\]|(?<=://)[\w-]+):[1-9]\d{3,4}\b"),
}
ALLOW: dict[str, dict[str, str]] = {
    "tests/security/test_egress_ssrf.py": {"private_ipv4": "SSRF guard must refuse these literal ranges"},
    "tools/secret_scan.py": {r: "rule definitions" for r in RULES},
    "tests/unit/test_secret_scan.py": {r: "scanner self-test fixtures" for r in RULES},
    "src/omniocr/egress/transport.py": {"private_ipv4": "CGNAT range the egress guard refuses"},
    "tests/agent/test_tool_results.py": {"private_ipv4": "reason-code parser drops a synthetic address"},
    "tests/contract/test_lineage_dedupe.py": {
        "private_ipv4": "endpoint allowlists must not enter the lineage key",
        "reserved_service_port": "same: proves reserved ports never reach lineage",
    },
    "tests/security/test_deepseek_contract_suite.py": {
        "private_ipv4": "hidden reasoning with an address is dropped"
    },
    "tests/security/test_egress.py": {"private_ipv4": "IP-literal origins are refused"},
    "tests/unit/test_adr_compat.py": {
        "private_ipv4": "registry invariant rejects address literals",
        "reserved_service_port": "registry invariant rejects port literals",
    },
}
SKIP_SUFFIXES = {".png", ".jpg", ".jpeg", ".pdf", ".gif", ".webp", ".ico", ".woff", ".woff2", ".lock"}


# These are literal test cases for local or rejected destinations. Match only the
# exact fixture in its test, keeping the rule active for the rest of the file.
TEST_ENDPOINTS = {
    "tests/unit/test_mac_distribution.py": ("127.0.0.1:" + "54321",),
    "tests/security/test_egress.py": ("api.deepseek.com:" + "8443",),
    "tests/security/test_egress_ssrf.py": ("10.9.9.9:" + "3128",),
    "tests/security/test_oidc_sso.py": ("127.0.0.1:" + "9000",),
    "tests/unit/test_local_mineru.py": ("127.0.0.1:" + "18765",),
    "tests/unit/test_mineru_output.py": ("127.0.0.1:" + "19101",),
    "tests/unit/test_paired_local.py": ("127.0.0.1:" + "19101", "127.0.0.1:" + "19102"),
}


def scan_text(path: str, text: str) -> list[tuple[str, int, str]]:
    allowed = ALLOW.get(path, {})
    out = []
    for n, line in enumerate(text.splitlines(), 1):
        for rule, rx in RULES.items():
            candidate = line
            if rule == "reserved_service_port":
                for value in TEST_ENDPOINTS.get(path, ()):
                    candidate = candidate.replace(value, "")
            if rule not in allowed and rx.search(candidate):
                out.append((path, n, rule))
    return out


def tracked() -> list[str]:
    git = shutil.which("git")
    if git is None:
        raise SystemExit("secret-scan: git not found")
    res = subprocess.run([git, "ls-files", "-z"], cwd=ROOT, capture_output=True, check=True)
    return [p for p in res.stdout.decode().split("\0") if p]


def main() -> int:
    findings = []
    files = 0
    for rel in tracked():
        p = ROOT / rel
        if p.suffix.lower() in SKIP_SUFFIXES or not p.is_file() or p.stat().st_size > 2_000_000:
            continue
        try:
            text = p.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        files += 1
        findings += scan_text(rel, text)
    for path, line, rule in findings:
        print(f"{path}:{line}:{rule}")
    print(f"secret-scan: {files} files, {len(findings)} findings")
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main())
