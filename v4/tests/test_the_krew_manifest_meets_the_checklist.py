"""The krew manifest meets what krew asks of a new plugin (#318).

The only submission so far was closed with a review: the name `kq` was too terse and
`caveats` carried usage strings. krew's pre-submit checklist also requires the license
file to be in the archive and extracted at install.
"""
from __future__ import annotations

import re
from pathlib import Path

import yaml

_REPO_ROOT = Path(__file__).resolve().parents[2]
_MANIFEST = _REPO_ROOT / ".krew.yaml"
_BINARIES = _REPO_ROOT / ".github" / "workflows" / "release-binaries.yml"


def _manifest() -> dict:
    """The template with krew-release-bot's directives replaced, so it parses as YAML."""
    text = _MANIFEST.read_text(encoding="utf-8")
    text = re.sub(r"\{\{addURIAndSha [^}]*\{\{ \.TagName \}\}[^}]*\}\}", "uri: x", text)
    text = text.replace("{{ .TagName }}", "v0.0.0")
    return yaml.safe_load(text)


def test_the_plugin_is_named_after_the_project():
    assert _manifest()["metadata"]["name"] == "kubeintellect"


def test_every_platform_installs_the_binary_and_the_license():
    platforms = _manifest()["spec"]["platforms"]
    assert len(platforms) == 4
    for platform in platforms:
        installed = [entry["from"] for entry in platform["files"]]
        assert sorted(installed) == ["LICENSE", "kq"], platform["selector"]
        assert platform["bin"] == "kq"


def test_the_release_archives_carry_the_license():
    jobs = yaml.safe_load(_BINARIES.read_text(encoding="utf-8"))["jobs"]
    package = next(s["run"] for s in jobs["build"]["steps"] if s.get("name") == "Package")
    assert "cp LICENSE staging/" in package
    assert re.search(r"tar -czf .* -C staging kq LICENSE\b", package), package
    assert (_REPO_ROOT / "LICENSE").is_file()


def test_caveats_carry_no_usage_strings():
    caveats = _manifest()["spec"]["caveats"]
    for usage in ("KUBE_Q_", "export ", "kubectl ", "helm ", "--"):
        assert usage not in caveats, usage


def test_the_manifest_does_not_promise_more_approval_than_the_product_gives():
    """Auto-approval exists, so "every change is approved by a person" is not true."""
    description = " ".join(_manifest()["spec"]["description"].split()).lower()
    assert "unless you turn on auto-approval" in description
