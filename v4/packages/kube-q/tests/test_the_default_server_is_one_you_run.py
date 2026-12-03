"""With no configuration, `kq` targets a server you run, and says how to get one (#320).

`https://api.kubeintellect.com` used to be the default. That hosted server is retired, so
every fresh install failed with a DNS error. KubeIntellect is self-hosted: the default is
the address `kubeintellect serve` listens on.
"""
from __future__ import annotations

from pathlib import Path

import httpx
import pytest

import kube_q.cli.main as cli_main
from kube_q import transport
from kube_q.cli import renderer
from kube_q.cli.repl import ReplConfig
from kube_q.core.client import AsyncKubeQClient, KubeQClient
from kube_q.core.config import Config

LOCAL = "http://localhost:8000"
RETIRED = "api.kubeintellect.com"
_SOURCE = Path(cli_main.__file__).resolve().parents[1]


@pytest.mark.parametrize("make", [Config, ReplConfig, KubeQClient, AsyncKubeQClient])
def test_every_entry_point_defaults_to_a_local_server(make):
    assert make().url == LOCAL


def test_no_source_file_names_the_retired_server():
    files = list(_SOURCE.rglob("*.py"))
    assert len(files) > 20, "the scan found too few files to mean anything"
    offenders = [
        str(p.relative_to(_SOURCE)) for p in files if RETIRED in p.read_text(encoding="utf-8")
    ]
    assert not offenders


def test_help_states_the_default_the_code_uses(monkeypatch, capsys):
    monkeypatch.setattr("sys.argv", ["kq", "--help"])
    with pytest.raises(SystemExit) as exc:
        cli_main.main()
    assert exc.value.code == 0
    text = " ".join(capsys.readouterr().out.split())
    assert f"default: {LOCAL}" in text


def _says_how_to_get_a_server(text: str) -> None:
    flat = " ".join(text.replace("│", " ").split())
    assert "KUBE_Q_URL" in flat
    assert "kubeintellect init" in flat


def test_the_not_connected_panel_says_how_to_get_a_server(capsys):
    renderer._print_not_connected_panel(LOCAL, "Connection refused")
    _says_how_to_get_a_server(capsys.readouterr().out)


@pytest.mark.parametrize("query", [transport.stream_query, transport.non_stream_query])
def test_a_one_shot_that_cannot_connect_says_how_to_get_a_server(query, monkeypatch, capsys):
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("Connection refused", request=request)

    monkeypatch.setattr(transport, "QUERY_RETRY_DELAYS", ())
    monkeypatch.setattr(
        transport, "make_client",
        lambda *a, **k: httpx.Client(transport=httpx.MockTransport(refuse)),
    )
    text, *_ = query(LOCAL, [{"role": "user", "content": "hello"}], session_id="s", user="u")
    assert text == ""
    _says_how_to_get_a_server(capsys.readouterr().out)


def test_a_configured_endpoint_is_not_told_to_start_a_server():
    """The openai and azure backends share these transports."""
    assert "kubeintellect init" not in transport.unreachable_hint("https://api.openai.com")
