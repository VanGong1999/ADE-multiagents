"""NFR-08 supply-chain tools: the secret scanner catches each rule without echoing the value, and the
licence classifier follows SPDX precedence."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit
TOOLS = Path(__file__).resolve().parents[2] / "tools"


def _load(name: str):  # type: ignore[no-untyped-def]
    spec = importlib.util.spec_from_file_location(name, TOOLS / f"{name}.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.mark.parametrize(
    ("line", "rule"),
    [
        ("-----BEGIN OPENSSH PRIVATE KEY-----", "private_key"),
        ("key = 'sk-" + "a1B2" * 9 + "'", "openai_style_key"),
        ("AKIA" + "ABCDEFGHIJKLMNOP", "aws_access_key"),
        ("ghp_" + "x" * 36, "github_token"),
        ("postgresql://svc:" + "hunter22@db/x", "dsn_password"),
        ("Authorization: Bearer " + "t" * 48, "bearer_literal"),
        ("upstream = 192.168.3.4", "private_ipv4"),
        ("url = http://ocr-host:" + "19082/v1", "reserved_service_port"),
    ],
)
def test_each_rule_fires_and_reports_location_only(line: str, rule: str) -> None:
    scan = _load("secret_scan")
    assert scan.scan_text("src/x.py", f"ok\n{line}\n") == [("src/x.py", 2, rule)]
    assert scan.scan_text("src/x.py", "max_chars: int = 8000\nhost 8.8.8.8\n") == []


@pytest.mark.parametrize(
    ("expr", "policy"),
    [
        ("MIT", "allow"),
        ("(Apache-2.0 OR BSD-3-Clause) AND LicenseRef-PdfiumThirdParty", "review"),
        ("Apache-2.0 OR GPL-3.0-only", "allow"),
        ("MIT AND GPL-3.0-only", "deny"),
        ("LGPL-3.0-only", "review"),
        ("AGPL-3.0-or-later", "deny"),
        ("Weird-1.0", "unknown"),
        (None, "unknown"),
    ],
)
def test_licence_classifier(expr: str | None, policy: str) -> None:
    assert _load("sbom").classify(expr) == policy


@pytest.mark.parametrize("expr", ["MIT OR", "(MIT OR GPL-3.0-only", "MIT OR MIT) AND GPL", "MIT AND MIT GPL"])
def test_invalid_licence_syntax_never_passes(expr: str) -> None:
    assert _load("sbom").classify(expr) == "unknown"


def test_npm_integrity_is_in_the_distributed_sbom() -> None:
    import base64

    sbom = _load("sbom")
    digest = bytes(range(64))
    sri = "sha512-" + base64.b64encode(digest).decode()
    package = {"name": "test", "version": "1", "license": "MIT", "integrity": sri}
    components = sbom.web_components({"packages": {"node_modules/test": package}})
    assert sbom.cyclonedx(components, "1")["components"][0]["hashes"] == [
        {"alg": "SHA-512", "content": digest.hex()}
    ]
    components[0]["hashes"] = ["sha512-YQ=="]
    with pytest.raises(ValueError):
        sbom.cyclonedx(components, "1")


def test_uninstalled_runtime_requires_version_and_wheel_bound_evidence(monkeypatch) -> None:
    import tomllib

    sbom = _load("sbom")
    packages = tomllib.loads((TOOLS.parent / "uv.lock").read_text())["package"]
    greenlet = next(p for p in packages if p["name"] == "greenlet")
    root = {"name": "root", "source": {"editable": "."}, "dependencies": [{"name": "greenlet"}]}
    monkeypatch.setattr(sbom.metadata, "version", lambda _: "0.0.1")
    lock = {"package": [root, greenlet]}
    assert sbom.python_components(lock)[0]["license"] == "MIT AND PSF-2.0"
    for changed in ({"version": "1.0.0"}, {"wheels": []}):
        with pytest.raises(ValueError):
            sbom.python_components({"package": [root, greenlet | changed]})


def test_wheel_recheck_rejects_changed_file_or_licence(tmp_path: Path) -> None:
    import hashlib
    import zipfile

    sbom = _load("sbom")
    wheel = tmp_path / "demo.whl"
    data = b"Name: demo\nVersion: 1\nLicense-Expression: MIT\n\n"
    with zipfile.ZipFile(wheel, "w") as z:
        z.writestr("demo-1.dist-info/METADATA", data)
    digest = "sha256:" + hashlib.sha256(wheel.read_bytes()).hexdigest()
    pkg = {"name": "demo", "version": "1", "wheels": [{"hash": digest, "url": wheel.name}]}
    record = {
        "wheel": wheel.name,
        "version": "1",
        "hash": digest,
        "license": "MIT",
        "metadata_sha256": hashlib.sha256(data).hexdigest(),
    }
    assert sbom._wheel_license(pkg, record, tmp_path) == "MIT"
    with pytest.raises(ValueError, match="metadata mismatch"):
        sbom._wheel_license(pkg, record | {"license": "ISC"}, tmp_path)
    wheel.write_bytes(b"truncated")
    with pytest.raises(ValueError, match="digest mismatch"):
        sbom._wheel_license(pkg, record, tmp_path)


def test_unrecorded_missing_runtime_is_unknown(monkeypatch) -> None:
    sbom = _load("sbom")

    def missing(name):
        raise sbom.metadata.PackageNotFoundError(name)

    monkeypatch.setattr(sbom.metadata, "version", missing)
    root = {"name": "root", "source": {"editable": "."}, "dependencies": [{"name": "demo"}]}
    demo = {"name": "demo", "version": "1"}
    assert sbom.python_components({"package": [root, demo]})[0]["policy"] == "unknown"
    monkeypatch.setattr(sbom.metadata, "version", lambda _: "2")
    with pytest.raises(ValueError, match="installed version"):
        sbom.python_components({"package": [root, demo]})
