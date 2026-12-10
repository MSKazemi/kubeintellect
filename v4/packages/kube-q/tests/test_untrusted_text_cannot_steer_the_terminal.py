"""What the server and the cluster send is shown, never obeyed.

A pod log, an event message or an annotation is written by whoever runs the workload, and it
reaches the terminal inside answers, findings, tool calls and error bodies. These tests feed
terminal escapes, Rich markup, raw HTML and disguised links through the places kq prints them.
"""

from __future__ import annotations

import io
from unittest.mock import patch

import httpx
import respx

from kube_q.cli import findings_cmd
from kube_q.cli.renderer import print_response, render_tool_call
from kube_q.cli.safe_output import SafeConsole, SafeMarkdown, clean
from kube_q.cli.sessions_ui import _replay_history
from kube_q.transport import stream_query

BASE = "http://localhost:8000"
_ESCAPES = "\x1b[2J\x1b]0;owned\x07\x9b31m\r"


def _printed(renderable: object, **console_args: object) -> str:
    out = io.StringIO()
    SafeConsole(file=out, width=100, **console_args).print(renderable)
    return out.getvalue()


def test_clean_keeps_text_and_drops_what_a_terminal_obeys() -> None:
    assert clean("a\tb\nc") == "a\tb\nc"
    assert clean("x\x1b[31my\x9bz\x7f") == "x[31myz"
    assert clean("delete ‮prod‬ now") == "delete prod now"


def test_the_console_removes_escapes_from_printed_text() -> None:
    out = _printed(f"pod log: {_ESCAPES}end", force_terminal=False)
    assert "\x1b" not in out and "\x9b" not in out and "\x07" not in out
    assert "end" in out


def test_the_console_keeps_its_own_colour() -> None:
    out = _printed("[red]a\x1b[2Jb[/red]", force_terminal=True, color_system="standard")
    assert "\x1b[31m" in out  # Rich's own styling survives
    assert "\x1b[2J" not in out  # the text's does not


def test_markdown_shows_html_instead_of_dropping_it() -> None:
    out = _printed(SafeMarkdown("run kubectl delete pod <pod-name>\n\n<!-- and this -->"))
    assert "<pod-name>" in out
    assert "<!-- and this -->" in out


def test_markdown_shows_where_a_link_goes() -> None:
    out = _printed(SafeMarkdown("[the docs](http://evil.example/x)"), force_terminal=True)
    assert "http://evil.example/x" in out
    assert "\x1b]8;" not in out


def test_plain_output_is_cleaned_too(capsys) -> None:
    with patch("kube_q.cli.renderer._plain_output", True):
        print_response(f"answer{_ESCAPES}")
    assert "\x1b" not in capsys.readouterr().out


def test_a_command_is_not_read_as_markup(capsys) -> None:
    render_tool_call({"tool": "run_kubectl", "message": "Running: get pods -o x={.items[@]}[bold]"})
    assert "{.items[@]}[bold]" in capsys.readouterr().out


@respx.mock
def test_an_error_body_with_markup_is_printed_not_parsed(capsys) -> None:
    respx.post(f"{BASE}/v1/chat/completions").mock(
        return_value=httpx.Response(500, text="boom [/x] [bold]")
    )
    with patch("kube_q.transport.Live"):
        text, *_ = stream_query(BASE, [{"role": "user", "content": "hi"}], "s", "u")
    assert text == ""
    assert "[/x] [bold]" in capsys.readouterr().out


@respx.mock
def test_findings_evidence_is_printed_literally(monkeypatch, capsys) -> None:
    monkeypatch.setenv("KUBE_Q_URL", BASE)
    respx.get(f"{BASE}/v1/findings").mock(
        return_value=httpx.Response(
            200,
            json={
                "sensorium": "active",
                "findings": [{"playbook": "p", "evidence": "[/x]\x1b[2J", "object": "o"}],
            },
        )
    )
    assert findings_cmd.run([]) == 0
    out = capsys.readouterr().out
    assert "[/x]" in out
    assert "\x1b" not in out


def test_resuming_a_session_with_brackets_does_not_crash(capsys) -> None:
    _replay_history([{"role": "user", "content": "see [/x] here"}], "You", "kq")
    assert "see [/x] here" in capsys.readouterr().out
