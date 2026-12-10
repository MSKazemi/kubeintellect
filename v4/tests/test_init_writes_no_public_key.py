"""`kubeintellect init` must not write a key that anyone can read.

The template passed `ki-admin-...`, `ki-op-...`, `ki-ro-...` and `ki-dash-...` to `_line` as
default values, so every role the user had not chosen got that text as a working key. A second
run then picked the admin placeholder up as the user's own key.
"""
from __future__ import annotations

import argparse
import builtins
import contextlib
import io
import re

import pytest

from app import cli

_CLEARED = (
    "LLM_PROVIDER", "OPENAI_API_KEY", "AZURE_OPENAI_API_KEY", "AZURE_OPENAI_ENDPOINT",
    "DATABASE_URL", "POSTGRES_HOST", "POSTGRES_PASSWORD", "KUBECONFIG_PATH",
    "KUBEINTELLECT_SUPERADMIN_KEYS", "KUBEINTELLECT_ADMIN_KEYS",
    "KUBEINTELLECT_OPERATOR_KEYS", "KUBEINTELLECT_READONLY_KEYS",
    "KUBEINTELLECT_DASHBOARD_KEYS",
    "PROMETHEUS_URL", "LOKI_URL", "GRAFANA_URL", "LANGFUSE_HOST", "LANGFUSE_ENABLED",
)


@pytest.fixture
def run_init(tmp_path, monkeypatch):
    """Run `cmd_init` on a machine with a kubeconfig; hand back both files it writes."""
    def run(answers: list[str], preexisting: str | None = None) -> tuple[str, str]:
        home = tmp_path / "home"
        cwd = tmp_path / "cwd"
        (home / ".kube").mkdir(parents=True)
        (home / ".kube" / "config").write_text("", encoding="utf-8")
        cwd.mkdir()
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
        monkeypatch.setattr(cli, "_ensure_database", lambda: None)

        if preexisting is not None:
            config_dir.mkdir()
            config_file.write_text(preexisting, encoding="utf-8")

        pending = iter(answers)
        monkeypatch.setattr(builtins, "input", lambda prompt="": next(pending))

        with contextlib.suppress(SystemExit), contextlib.redirect_stdout(io.StringIO()):
            cli.cmd_init(argparse.Namespace())
        return (
            config_file.read_text(encoding="utf-8"),
            (home / ".kube-q" / ".env").read_text(encoding="utf-8"),
        )

    return run


def _active_keys(env: str) -> dict[str, str]:
    return dict(re.findall(r"^(KUBEINTELLECT_[A-Z]+_KEYS)=(.*)$", env, re.MULTILINE))


def test_a_fresh_install_sets_only_the_chosen_role(run_init):
    # provider, API key, access level, do not start the server
    env, _ = run_init(["1", "sk-proj-not-a-real-key", "3", "n"])

    active = _active_keys(env)
    assert list(active) == ["KUBEINTELLECT_READONLY_KEYS"]
    assert re.fullmatch(r"ki-ro-[0-9a-f]{20}", active["KUBEINTELLECT_READONLY_KEYS"])


def test_a_rerun_drops_the_placeholders_and_keeps_the_real_key(run_init):
    real = "ki-ro-0123456789abcdef0123"
    old = (
        "KUBEINTELLECT_ADMIN_KEYS=ki-admin-...\n"
        "KUBEINTELLECT_OPERATOR_KEYS=ki-op-...\n"
        f"KUBEINTELLECT_READONLY_KEYS={real}\n"
        "KUBEINTELLECT_DASHBOARD_KEYS=ki-dash-...\n"
    )

    # The level follows the real key, so it is not asked.
    env, kube_q = run_init(["1", "sk-proj-not-a-real-key", "n"], preexisting=old)

    assert _active_keys(env) == {"KUBEINTELLECT_READONLY_KEYS": real}
    assert f"KUBE_Q_API_KEY={real}\n" in kube_q
