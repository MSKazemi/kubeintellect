"""The Linux `kq` binaries must start on systems older than the runner that built them.

Frozen with the runner's own Python they needed glibc 2.38 (2.42 in interactive mode), so the
released archives did not start on Ubuntu 22.04, Debian 12 or Rocky Linux 9.
"""

import os
import re
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / ".github" / "workflows" / "release-binaries.yml"
SMOKE = "Smoke test on old distributions"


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


def test_each_linux_build_is_started_on_old_distributions_before_packaging():
    names = [s.get("name") for s in build_steps()]
    step = build_steps()[names.index(SMOKE)]
    assert step["if"] == "matrix.goos == 'linux'"
    assert names.index(SMOKE) < names.index("Package")
    # centos:7 has glibc 2.17, the documented floor; ubuntu:20.04 is a second family
    images = re.findall(r"(\S+:\S+)@sha256:[0-9a-f]{64}", script(SMOKE))
    assert images == ["centos:7", "ubuntu:20.04"]


# A stand-in for docker: it answers as a container would, according to $FAKE_KQ.
FAKE_DOCKER = """#!/usr/bin/env bash
typed=$(cat)
echo "$@" >> "$CALLS"
echo "kube-q 0.0.0"
case "$FAKE_KQ" in
  good) echo "Entering offline mode"; [ "$typed" = /quit ] && echo "Goodbye." ;;
  repl_crashes) echo "Entering offline mode"; echo "Goodbye."; exit 1 ;;
  repl_never_starts) echo "Goodbye." ;;
  repl_dies_quietly) echo "Entering offline mode" ;;
esac
"""


def run_smoke_step(tmp_path: Path, behaviour: str) -> tuple[int, list[str]]:
    docker = tmp_path / "docker"
    docker.write_text(FAKE_DOCKER, encoding="utf-8")
    docker.chmod(0o755)
    calls = tmp_path / "calls"
    calls.touch()
    env = {"PATH": f"{tmp_path}:{os.environ['PATH']}", "FAKE_KQ": behaviour, "CALLS": str(calls)}
    # the shell GitHub uses for a `run:` step with no `shell:` key
    done = subprocess.run(
        ["bash", "-e", "-c", script(SMOKE)], env=env, cwd=tmp_path, capture_output=True, timeout=60
    )
    return done.returncode, calls.read_text(encoding="utf-8").splitlines()


def test_the_smoke_test_drives_the_interactive_client_without_a_server(tmp_path):
    code, calls = run_smoke_step(tmp_path, "good")
    assert code == 0
    assert len(calls) == 2
    for call in calls:
        assert "--network none" in call and " -i " in call
        assert "/d/kq --version" in call
        assert call.rstrip().endswith("/d/kq")


@pytest.mark.parametrize("behaviour", ["repl_crashes", "repl_never_starts", "repl_dies_quietly"])
def test_the_smoke_test_fails_when_the_interactive_client_does_not_work(tmp_path, behaviour):
    assert run_smoke_step(tmp_path, behaviour)[0] != 0


def test_the_lines_the_smoke_test_looks_for_are_ones_the_client_prints():
    repl = (ROOT / "v4/packages/kube-q/kube_q/cli/repl.py").read_text(encoding="utf-8")
    wanted = re.findall(r"grep -q '([^']+)'", script(SMOKE))
    assert wanted
    assert all(text in repl for text in wanted)


@pytest.mark.parametrize(
    "page", ["v4/packages/kube-q/README.md", "v4/docs/troubleshooting.md"]
)
def test_users_are_told_the_oldest_glibc_the_binaries_run_on(page):
    text = (ROOT / page).read_text(encoding="utf-8")
    assert "glibc 2.17 or later" in text
    assert "musl" in text
