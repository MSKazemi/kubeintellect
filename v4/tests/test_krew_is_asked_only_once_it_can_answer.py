"""#321 — the krew workflow never ran, and when it does it must not submit too early.

`krew.yml` waits for `release: released`. `release-binaries.yml` publishes the release with
`GITHUB_TOKEN`, and an event created with that token starts no workflow, so nothing ran from
`v2.5.0` to `v2.7.1` while every comment said it would. A dispatch is one of the two events the
token may start, so the release job has to ask for the run itself.

Asking is only safe with a second guard: krew-index closes a first submission that a bot opens
(it did, for `v2.3.1`). Until the manifest is listed there, the workflow submits nothing.
"""
from __future__ import annotations

import os
import stat
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = ROOT / ".github" / "workflows"
ON = True  # PyYAML reads a bare `on:` key as True


def _workflow(name: str) -> dict:
    return yaml.safe_load((WORKFLOWS / name).read_text(encoding="utf-8"))


def _step(workflow: str, job: str, name: str) -> tuple[int, dict]:
    steps = _workflow(workflow)["jobs"][job]["steps"]
    for i, step in enumerate(steps):
        if step.get("name") == name:
            return i, step
    raise AssertionError(f"no step named {name!r}; have {[s.get('name') for s in steps]}")


def _bot_step() -> dict:
    for step in _workflow("krew.yml")["jobs"]["submit"]["steps"]:
        if "krew-release-bot" in str(step.get("uses", "")):
            return step
    raise AssertionError("krew.yml no longer runs krew-release-bot")


class TestTheReleaseJobAsksForTheKrewRun:
    ASK = "Ask krew.yml to submit this release"

    def test_it_dispatches_after_publishing(self):
        published, _ = _step("release-binaries.yml", "release", "Publish the release")
        asked, step = _step("release-binaries.yml", "release", self.ASK)
        assert published < asked
        assert "gh workflow run krew.yml" in step["run"]
        assert '--ref "${GITHUB_REF_NAME}"' in step["run"]
        assert '-f tag="${GITHUB_REF_NAME}"' in step["run"]

    def test_a_release_made_by_hand_is_not_asked_twice(self):
        # Publishing by hand uses a person's token, which does fire `release: released`.
        _, step = _step("release-binaries.yml", "release", self.ASK)
        assert step["if"] == "steps.create.outputs.created == 'true'"

    def test_the_job_may_dispatch(self):
        perms = _workflow("release-binaries.yml")["jobs"]["release"]["permissions"]
        assert perms.get("actions") == "write"

    def test_krew_accepts_the_dispatch(self):
        inputs = _workflow("krew.yml")[ON]["workflow_dispatch"]["inputs"]
        assert "tag" in inputs


class TestNothingIsSubmittedBeforeTheFirstListing:
    CHECK = "Is the plugin listed in krew-index yet?"

    @pytest.fixture
    def run_listing_check(self, tmp_path):
        """Run the real step script with a `curl` that answers a chosen status."""

        def _run(status: str, curl_exit: int = 0):
            _, step = _step("krew.yml", "submit", self.CHECK)
            curl = tmp_path / "curl"
            curl.write_text(
                f'#!/bin/sh\necho "$@" > "{tmp_path}/args"\n'
                f'printf %s "{status}"\nexit {curl_exit}\n',
                encoding="utf-8",
            )
            curl.chmod(curl.stat().st_mode | stat.S_IXUSR)
            output = tmp_path / "output"
            output.write_text("", encoding="utf-8")
            result = subprocess.run(
                ["bash", "-eo", "pipefail", "-c", step["run"]],
                env={"PATH": f"{tmp_path}:{os.environ['PATH']}", "GITHUB_OUTPUT": str(output)},
                capture_output=True, text=True, encoding="utf-8", cwd=ROOT,
                check=False,
            )
            args = (tmp_path / "args").read_text(encoding="utf-8")
            return result, output.read_text(encoding="utf-8"), args

        return _run

    def test_not_listed_means_nothing_is_submitted_and_the_run_is_green(self, run_listing_check):
        result, output, args = run_listing_check("404")
        assert result.returncode == 0, result.stderr
        assert output.strip() == "listed=false"
        manifest = (ROOT / ".krew.yaml").read_text(encoding="utf-8")
        name = manifest.split("\n  name: ", 1)[1].split("\n", 1)[0].strip()
        assert f"kubernetes-sigs/krew-index/master/plugins/{name}.yaml" in args

    def test_listed_means_submit(self, run_listing_check):
        result, output, _ = run_listing_check("200")
        assert result.returncode == 0, result.stderr
        assert output.strip() == "listed=true"

    @pytest.mark.parametrize("status,curl_exit", [("500", 0), ("429", 0), ("000", 6)])
    def test_no_answer_is_a_failure_not_a_guess(self, run_listing_check, status, curl_exit):
        result, output, _ = run_listing_check(status, curl_exit)
        assert result.returncode != 0
        assert "listed=" not in output
        assert "::error::" in result.stdout

    def test_the_bot_runs_only_when_listed(self):
        assert _bot_step()["if"] == "steps.listed.outputs.listed == 'true'"
        _, step = _step("krew.yml", "submit", self.CHECK)
        assert step["id"] == "listed"


class TestTheBotIsToldWhichRelease:
    def test_the_resolved_tag_reaches_the_bot_and_the_checkout(self):
        # The bot reads this input before GITHUB_REF; the old `tag` input reached only the
        # asset check, so a manual run on `main` could not name the release it meant.
        expected = "${{ steps.release.outputs.tag }}"
        assert _bot_step()["with"]["krew_plugin_release_tag"] == expected
        steps = _workflow("krew.yml")["jobs"]["submit"]["steps"]
        checkout = next(s for s in steps if "actions/checkout" in str(s.get("uses", "")))
        assert checkout["with"]["ref"] == expected
