"""Running `kubeintellect init` again must not undo the user's configuration.

The wizard rebuilt `~/.kubeintellect/.env` from a template that knew a fixed list of settings.
A second run therefore dropped every other line, kept the keys of one role only, and wrote
example text such as `postgresql://user:pass@...` as a live value.
"""
from __future__ import annotations

import argparse
import builtins
import contextlib
import io
import re
from pathlib import Path

import pytest

from app import cli

_CLEARED = (
    "LLM_PROVIDER", "OPENAI_API_KEY", "OPENAI_COORDINATOR_MODEL", "OPENAI_SUBAGENT_MODEL",
    "AZURE_OPENAI_API_KEY", "AZURE_OPENAI_ENDPOINT",
    "AZURE_COORDINATOR_DEPLOYMENT", "AZURE_SUBAGENT_DEPLOYMENT",
    "DATABASE_URL", "POSTGRES_HOST", "POSTGRES_PASSWORD", "KUBECONFIG_PATH",
    "KUBEINTELLECT_ADMIN_KEYS", "KUBEINTELLECT_OPERATOR_KEYS", "KUBEINTELLECT_READONLY_KEYS",
    "PROMETHEUS_URL", "LOKI_URL", "LANGFUSE_HOST", "LANGFUSE_ENABLED",
)

_ADMIN = "ki-admin-0123456789abcdef0123"
_ADMIN_2 = "ki-admin-aaaabbbbccccddddeeee"
_READONLY = "ki-ro-0123456789abcdef0123"

# What a file looks like after the user has worked on it.
_HAND_EDITED = f"""\
# my own note
LLM_PROVIDER=openai
OPENAI_API_KEY="sk-proj-not-a-real-key"
export OPENAI_COORDINATOR_MODEL=my-model
OPENAI_SUBAGENT_MODEL=my-small-model

KUBEINTELLECT_SUPERADMIN_KEYS=ki-su-0123456789abcdef0123
KUBEINTELLECT_ADMIN_KEYS={_ADMIN},{_ADMIN_2}
KUBEINTELLECT_OPERATOR_KEYS=ki-op-0123456789abcdef0123
KUBEINTELLECT_READONLY_KEYS={_READONLY}
KUBEINTELLECT_DASHBOARD_KEYS=ki-dash-0123456789abcdef0123
KUBECONFIG_PATH=~/.kube/config
DATABASE_URL=postgresql://ki:s3cret@db.internal:5432/ki
CORTEX_V4_ENABLED=true
SOME_LATER_SETTING='a value # with a hash'
"""

# provider (keep) · LLM key (keep) · do not start the server
_KEEP = ["", "", "n"]


class _Result:
    def __init__(self, env: str, kube_q: str, out: str, database_resolved: bool):
        self.env = env
        self.kube_q = kube_q
        self.out = out
        self.database_resolved = database_resolved

    def active(self) -> dict[str, str]:
        return dict(re.findall(r"^([A-Z][A-Z0-9_]*)=(.*)$", self.env, re.MULTILINE))


@pytest.fixture
def run_init(tmp_path, monkeypatch):
    """Run `cmd_init` with a temporary HOME and cwd, answering a scripted list."""
    def run(answers: list[str], preexisting: str | None = None, *,
            kubeconfig: bool = True, kube_q: str | None = None) -> _Result:
        home = tmp_path / "home"
        cwd = tmp_path / "cwd"
        home.mkdir()
        cwd.mkdir()
        if kubeconfig:
            (home / ".kube").mkdir()
            (home / ".kube" / "config").write_text("", encoding="utf-8")
        config_dir = home / ".kubeintellect"
        config_file = config_dir / ".env"
        monkeypatch.chdir(cwd)
        monkeypatch.setenv("HOME", str(home))
        for key in _CLEARED:
            monkeypatch.delenv(key, raising=False)
        monkeypatch.setattr(cli, "_CONFIG_DIR", config_dir)
        monkeypatch.setattr(cli, "_CONFIG_FILE", config_file)
        monkeypatch.setattr(cli, "_ensure_tool", lambda *a, **k: None)
        monkeypatch.setattr(cli, "_systemd_available", lambda: False)
        resolved: list[bool] = []
        monkeypatch.setattr(cli, "_ensure_database", lambda: resolved.append(True))

        if preexisting is not None:
            config_dir.mkdir()
            config_file.write_text(preexisting, encoding="utf-8")
        if kube_q is not None:
            (home / ".kube-q").mkdir()
            (home / ".kube-q" / ".env").write_text(kube_q, encoding="utf-8")

        pending = iter(answers)
        monkeypatch.setattr(builtins, "input", lambda prompt="": next(pending))
        out = io.StringIO()
        with contextlib.suppress(SystemExit), contextlib.redirect_stdout(out):
            cli.cmd_init(argparse.Namespace())
        return _Result(
            config_file.read_text(encoding="utf-8"),
            (home / ".kube-q" / ".env").read_text(encoding="utf-8"),
            out.getvalue(),
            bool(resolved),
        )

    return run


