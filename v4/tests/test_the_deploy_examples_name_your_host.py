"""A deployment example must not point your install at somebody else's host.

The VM scripts hardcoded `api.kubeintellect.com`, the project's own server, and its
certificate mailbox. That server is retired, and a copied script asked Let's Encrypt for a
certificate the person running it could never obtain. The examples now name a placeholder, and
the scripts take your host name and refuse to run without it.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
V4 = ROOT / "v4"
# v2 is the published documentation site; v3 carries the same pages and scripts.
GENERATIONS = ("v2", "v3", "v4")

_FILES = sorted(
    [
        *(f for g in GENERATIONS for f in (ROOT / g / "deploy").rglob("*.example")),
        *(f for g in GENERATIONS for f in (ROOT / g / "scripts" / "vm").glob("*.sh")),
        ROOT / "scripts" / "demo" / "build_demo_cast.py",
    ]
)
_PAGES = sorted(f for g in ("v2", "v3") for f in [ROOT / g / "README.md", *(ROOT / g / "docs").rglob("*.md")])


@pytest.mark.parametrize("path", _FILES, ids=lambda p: str(p.relative_to(ROOT)))
def test_no_example_names_the_project_s_own_host_or_mailbox(path):
    text = path.read_text(encoding="utf-8")
    assert "api.kubeintellect.com" not in text
    assert "@kubeintellect.com" not in text
    assert "20.119.62.10" not in text


@pytest.mark.parametrize("path", _PAGES, ids=lambda p: str(p.relative_to(ROOT)))
def test_no_older_page_offers_the_retired_hosted_server(path):
    text = path.read_text(encoding="utf-8")
    for retired in ("api.kubeintellect.com", "ki-ro-dev", "[Browser demo]", "[Live Demo]", "start querying immediately", "public browser demo"):
        assert retired not in text, retired


def _run(generation: str, script: str, tmp_path: Path, **env: str):
    """Run a VM script with a `sudo` that only records what it was asked to do."""
    stub = tmp_path / "bin"
    stub.mkdir(exist_ok=True)
    sudo = stub / "sudo"
    sudo.write_text(
        '#!/bin/sh\necho "$*" >> "$SUDO_LOG"\nif [ "$1" = tee ]; then cat > "$SUDO_OUT"; fi\n',
        encoding="utf-8",
    )
    sudo.chmod(0o755)
    log, out = tmp_path / "sudo.log", tmp_path / "vhost"
    result = subprocess.run(
        ["bash", str(ROOT / generation / "scripts" / "vm" / script)],
        env={"PATH": f"{stub}{os.pathsep}/usr/bin{os.pathsep}/bin", "SUDO_LOG": str(log), "SUDO_OUT": str(out), **env},
        capture_output=True,
        encoding="utf-8",
        timeout=60,
        check=False,
    )
    return result, log, out


_GOOD = {"DOMAIN": "ki.example.org", "CERT_EMAIL": "ops@example.org"}


@pytest.mark.parametrize("generation", GENERATIONS)
@pytest.mark.parametrize(
    "script,missing",
    [("setup-nginx.sh", "DOMAIN"), ("setup-tls.sh", "DOMAIN"), ("setup-tls.sh", "CERT_EMAIL")],
)
def test_a_script_refuses_to_guess(generation, script, missing, tmp_path):
    env = {k: v for k, v in _GOOD.items() if k != missing}
    result, log, _ = _run(generation, script, tmp_path, **env)
    assert result.returncode != 0
    assert missing in result.stderr
    assert not log.exists(), "nothing may be changed before the refusal"


@pytest.mark.parametrize("generation", GENERATIONS)
@pytest.mark.parametrize("script", ["setup-nginx.sh", "setup-tls.sh"])
def test_a_host_name_that_is_not_one_is_refused(generation, script, tmp_path):
    result, log, _ = _run(generation, script, tmp_path, **{**_GOOD, "DOMAIN": "ki.example.org; return 200"})
    assert result.returncode != 0
    assert not log.exists()


@pytest.mark.parametrize("generation", GENERATIONS)
@pytest.mark.parametrize("script", ["setup-nginx.sh", "setup-tls.sh"])
def test_your_host_name_reaches_the_nginx_config(generation, script, tmp_path):
    result, log, out = _run(generation, script, tmp_path, **_GOOD)
    assert result.returncode == 0, result.stderr
    vhost = out.read_text(encoding="utf-8")
    assert "server_name ki.example.org;" in vhost
    assert "__DOMAIN__" not in vhost
    assert "proxy_set_header     X-Real-IP $remote_addr;" in vhost, "nginx variables stay literal"
    if script == "setup-tls.sh":
        assert "/etc/letsencrypt/live/ki.example.org/fullchain.pem" in vhost
        assert "return 301 https://$host$request_uri;" in vhost
        assert "-d ki.example.org" in log.read_text(encoding="utf-8")
        assert "-m ops@example.org" in log.read_text(encoding="utf-8")


@pytest.mark.parametrize("guide", ["v4/docs/deploy/hetzner.md", "v4/docs/deploy/cloud.md", "v3/docs/deploy/cloud.md", "v2/docs/deploy/cloud.md"])
def test_the_guides_pass_the_host_name(guide):
    text = (ROOT / guide).read_text(encoding="utf-8")
    assert "DOMAIN=" in text and "CERT_EMAIL=" in text
