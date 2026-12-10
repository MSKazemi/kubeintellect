"""The Linux `kq` binaries must start on systems older than the runner that built them.

Frozen with the runner's own Python they needed glibc 2.38 (2.42 in interactive mode), so the
released archives did not start on Ubuntu 22.04, Debian 12 or Rocky Linux 9.
"""

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / ".github" / "workflows" / "release-binaries.yml"


def build_steps() -> list[dict]:
    return yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))["jobs"]["build"]["steps"]


def script(name: str) -> str:
    return next(s["run"] for s in build_steps() if s.get("name") == name)


def test_the_frozen_interpreter_is_not_the_runners():
    assert "--python-preference only-managed" in script("Install kq and PyInstaller")
    assert not any("setup-python" in s.get("uses", "") for s in build_steps())


def test_the_runners_libgcc_is_not_bundled():
    freeze = script("Freeze")
    assert 'startswith("libgcc_s")' in freeze
    # pyinstaller given the script would write a new spec and discard the exclusion
    assert freeze.rstrip().endswith(".freeze/bin/pyinstaller kq.spec")


def test_each_linux_build_is_started_on_an_old_distribution_before_packaging():
    names = [s.get("name") for s in build_steps()]
    step = build_steps()[names.index("Smoke test on an old distribution")]
    assert step["if"] == "matrix.goos == 'linux'"
    assert "ubuntu:20.04@sha256:" in step["run"]
    assert "/d/kq --version" in step["run"]
    assert names.index("Smoke test on an old distribution") < names.index("Package")
