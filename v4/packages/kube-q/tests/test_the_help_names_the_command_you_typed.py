"""Installed through krew, the client is `kubectl kubeintellect`: help must say so (#319).

There is no `kq` on the PATH of someone who installed the plugin, so every usage line and
hint that names the command has to name the one they typed.
"""
from __future__ import annotations

import re

import pytest

import kube_q.cli.main as cli_main
from kube_q import transport
from kube_q.cli import help_text, renderer, subcommands
from kube_q.core.config import DEFAULT_URL
from kube_q.invocation import command_name

PLUGIN_PATH = "/home/you/.krew/bin/kubectl-kubeintellect"
PLUGIN = "kubectl kubeintellect"
#: `kq` used as a command word. Not `~/.kube-q`, `KUBE_Q_URL` or a name that contains it.
BARE_KQ = re.compile(r"(?<![\w./~-])kq(?![\w-])")
#: `completion` emits scripts that complete the `kq` command itself.
COMMANDS = [name for name in subcommands.names() if name != "completion"]


@pytest.fixture
def as_plugin(monkeypatch):
    monkeypatch.setattr("sys.argv", [PLUGIN_PATH])


def _flat(text: str) -> str:
    return " ".join(text.replace("│", " ").split())


def _run_main(monkeypatch, capsys, argv0: str, *args: str) -> tuple[int, str]:
    monkeypatch.setattr("sys.argv", [argv0, *args])
    with pytest.raises(SystemExit) as exc:
        cli_main.main()
    captured = capsys.readouterr()
    return exc.value.code, captured.out + captured.err


def _assert_names_the_plugin(text: str) -> None:
    assert PLUGIN in _flat(text)
    assert not BARE_KQ.search(text), [line for line in text.splitlines() if BARE_KQ.search(line)]


@pytest.mark.parametrize(
    ("argv0", "expected"),
    [
        (PLUGIN_PATH, PLUGIN),
        ("kubectl-kubeintellect.exe", PLUGIN),
        ("/usr/local/bin/kq", "kq"),
        ("main.py", "kq"),
    ],
)
def test_the_command_name_follows_argv0(argv0, expected, monkeypatch):
    monkeypatch.setattr("sys.argv", [argv0])
    assert command_name() == expected


@pytest.mark.parametrize("args", [("--help",), ("help",), ("no-such-command",)])
def test_top_level_help(args, monkeypatch, capsys):
    _, out = _run_main(monkeypatch, capsys, PLUGIN_PATH, *args)
    _assert_names_the_plugin(out)


def test_plain_kq_help_is_unchanged(monkeypatch, capsys):
    code, out = _run_main(monkeypatch, capsys, "/usr/local/bin/kq", "--help")
    assert code == 0
    assert out.startswith("usage: kq ")
    assert "kubectl kubeintellect" not in out


@pytest.mark.parametrize("name", COMMANDS)
def test_every_subcommand_help(name, monkeypatch, capsys):
    _, out = _run_main(monkeypatch, capsys, PLUGIN_PATH, name, "--help")
    _assert_names_the_plugin(out)


def test_a_config_usage_error(monkeypatch, capsys):
    code, out = _run_main(monkeypatch, capsys, PLUGIN_PATH, "config", "set", "nonsense")
    assert code == 2
    _assert_names_the_plugin(out)


def test_the_in_repl_help_topics(as_plugin, capsys):
    for topic in ["", *help_text._TOPICS]:
        help_text.render_help(topic)
    _assert_names_the_plugin(capsys.readouterr().out)


def test_the_hints_for_a_server_that_does_not_answer(as_plugin, capsys):
    renderer._print_not_connected_panel(DEFAULT_URL, "Connection refused")
    panel = capsys.readouterr().out
    _assert_names_the_plugin(panel)
    _assert_names_the_plugin(transport.unreachable_hint(DEFAULT_URL))
