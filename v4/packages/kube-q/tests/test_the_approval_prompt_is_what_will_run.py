"""An approval is read from the screen and answered with one word. Both must be exact.

* The request is shown character for character, not through Markdown.
* The answer reaches the server as the bare word, also when a kube context is set.
* An answer that may already have been delivered is not sent a second time.
"""

from __future__ import annotations

import io
import json
from pathlib import Path
from unittest.mock import patch

import httpx
import pytest
import respx

import kube_q.cli.repl as repl_mod
import kube_q.cli.store as store_mod
from kube_q.cli.repl import ReplConfig, run_repl
from kube_q.cli.safe_output import SafeConsole
from kube_q.core.client import KubeQClient
from kube_q.core.transport import is_gate_reply
from kube_q.transport import non_stream_query, stream_query

BASE = "http://localhost:8000"
URL = f"{BASE}/v1/chat/completions"


def _sse(*events: dict) -> bytes:
    return "".join(f"data: {json.dumps(e)}\n\n" for e in events).encode() + b"data: [DONE]\n\n"


def _answer(text: str) -> httpx.Response:
    return httpx.Response(
        200, content=_sse({"choices": [{"delta": {"content": text}, "finish_reason": "stop"}]})
    )


def _ask(content: str, query=stream_query) -> tuple:
    return query(BASE, [{"role": "user", "content": content}], "s", "u")


@pytest.fixture(autouse=True)
def _no_waiting(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("time.sleep", lambda _s: None)


@respx.mock
def test_the_request_is_not_rendered_as_markdown() -> None:
    # A ``` line inside the YAML closes the code block, and Markdown then drops the comment.
    gate = (
        "**Command:**\n```\nkubectl apply -f -\n```\n\n"
        "```yaml\nnote: |\n  ```\n<!-- privileged: true -->\n```\n"
    )
    respx.post(URL).mock(
        return_value=httpx.Response(
            200,
            content=_sse(
                {"choices": [{"delta": {"content": gate}, "hitl_required": True,
                              "action_id": "a1"}]},
                {"choices": [{"delta": {}, "finish_reason": "stop"}]},
            ),
        )
    )
    with patch("kube_q.transport.Live") as live:
        _text, pending, *_ = _ask("apply it")
    shown = live.return_value.__enter__.return_value.update.call_args_list[-1].args[0]
    out = io.StringIO()
    SafeConsole(file=out, width=100).print(shown)

    assert pending is True
    for line in gate.splitlines():
        assert line in out.getvalue()


@pytest.mark.parametrize("word", ["approve", "yes", "Yes.", '"ok"', "approve all", "deny"])
def test_the_servers_reply_words_are_recognised(word: str) -> None:
    assert is_gate_reply(word)


def test_an_ordinary_question_is_not_a_reply() -> None:
    assert not is_gate_reply("why is the pod crashing?")


@respx.mock
@pytest.mark.parametrize("query", [stream_query, non_stream_query])
def test_a_reply_that_may_have_arrived_is_not_resent(query, capsys) -> None:
    route = respx.post(URL).mock(side_effect=httpx.ReadError("dropped"))
    with patch("kube_q.transport.Live"):
        text, *_ = _ask("approve", query)
    assert route.call_count == 1
    assert text == ""
    assert "not sent again" in capsys.readouterr().out


@respx.mock
def test_a_reply_that_never_left_is_retried() -> None:
    route = respx.post(URL).mock(side_effect=[httpx.ConnectError("refused"), _answer("done")])
    with patch("kube_q.transport.Live"):
        text, *_ = _ask("approve")
    assert route.call_count == 2
    assert text == "done"


@respx.mock
def test_a_question_is_still_retried_after_a_drop() -> None:
    route = respx.post(URL).mock(side_effect=[httpx.ReadError("dropped"), _answer("fine")])
    with patch("kube_q.transport.Live"):
        text, *_ = _ask("list pods")
    assert route.call_count == 2
    assert text == "fine"


@respx.mock
def test_the_sdk_does_not_resend_a_reply_either() -> None:
    route = respx.post(URL).mock(side_effect=httpx.ReadError("dropped"))
    with pytest.raises(httpx.ReadError):
        list(KubeQClient(url=BASE).stream("approve"))
    assert route.call_count == 1


@respx.mock
def test_the_sdk_sends_a_reply_without_the_namespace_prefix() -> None:
    route = respx.post(URL).mock(return_value=_answer("done"))
    list(KubeQClient(url=BASE).stream("approve", namespace="prod"))
    assert json.loads(route.calls[0].request.content)["messages"][0]["content"] == "approve"


class _Prompts:
    def __init__(self, *lines: str) -> None:
        self._lines = list(lines)

    def prompt(self, *_a: object, **_k: object) -> str:
        if not self._lines:
            raise EOFError
        return self._lines.pop(0)


@respx.mock
@pytest.mark.parametrize("reply", ["/approve", "yes"])
def test_a_reply_is_sent_bare_when_a_context_is_set(
    reply: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(store_mod, "DB_PATH", tmp_path / "history.db")
    gate = httpx.Response(
        200,
        content=_sse({"choices": [{"delta": {"content": "scale?"}, "hitl_required": True,
                                   "action_id": "a1"}]}),
    )
    route = respx.post(URL).mock(side_effect=[gate, _answer("scaled")])
    cfg = ReplConfig(
        url=BASE, user_id="u", kube_context="prod", skip_health_check=True,
        show_header=False, quiet=True,
    )
    with (
        patch.object(repl_mod, "_make_prompt_session",
                     return_value=_Prompts("scale it", reply)),
        patch("kube_q.transport.Live"),
    ):
        run_repl(cfg)

    sent = [json.loads(c.request.content)["messages"][0]["content"] for c in route.calls]
    assert sent[0] == "[context: kube_context=prod] scale it"
    assert sent[1] == ("approve" if reply == "/approve" else "yes")
