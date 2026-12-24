"""`--backend openai` names its own model, so kq has to say when that model is going away."""

from __future__ import annotations

import pytest

import kube_q.cli.main as cli_main
import kube_q.core.config as config_mod
import kube_q.core.session as session_mod
from kube_q.core.retiring_models import retirement_warning

OPENAI = "https://api.openai.com"


def test_the_former_default_model_is_announced() -> None:
    warning = retirement_warning("gpt-4o-mini", OPENAI)
    assert warning is not None
    assert "2027-01-14" in warning
    assert "gpt-6-luna" in warning


def test_a_fine_tune_retires_with_its_base() -> None:
    assert "2027-01-14" in (retirement_warning("ft:gpt-4o-mini-2024-07-18:a::b", OPENAI) or "")


@pytest.mark.parametrize(
    ("model", "endpoint"),
    [
        ("gpt-6-luna", OPENAI),
        ("gpt-4o-mini-2099-01-01", OPENAI),
        ("gpt-4o-mini", "http://localhost:11434"),
        ("gpt-4o-mini", "https://api.openai.com.example.net"),
    ],
)
def test_nothing_is_said_otherwise(model: str, endpoint: str) -> None:
    assert retirement_warning(model, endpoint) is None


@pytest.mark.parametrize("backend", ["openai", "kube-q"])
def test_kq_warns_on_stderr_only_for_the_openai_backend(
    backend: str, tmp_path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(config_mod, "CONFIG_DIR", tmp_path)
    monkeypatch.setattr(session_mod, "_USER_ID_FILE", str(tmp_path / "user-id"))
    monkeypatch.setenv("KUBE_Q_BACKEND", backend)
    monkeypatch.setenv("KUBE_Q_OPENAI_API_KEY", "test-key")
    monkeypatch.setenv("KUBE_Q_OPENAI_MODEL", "gpt-4o-mini")
    monkeypatch.setattr(cli_main, "stream_query", lambda *a, **k: ("ok", False, None, None))
    monkeypatch.setattr("sys.argv", ["kq", "-q", "hi"])

    cli_main.main()

    captured = capsys.readouterr()
    assert ("2027-01-14" in captured.err) is (backend == "openai")
    assert "2027-01-14" not in captured.out
