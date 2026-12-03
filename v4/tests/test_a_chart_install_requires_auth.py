"""A chart install with no API keys must not come up as an open, all-admin API.

With no keys configured the server resolves every caller to `admin`. That is right for
`kubeintellect serve` on your own machine and wrong for a Deployment other pods can reach,
so the chart asks for authentication unless a values file says, in words, that this is a
local cluster. The documented install commands have to keep working under that default.
"""
from __future__ import annotations

import logging
import re
from pathlib import Path

import pytest
import yaml

V4 = Path(__file__).resolve().parents[1]
REPO = V4.parent
CHART = V4 / "deploy" / "helm" / "kubeintellect"
LOCAL_PROFILES = ("values-kind.yaml", "values-local.yaml")
SHARED_PROFILES = sorted(p.name for p in CHART.glob("values*") if p.name not in LOCAL_PROFILES)
KEY_VALUES = ("secrets.adminApiKeys", "secrets.operatorApiKeys", "secrets.readonlyApiKeys")


def _values(name: str) -> dict:
    return yaml.safe_load((CHART / name).read_text(encoding="utf-8")) or {}


def test_the_chart_default_refuses_anonymous_callers():
    assert _values("values.yaml")["config"]["requireAuth"] is True


@pytest.mark.parametrize("name", LOCAL_PROFILES)
def test_a_local_profile_opts_out_in_words(name):
    assert _values(name)["config"]["requireAuth"] is False


@pytest.mark.parametrize("name", SHARED_PROFILES)
def test_no_other_shipped_profile_opts_out(name):
    assert (_values(name).get("config") or {}).get("requireAuth", True) is True


# ── the documented commands ───────────────────────────────────────────────────

DOCS = sorted(
    p
    for p in [REPO / "README.md", V4 / "README.md", CHART / "README.md", *(V4 / "docs").rglob("*.md")]
    if p.is_file()
)


def _chart_commands() -> list[tuple[str, str]]:
    found = []
    for doc in DOCS:
        lines = doc.read_text(encoding="utf-8").splitlines()
        for i, line in enumerate(lines):
            if not re.match(r"\s*helm (install|upgrade --install) kubeintellect\b", line):
                continue
            command = [line.strip()]
            while command[-1].endswith("\\"):
                i += 1
                command.append(lines[i].strip())
            found.append((str(doc.relative_to(REPO)), " ".join(c.rstrip("\\").strip() for c in command)))
    return found


COMMANDS = _chart_commands()


def _set_paths(command: str) -> list[str]:
    # A backslash is only ever matched by `\\\.`, so the two branches cannot overlap and backtrack.
    return re.findall(r"--set(?:-string)?\s+'?((?:\\\.|[^=\s'\\])+)=", command)


def test_the_documented_commands_were_found():
    assert any("docs/index.md" in doc for doc, _ in COMMANDS)
    assert any("kubeintellect/README.md" in doc for doc, _ in COMMANDS)


@pytest.mark.parametrize(("doc", "command"), COMMANDS, ids=[d for d, _ in COMMANDS])
def test_a_documented_command_sets_only_values_the_chart_has(doc, command):
    for path in _set_paths(command):
        node = _values("values.yaml")
        for part in re.split(r"(?<!\\)\.", path):
            if node == {}:  # a free-form map such as serviceAccount.annotations
                break
            assert isinstance(node, dict) and part in node, f"{doc}: --set {path} is not a chart value"
            node = node[part]


@pytest.mark.parametrize(("doc", "command"), COMMANDS, ids=[d for d, _ in COMMANDS])
def test_a_documented_command_without_a_values_file_supplies_auth(doc, command):
    if re.search(r"\s(-f|--values)\s", command) or "--reuse-values" in command:
        return
    paths = _set_paths(command)
    assert any(k in paths for k in KEY_VALUES) or "config.requireAuth=false" in command, (
        f"{doc}: with requireAuth on by default this install never becomes ready"
    )


# ── what the process says ─────────────────────────────────────────────────────

WARNING = "No API keys are configured"


async def _boot(monkeypatch, *, require_auth: bool, auth_enabled: bool) -> list[tuple[int, str]]:
    from app.core.config import settings
    from app.main import lifespan
    from app.utils.logger import logger as app_logger

    monkeypatch.setattr(settings, "REQUIRE_AUTH", require_auth)
    monkeypatch.setattr(type(settings), "auth_enabled", property(lambda self: auth_enabled))
    records: list[tuple[int, str]] = []
    handler = logging.Handler()
    handler.emit = lambda r: records.append((r.levelno, r.getMessage()))  # type: ignore[method-assign]
    app_logger.addHandler(handler)

    class Stop(Exception):
        pass

    async def stop_here() -> None:
        raise Stop  # everything under test happens before the graph is built

    monkeypatch.setattr("app.agent.workflow.init_graph", stop_here)
    try:
        async with lifespan(None):
            pass
    except (Stop, SystemExit):
        pass
    finally:
        app_logger.removeHandler(handler)
    return records


async def test_a_keyless_server_says_that_everyone_is_admin(monkeypatch):
    records = await _boot(monkeypatch, require_auth=False, auth_enabled=False)
    said = [(level, text) for level, text in records if WARNING in text]
    assert said and said[0][0] >= logging.WARNING
    assert "`admin`" in said[0][1]


async def test_a_server_with_keys_does_not_say_it(monkeypatch):
    records = await _boot(monkeypatch, require_auth=False, auth_enabled=True)
    assert not [text for _, text in records if WARNING in text]


async def test_the_refusal_tells_a_helm_user_what_to_set(monkeypatch):
    records = await _boot(monkeypatch, require_auth=True, auth_enabled=False)
    refusal = " ".join(text for level, text in records if level >= logging.ERROR)
    assert "REQUIRE_AUTH=true but no API keys are configured" in refusal
    assert "secrets.adminApiKeys" in refusal and "config.requireAuth=false" in refusal
