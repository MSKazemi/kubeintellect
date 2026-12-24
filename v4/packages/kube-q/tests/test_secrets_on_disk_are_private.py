"""kq writes API keys and cluster transcripts to disk. Other accounts must not read them."""

from __future__ import annotations

import logging
import os
import stat
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest

import kube_q.cli.config_cmd as config_cmd
import kube_q.cli.store as store_mod
import kube_q.core.config as config_mod
from kube_q.cli.prompt import _PrivateHistory
from kube_q.cli.repl import _save_conversation
from kube_q.core.transport import _hook_request

pytestmark = pytest.mark.skipif(os.name != "posix", reason="POSIX file modes")


@pytest.fixture(autouse=True)
def _permissive_umask() -> Iterator[None]:
    old = os.umask(0o022)
    yield
    os.umask(old)


def _mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


def test_the_config_directory_is_closed_even_if_it_already_existed(tmp_path, monkeypatch) -> None:
    home = tmp_path / ".kube-q"
    home.mkdir(mode=0o755)
    monkeypatch.setattr(config_mod, "CONFIG_DIR", home)
    config_mod.ensure_private_dir()
    assert _mode(home) == 0o700


def test_an_env_file_is_written_owner_only(tmp_path) -> None:
    env = tmp_path / ".env"
    env.write_text("old\n", encoding="utf-8")
    env.chmod(0o644)
    config_cmd._set_key(env, "KUBE_Q_API_KEY", "secret")
    assert _mode(env) == 0o600
    assert env.read_text(encoding="utf-8") == "old\nKUBE_Q_API_KEY=secret\n"


def test_the_history_database_is_owner_only(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(store_mod, "DB_PATH", tmp_path / "history.db")
    store_mod.get_db().close()
    assert _mode(tmp_path / "history.db") == 0o600


def test_the_prompt_history_keeps_no_api_key(tmp_path) -> None:
    path = tmp_path / "history"
    history = _PrivateHistory(str(path))
    history.append_string("/config set api_key=sk-live-123")
    history.append_string("/config set KUBE_Q_OPENAI_API_KEY=sk-live-456")
    history.append_string("list pods")
    written = path.read_text(encoding="utf-8")
    assert "sk-live" not in written
    assert "list pods" in written
    assert _mode(path) == 0o600


def test_a_new_saved_conversation_is_owner_only(tmp_path) -> None:
    path = tmp_path / "talk.md"
    _save_conversation([{"role": "user", "content": "hi"}], str(path))
    assert _mode(path) == 0o600


def test_profile_show_masks_the_key(tmp_path, monkeypatch, capsys) -> None:
    monkeypatch.setattr(config_cmd, "PROFILES_DIR", tmp_path)
    (tmp_path / "prod.env").write_text(
        "KUBE_Q_API_KEY=sk-live-abcdef9999\nKUBE_Q_TAGLINE=[bold]\n", encoding="utf-8"
    )
    assert config_cmd.cmd_profile_show("prod") == 0
    out = capsys.readouterr().out
    assert "sk-live" not in out
    assert "***9999" in out
    assert "[bold]" in out


def test_debug_logging_drops_the_azure_key_header(caplog) -> None:
    request = httpx.Request("POST", "http://x/y", headers={"api-key": "az-secret"})
    with caplog.at_level(logging.DEBUG, logger="kube_q.core.transport"):
        _hook_request(request)
    assert "http://x/y" in caplog.text
    assert "az-secret" not in caplog.text