class TestARerunKeepsWhatTheUserSet:
    def test_pressing_enter_leaves_a_hand_edited_file_byte_for_byte(self, run_init):
        result = run_init(_KEEP, preexisting=_HAND_EDITED)

        assert result.env == _HAND_EDITED

    def test_kq_gets_one_key_from_a_list(self, run_init):
        result = run_init(_KEEP, preexisting=_HAND_EDITED)

        assert f"KUBE_Q_API_KEY={_ADMIN}\n" in result.kube_q

    def test_a_new_llm_key_changes_only_that_line(self, run_init):
        result = run_init(["", "sk-proj-another-fake", "n"], preexisting=_HAND_EDITED)

        assert result.env == _HAND_EDITED.replace(
            'OPENAI_API_KEY="sk-proj-not-a-real-key"', "OPENAI_API_KEY=sk-proj-another-fake"
        )

    def test_switching_provider_keeps_the_other_providers_key(self, run_init):
        result = run_init(
            ["2", "fake-azure-key", "https://mine.openai.azure.com/", "n"],
            preexisting=_HAND_EDITED,
        )

        assert result.active()["LLM_PROVIDER"] == "azure"
        assert result.active()["OPENAI_API_KEY"] == '"sk-proj-not-a-real-key"'

    def test_a_local_provider_stays_local(self, run_init):
        old = f"LLM_PROVIDER=local\nLOCAL_ANYTHING=x\nKUBEINTELLECT_READONLY_KEYS={_READONLY}\n"

        result = run_init(["", "n"], preexisting=old)

        assert result.env.startswith(old)
        assert "OPENAI_API_KEY" not in result.active()

    def test_a_readonly_key_is_not_promoted_when_there_is_no_kubeconfig(self, run_init):
        old = (
            "LLM_PROVIDER=openai\nOPENAI_API_KEY=sk-proj-not-a-real-key\n"
            f"KUBEINTELLECT_READONLY_KEYS={_READONLY}\n"
        )

        # provider · key · no Kind cluster · no server
        result = run_init(["", "", "n", "n"], preexisting=old, kubeconfig=False)

        assert "KUBEINTELLECT_ADMIN_KEYS" not in result.active()
        assert result.active()["KUBEINTELLECT_READONLY_KEYS"] == _READONLY

    def test_published_keys_still_go_and_real_ones_stay(self, run_init):
        old = (
            "LLM_PROVIDER=openai\nOPENAI_API_KEY=sk-proj-not-a-real-key\n"
            "KUBEINTELLECT_SUPERADMIN_KEYS=ki-su-rootkey\n"
            f"KUBEINTELLECT_ADMIN_KEYS=ki-admin-abc123,{_ADMIN}\n"
            "KUBEINTELLECT_DASHBOARD_KEYS=ki-dash-...\n"
        )

        active = run_init(_KEEP, preexisting=old).active()

        assert active["KUBEINTELLECT_ADMIN_KEYS"] == _ADMIN
        assert "KUBEINTELLECT_SUPERADMIN_KEYS" not in active
        assert "KUBEINTELLECT_DASHBOARD_KEYS" not in active

    def test_added_settings_do_not_join_an_unterminated_last_line(self, run_init):
        old = (
            f"KUBEINTELLECT_ADMIN_KEYS={_ADMIN}\n"
            "OPENAI_API_KEY=sk-proj-not-a-real-key\nMY_SETTING=1"
        )

        result = run_init(_KEEP, preexisting=old)

        assert "MY_SETTING=1\n" in result.env
        assert result.active()["LLM_PROVIDER"] == "openai"

    def test_the_kq_file_keeps_an_unterminated_last_line(self, run_init):
        result = run_init(_KEEP, preexisting=_HAND_EDITED, kube_q="KUBE_Q_OTHER=1")

        assert "KUBE_Q_OTHER=1\n" in result.kube_q


