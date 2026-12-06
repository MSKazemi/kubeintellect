"""The Hugging Face Space replays synthetic incidents and connects to nothing.

Its chat tab called the project's hosted server with a shared key. That server is retired
(#320), so the page that most people meet first showed "Demo cluster unreachable". The Space
now serves only the bundled incidents. Two things must stay true: it cannot reach a server or
carry a key, and nothing it shows may pass for a real cluster or a model answer.
"""
from __future__ import annotations

import ast
import importlib.util
import json
import re
import sys
from pathlib import Path
from types import ModuleType
from unittest.mock import MagicMock

import pytest
import yaml

_SPACE = Path(__file__).resolve().parents[2] / "deploy" / "huggingface-space"
_NETWORK = {"httpx", "requests", "urllib", "http", "socket", "aiohttp", "openai"}
_READ_ONLY_VERBS = {"get", "describe", "logs", "top", "events"}


def _load(name: str) -> ModuleType:
    """Import a Space file with Gradio stubbed: the Space is not a workspace member."""
    saved = {key: sys.modules.get(key) for key in ("gradio", "playground")}
    sys.modules["gradio"] = MagicMock()
    sys.path.insert(0, str(_SPACE))
    try:
        spec = importlib.util.spec_from_file_location(f"ki_space_{name}", _SPACE / f"{name}.py")
        assert spec and spec.loader
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module
    finally:
        sys.path.remove(str(_SPACE))
        for key, value in saved.items():
            if value is None:
                sys.modules.pop(key, None)
            else:
                sys.modules[key] = value


@pytest.fixture(scope="module")
def playground() -> ModuleType:
    return _load("playground")


@pytest.fixture(scope="module")
def rows(playground) -> list[dict]:
    return playground.load_incidents()


def _card() -> tuple[dict, str]:
    text = (_SPACE / "README.md").read_text(encoding="utf-8")
    _, front, body = text.split("---\n", 2)
    return yaml.safe_load(front), body


class TestTheSpaceCanReachNothing:
    @pytest.mark.parametrize("name", ["app.py", "playground.py", "README.md", "requirements.txt"])
    def test_no_retired_server_and_no_shared_key(self, name):
        text = (_SPACE / name).read_text(encoding="utf-8")
        assert "api.kubeintellect.com" not in text
        assert "ki-ro-dev" not in text
        assert "KI_API_KEY" not in text

    @pytest.mark.parametrize("name", ["app", "playground"])
    def test_no_network_client_is_imported(self, name):
        tree = ast.parse((_SPACE / f"{name}.py").read_text(encoding="utf-8"))
        imported = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported |= {alias.name.split(".")[0] for alias in node.names}
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module.split(".")[0])
        assert imported, "found no imports at all; this test stopped reading the file"
        assert not imported & _NETWORK

    def test_the_app_starts_with_the_replay_ready(self, rows):
        app = _load("app")
        assert "SYNTHETIC REPLAY" in app.replay_view(rows[0]["id"])


class TestAReplayCannotPassForTheRealThing:
    def test_every_replay_says_what_it_is_and_that_nothing_ran(self, playground, rows):
        for row in rows:
            out = playground.render_replay(row)
            assert out.startswith("> **SYNTHETIC REPLAY**")
            assert "Not executed" in out
            assert playground._plain(row["root_cause"]) in out

    def test_dns_and_rbac_replays_have_evidence_and_readonly_verification(self, playground, rows):
        for fault in ("dns_policy_mismatch", "rbac_denied"):
            row = next(row for row in rows if row["fault_class"] == fault)
            assert row["initial_state"] and row["provenance"] and len(row["evidence"]) >= 3
            out = playground.render_replay(row)
            assert "### Initial state" in out
            assert "Proposed verification (read-only; not executed)" in out
            assert row["verification"]["query"] in out
            assert "**Provenance:**" in out
            words = row["verification"]["query"].split()
            assert words[:2] == ["kubectl", "get"] or words[:3] == ["kubectl", "auth", "can-i"]
        rbac = next(row for row in rows if row["fault_class"] == "rbac_denied")
        assert "--role=inventory-reader" in rbac["proposed_fix"]["command"]
        assert "clusterrolebinding" not in rbac["proposed_fix"]["command"]

    def test_untrusted_incident_text_cannot_escape_the_replay(self, playground, rows):
        row = dict(rows[0], question="[click](javascript:alert(1)) <script>alert(1)</script>")
        row["root_cause"] = "Example\n# Fake diagnosis"
        row["evidence"] = [{"tool": "kubectl", "query": "kubectl get pods",
                            "output": "log\n```\n# Fake diagnosis"}]
        out = playground.render_replay(row)
        assert "[click](javascript:" not in out
        assert "<script>" not in out
        assert "&lt;script&gt;" in out
        assert "Example \\# Fake diagnosis" in out
        assert playground._plain("it's safe") == "it's safe"
        assert "````text\nlog\n```\n# Fake diagnosis\n````" in out

    def test_every_record_is_synthetic_and_its_fix_waits_for_approval(self, rows):
        for row in rows:
            assert row["synthetic"] is True, row["id"]
            assert row["proposed_fix"]["requires_approval"] is True, row["id"]

    def test_the_evidence_only_reads(self, rows):
        commands = [
            ev["query"].split()
            for row in rows
            for ev in row["evidence"]
            if ev["tool"] == "kubectl"
        ]
        assert commands
        for words in commands:
            if words[1] == "rollout":
                assert words[2] in {"status", "history"}, words
            else:
                assert words[1] in _READ_ONLY_VERBS, words

    def test_two_incidents_never_share_a_picker_label(self, playground, rows):
        # The dataset repeats a workload within a fault class; the picker listed both alike.
        labels = [label for label, _ in playground.choices(rows)]
        assert len(set(labels)) == len(labels)

    def test_an_unknown_incident_is_refused_not_invented(self, playground):
        with pytest.raises(KeyError):
            playground.replay("ki-syn-does-not-exist")

    def test_a_missing_or_empty_dataset_fails_loudly(self, playground, tmp_path):
        with pytest.raises(FileNotFoundError):
            playground.load_incidents(tmp_path / "nope.jsonl")
        empty = tmp_path / "empty.jsonl"
        empty.write_text("", encoding="utf-8")
        with pytest.raises(ValueError):
            playground.load_incidents(empty)


class TestTheCardMatchesTheFiles:
    def test_the_sdk_version_is_the_pinned_one(self):
        card, _ = _card()
        pinned = re.search(r"^gradio==(\S+)$", (_SPACE / "requirements.txt").read_text(
            encoding="utf-8"), re.M)
        assert pinned and card["sdk_version"] == pinned.group(1)

    def test_the_short_description_fits_the_hub_limit(self):
        card, _ = _card()
        assert len(card["short_description"]) <= 60

    def test_the_card_counts_the_incidents_it_ships(self, rows):
        _, body = _card()
        assert f"{len(rows)} synthetic incidents" in body
        lines = (_SPACE / "incidents.jsonl").read_text(encoding="utf-8").splitlines()
        assert len([json.loads(line) for line in lines if line.strip()]) == len(rows)
