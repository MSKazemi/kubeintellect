"""The coordinator is told about `query_tempo` exactly when it has it.

The tool is registered only where TEMPO_URL is set, but the system prompt kept saying "four tools" and listing four,
so an install with Tempo gave the model a tool its instructions denied. The tool list is built when the modules are
imported, so each case imports them in a fresh interpreter.
"""
from __future__ import annotations

import os
import subprocess
import sys

import pytest

_PROGRAM = (
    "from app.agent.nodes.coordinator import _COORDINATOR_SYSTEM as p\n"
    "import sys; sys.stdout.write(p)"
)


def _prompt(tempo_url: str) -> str:
    env = {**os.environ, "TEMPO_URL": tempo_url}
    done = subprocess.run([sys.executable, "-c", _PROGRAM], env=env, capture_output=True, text=True,
                          encoding="utf-8", check=True, timeout=120)
    return done.stdout[done.stdout.index("You are KubeIntellect"):]


@pytest.fixture(scope="module")
def without() -> str:
    return _prompt("")


def test_without_tempo_the_trace_tool_is_not_mentioned(without):
    assert "You have access to four tools:" in without
    assert "query_tempo" not in without and "Tempo" not in without


def test_with_tempo_it_is_listed_and_nothing_else_changes(without):
    with_tempo = _prompt("http://tempo.invalid:3200")
    assert "You have access to five tools:" in with_tempo
    added = [line for line in with_tempo.splitlines() if line not in without.splitlines()]
    assert len(added) == 2 and added[1].startswith("- query_tempo:"), added
    assert with_tempo.replace(added[1] + "\n", "").replace("five tools", "four tools") == without