class TestExampleTextIsNeverALiveValue:
    def test_a_fresh_openai_install(self, run_init):
        # provider · key · readonly · no server
        active = run_init(["1", "sk-proj-not-a-real-key", "3", "n"]).active()

        for key in ("DATABASE_URL", "LANGFUSE_HOST", "LANGFUSE_PUBLIC_KEY",
                    "LANGFUSE_SECRET_KEY", "AZURE_OPENAI_API_KEY", "AZURE_OPENAI_ENDPOINT"):
            assert key not in active

    def test_a_fresh_azure_install_with_nothing_entered_stays_incomplete(self, run_init):
        result = run_init(["2", "", "", "3"])

        for key in ("AZURE_OPENAI_API_KEY", "AZURE_OPENAI_ENDPOINT", "OPENAI_API_KEY"):
            assert key not in result.active()
        assert "Setup INCOMPLETE" in result.out

    def test_a_rerun_comments_out_what_an_earlier_init_wrote(self, run_init):
        examples = (
            "AZURE_OPENAI_API_KEY=your-key\n"
            "AZURE_OPENAI_ENDPOINT=https://your-resource.openai.azure.com/\n"
            "DATABASE_URL=postgresql://user:pass@localhost:5432/kubeintellect\n"
            "LANGFUSE_PUBLIC_KEY=pk-lf-...\n"
            "LANGFUSE_SECRET_KEY=sk-lf-...\n"
        )
        old = (
            "LLM_PROVIDER=openai\nOPENAI_API_KEY=sk-proj-not-a-real-key\n"
            f"KUBEINTELLECT_ADMIN_KEYS={_ADMIN}\n" + examples
        )

        result = run_init(_KEEP, preexisting=old)

        for line in examples.splitlines():
            key = line.partition("=")[0]
            assert key not in result.active()
            assert f"# {key}=\n" in result.env


class TestARerunDoesNotChangeTheDatabase:
    def test_a_postgres_config_is_not_switched_to_sqlite(self, run_init):
        result = run_init(_KEEP, preexisting=_HAND_EDITED)

        assert not result.database_resolved

    def test_a_file_with_no_database_choice_is_still_resolved(self, run_init):
        old = (
            "OPENAI_API_KEY=sk-proj-not-a-real-key\nLLM_PROVIDER=openai\n"
            f"KUBEINTELLECT_ADMIN_KEYS={_ADMIN}\n"
        )

        assert run_init(_KEEP, preexisting=old).database_resolved

    def test_the_sqlite_line_is_not_glued_to_the_last_line(self, tmp_path: Path, monkeypatch):
        config_file = tmp_path / ".env"
        config_file.write_text("MY_SETTING=1", encoding="utf-8")
        monkeypatch.setattr(cli, "_CONFIG_DIR", tmp_path)
        monkeypatch.setattr(cli, "_CONFIG_FILE", config_file)
        # setenv, not delenv: the function sets USE_SQLITE and monkeypatch must undo it.
        monkeypatch.setenv("USE_SQLITE", "")
        monkeypatch.setenv("DATABASE_URL", "")
        monkeypatch.setattr(cli, "_postgres_reachable", lambda: False)
        monkeypatch.setattr(cli, "_docker_available", lambda: False)

        cli._ensure_database()

        assert config_file.read_text(encoding="utf-8") == "MY_SETTING=1\nUSE_SQLITE=true\n"
