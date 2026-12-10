"""
cli_transport.py — HTTP communication: SSE streaming, non-streaming query, health check.

Rendering-free primitives live in kube_q.core.transport.
This module adds the Rich Live rendering layer on top.
"""

import json
import logging
import time
import uuid
from collections.abc import Callable

import httpx
from rich.console import Group, RenderableType
from rich.live import Live
from rich.markup import escape
from rich.panel import Panel
from rich.spinner import Spinner
from rich.text import Text

from kube_q.cli.renderer import (
    NEW_SERVER_HINT,
    console,
    error_timestamp,
    is_output_plain,
    plan_panel,
    print_response,
    render_error_event,
    render_plan,
    render_status,
    render_tool_call,
)
from kube_q.cli.safe_output import SafeMarkdown
from kube_q.core.config import DEFAULT_URL
from kube_q.core.transport import (
    QUERY_RETRY_DELAYS,
    SseStats,
    build_headers,
    build_payload,
    check_health,  # noqa: F401 (re-export for callers)
    describe_error,
    iter_sse,
    make_client,
    safe_to_resend,
)
from kube_q.invocation import command_name

# ── Module logger ──────────────────────────────────────────────────────────────
_logger = logging.getLogger(__name__)

# ── Legacy aliases kept for callers that import from kube_q.transport ─────────
_QUERY_RETRY_DELAYS = QUERY_RETRY_DELAYS
_make_client = make_client
_build_payload = build_payload
_request_headers = build_headers
_describe_error = describe_error
_iter_sse = iter_sse


def unreachable_hint(url: str) -> str:
    """What to try after every retry failed.

    On the default URL nobody has configured a server yet, so say how to get one. The
    openai and azure backends come through here too, with their own endpoint.
    """
    if url.rstrip("/") != DEFAULT_URL:
        return "Check your connection and API URL, then try again."
    return (
        f"{DEFAULT_URL} is the default. "
        f"Point {command_name()} at your server with --url or KUBE_Q_URL. "
        f"{NEW_SERVER_HINT}"
    )


def _answer_body(answer: str, gate: str) -> RenderableType:
    """The streamed answer, with any approval request kept out of the Markdown renderer.

    ``gate`` is the server's approval message — the command, the cluster and the YAML. Markdown
    can hide or restyle parts of it (a ``` line inside the YAML closes the code block early), so
    it is shown character for character.
    """
    if is_output_plain():
        return Text(answer + gate)
    if not gate:
        return SafeMarkdown(answer)
    return Group(SafeMarkdown(answer), Text(gate))


def _print_unsent_reply_warning() -> None:
    console.print(
        "[yellow]The connection dropped after your approval reply was sent, so it was "
        "not sent again.[/yellow]\n"
        "[dim]The change may or may not have run. Check the cluster before you answer "
        "another approval request.[/dim]"
    )


def _stream_once(
    url: str,
    payload: dict,
    headers: dict,
    client: httpx.Client,
    on_status: Callable[[dict, Live, bool], None] = render_status,
    on_tool_call: Callable[[dict], None] = render_tool_call,
    on_error: Callable[[dict], None] = render_error_event,
    on_plan: Callable[[dict], None] = render_plan,
    chat_path: str = "/v1/chat/completions",
    agent_name: str = "kube-q",
) -> tuple[str, bool, str | None, dict | None]:
    """One streaming attempt. Raises httpx.TransportError on connection failure.

    Returns (full_text, hitl_pending, action_id, usage_dict).
    Rendering callbacks are injected so core transport logic has no Rich deps.
    """
    full_text = ""
    answer_text = ""
    gate_text = ""
    hitl_pending = False
    action_id: str | None = None
    last_usage: dict | None = None
    pending_plan: dict | None = None  # persisted (re-printed) after Live exits
    t0 = time.monotonic()

    # The live region is a group of [plan panel (optional), body]. The body is a
    # spinner until the first token, then the streaming markdown. Keeping the plan
    # in the group lets its step icons update in real time as the server emits
    # successive plan events; we collapse it out of the final frame so it isn't
    # duplicated by the persistent re-print below.
    plan_renderable: Panel | None = None
    body: RenderableType = Spinner(
        "dots", text=Text(f" {agent_name} is thinking…", style="cyan")
    )

    def _compose() -> RenderableType:
        return Group(plan_renderable, body) if plan_renderable is not None else body

    with Live(
        _compose(),
        console=console,
        refresh_per_second=12,
        transient=True,
    ) as live:
        with client.stream("POST", f"{url}{chat_path}",
                           json=payload, headers=headers) as resp:
            if resp.status_code == 401:
                live.stop()
                console.print(
                    "[red]Authentication required.[/red] "
                    "Set [bold]KUBE_Q_API_KEY[/bold] or pass "
                    "[bold]--api-key[/bold] with a valid key.\n"
                    "[dim]Ask your system administrator for an API key.[/dim]"
                )
                return "", False, None, None
            if resp.status_code != 200:
                body = resp.read().decode(errors="replace")
                live.stop()
                console.print(f"[red][HTTP {resp.status_code}] {escape(body)}[/red]")
                return "", False, None, None

            first_token = True
            # Only a *fatal* error invalidates the turn. Error events are also emitted when a
            # single tool fails and the agent recovers and answers anyway — those stay answers
            # (see test_stream_query_ki_error_events_do_not_add_to_text). The fatal one ends the
            # stream, and its reason arrives as `content`, so it would otherwise read as a
            # perfectly good answer.
            saw_fatal_error = False
            # A frame the parser cannot decode used to vanish. The stream still ends, the
            # answer still prints, and nothing anywhere says a piece of it is missing — so a
            # truncated answer is indistinguishable from a complete one. Count instead of
            # raising: a partial answer is worth more here than an aborted turn.
            sse_stats = SseStats()
            for event in iter_sse(resp, sse_stats):
                _logger.debug("sse event: %s", event)

                # ── Side-channel ki_event ────────────────────────────────────
                ki = event.get("ki_event")
                if ki:
                    kind = ki.get("type")
                    if kind == "status":
                        msg = ki.get("message") or ki.get("phase") or ""
                        if msg and not first_token:
                            # Spinner is gone — drop a dim breadcrumb above the area.
                            console.print(f"[muted]⚙ {escape(str(msg))}[/muted]")
                        elif msg:
                            body = Spinner(
                                "dots",
                                text=Text.assemble((" ", ""), (msg, "dim cyan")),
                            )
                            live.update(_compose())
                    elif kind == "tool_call":
                        on_tool_call(ki)
                    elif kind == "plan":
                        # Render live (group updates in place) AND remember it so
                        # the final state is re-printed persistently after Live.
                        pending_plan = ki
                        panel = plan_panel(ki)
                        if panel is not None:
                            plan_renderable = panel
                            live.update(_compose())
                    elif kind == "error":
                        on_error(ki)
                        saw_fatal_error = saw_fatal_error or bool(ki.get("fatal"))
                    elif kind == "usage":
                        last_usage = ki
                        _logger.debug("usage captured from ki_event: %s", ki)
                    if "usage" in ki:
                        last_usage = ki["usage"]
                        _logger.debug("usage captured from ki_event.usage: %s", last_usage)
                    continue

                # ── Standard OpenAI streaming format ──────────────────────────
                if "usage" in event:
                    last_usage = event["usage"]
                    _logger.debug("usage captured from standard event: %s", last_usage)
                choices = event.get("choices", [])
                if not choices:
                    continue
                choice = choices[0]
                content = choice.get("delta", {}).get("content", "")
                finish = choice.get("finish_reason")
                if content and not saw_fatal_error:
                    if first_token:
                        live.transient = False
                        first_token = False
                    full_text += content
                    if choice.get("hitl_required"):
                        gate_text += content
                    else:
                        answer_text += content
                    body = _answer_body(answer_text, gate_text)
                    live.update(_compose())
                # Trust the side channel wherever it appears, exactly as non_stream_query
                # does. This used to be nested under `finish == "stop"`, and the two are never
                # true on the same frame: the server puts `hitl_required` on the gate chunk,
                # whose finish_reason is null, and sends `finish_reason: "stop"` on a separate
                # terminal chunk carrying no gate fields. So the gate was never seen on the
                # streaming path -- the default one -- and `action_id` was always lost with it.
                if choice.get("hitl_required"):
                    hitl_pending = True
                    action_id = choice.get("action_id")
                elif finish == "stop" and not hitl_pending and "🛑" in full_text:
                    # Kept only for a server old enough to signal the gate in prose. Nothing in
                    # this repo emits that character, so for a current server this is unreachable
                    # and the upgrade advice it prints would be false.
                    hitl_pending = True
                    console.print(
                        "[dim]Warning: HITL triggered via emoji fallback "
                        "— server should be upgraded to send hitl_required.[/dim]"
                    )

        # Collapse the plan out of the final live frame so it isn't shown twice
        # — it is re-printed persistently below the answer via on_plan().
        if plan_renderable is not None:
            live.update(body)

    elapsed = time.monotonic() - t0
    if not sse_stats.lossless:
        _logger.warning(
            "sse stream was lossy: dropped=%d truncated_tail=%s first=%r",
            sse_stats.dropped_frames, sse_stats.truncated_tail, sse_stats.first_error,
        )
        detail = []
        if sse_stats.dropped_frames:
            n = sse_stats.dropped_frames
            detail.append(f"{n} unreadable frame{'s' if n != 1 else ''}")
        if sse_stats.truncated_tail:
            detail.append("the stream ended mid-frame")
        console.print(
            f"[yellow]⚠ This answer may be incomplete[/yellow] — "
            f"{' and '.join(detail)}. [dim]Run with -v for the raw payload.[/dim]"
        )
    if last_usage is None:
        _logger.debug(
            "stream completed without usage data — "
            "server may not support stream_options.include_usage"
        )
    if pending_plan is not None:
        on_plan(pending_plan)
    if full_text:
        total_tokens = last_usage.get("total_tokens") if last_usage else None
        token_str = f" · {total_tokens:,} tokens" if total_tokens else ""
        console.print(
            f"[bold cyan]{agent_name}[/bold cyan]  [dim]({elapsed:.1f}s{token_str})[/dim]"
        )
        console.print()
    # Empty text is this transport's uniform "this did not work" signal — the caller turns
    # it into a non-zero exit. An errored stream has to join that convention, or a crash
    # mid-answer exits 0 and a script cannot tell it from a real answer.
    return ("" if saw_fatal_error else full_text), hitl_pending, action_id, last_usage


# ── Public query functions ─────────────────────────────────────────────────────

def stream_query(
    url: str,
    messages: list[dict],
    session_id: str,
    user: str,
    *,
    api_key: str | None = None,
    ca_cert: str | None = None,
    timeout: float = 120.0,
    request_id: str | None = None,
    model: str = "kubeintellect-v2",
    chat_path: str = "/v1/chat/completions",
    auth_scheme: str = "bearer",
    auto_approve: bool = False,
    agent_name: str = "kube-q",
) -> tuple[str, bool, str | None, dict | None]:
    """Send a streaming chat request. Returns (full_text, hitl_pending, action_id, usage)."""
    if request_id is None:
        request_id = f"req-{uuid.uuid4()}"
    _logger.info(
        "stream_query session=%s user=%s request=%s url=%s",
        session_id, user, request_id, url,
    )
    payload = build_payload(messages, user, True, model, auto_approve=auto_approve)
    headers = build_headers(
        api_key, session_id, request_id,
        accept="text/event-stream", auth_scheme=auth_scheme,
    )

    with make_client(ca_cert, timeout=timeout) as client:
        for attempt in range(len(QUERY_RETRY_DELAYS) + 1):
            if attempt > 0:
                delay = QUERY_RETRY_DELAYS[attempt - 1]
                console.print(
                    f"[dim]  Retrying in {delay}s… "
                    f"(attempt {attempt}/{len(QUERY_RETRY_DELAYS)})[/dim]"
                )
                time.sleep(delay)
            try:
                return _stream_once(url, payload, headers, client, chat_path=chat_path,
                                    agent_name=agent_name)
            except httpx.TransportError as exc:
                reason = escape(describe_error(url, exc))
                if attempt == 0:
                    console.print(
                        f"\n{error_timestamp()}[red]Disconnected:[/red] {reason}"
                    )
                else:
                    console.print(f"{error_timestamp()}[dim]    → {reason}[/dim]")
                if not safe_to_resend(messages[-1]["content"], exc):
                    _print_unsent_reply_warning()
                    return "", False, None, None

    console.print(
        f"{error_timestamp()}[red]  All retries failed.[/red] "
        f"[dim]{unreachable_hint(url)}[/dim]"
    )
    return "", False, None, None


def non_stream_query(
    url: str,
    messages: list[dict],
    session_id: str,
    user: str,
    *,
    api_key: str | None = None,
    ca_cert: str | None = None,
    timeout: float = 120.0,
    request_id: str | None = None,
    model: str = "kubeintellect-v2",
    chat_path: str = "/v1/chat/completions",
    auth_scheme: str = "bearer",
    agent_name: str = "kube-q",
) -> tuple[str, bool, str | None, dict | None]:
    """Send a non-streaming chat request.

    Returns (response_text, hitl_pending, action_id, usage).
    """
    if request_id is None:
        request_id = f"req-{uuid.uuid4()}"
    _logger.info(
        "non_stream_query session=%s user=%s request=%s url=%s",
        session_id, user, request_id, url,
    )
    payload = build_payload(messages, user, False, model)
    headers = build_headers(api_key, session_id, request_id, auth_scheme=auth_scheme)

    with make_client(ca_cert, timeout=timeout) as client:
        for attempt in range(len(QUERY_RETRY_DELAYS) + 1):
            if attempt > 0:
                delay = QUERY_RETRY_DELAYS[attempt - 1]
                console.print(
                    f"[dim]  Retrying in {delay}s… "
                    f"(attempt {attempt}/{len(QUERY_RETRY_DELAYS)})[/dim]"
                )
                time.sleep(delay)
            try:
                t0 = time.monotonic()
                resp = client.post(
                    f"{url}{chat_path}", json=payload, headers=headers
                )
                elapsed = time.monotonic() - t0

                if resp.status_code == 401:
                    console.print(
                        "[red]Authentication required.[/red] "
                        "Set [bold]KUBE_Q_API_KEY[/bold] or pass "
                        "[bold]--api-key[/bold] with a valid key.\n"
                        "[dim]Ask your system administrator for an API key.[/dim]"
                    )
                    return "", False, None, None
                if resp.status_code != 200:
                    console.print(f"[red][HTTP {resp.status_code}] {escape(resp.text)}[/red]")
                    return "", False, None, None

                try:
                    data = resp.json()
                    _logger.debug("non_stream response body=%s", resp.text[:4000])
                except json.JSONDecodeError as e:
                    console.print(f"[red]Invalid JSON from server: {escape(str(e))}[/red]")
                    _logger.error("non_stream invalid JSON: %s — body=%s", e, resp.text[:500])
                    return "", False, None, None

                try:
                    choice_data = data["choices"][0]
                    text = choice_data["message"]["content"]
                except (KeyError, IndexError) as e:
                    console.print(
                        f"[red]Unexpected response structure (missing {escape(str(e))}): "
                        f"{escape(str(data))}[/red]"
                    )
                    return "", False, None, None

                hitl_pending = choice_data.get("hitl_required", False)
                action_id = choice_data.get("action_id") if hitl_pending else None
                usage: dict | None = data.get("usage")

                if not hitl_pending and "🛑" in text:
                    hitl_pending = True
                    console.print(
                        "[dim]Warning: HITL triggered via emoji fallback "
                        "— server should be upgraded to send hitl_required.[/dim]"
                    )

                total_tokens = usage.get("total_tokens") if usage else None
                token_str = f" · {total_tokens:,} tokens" if total_tokens else ""
                console.print(
                    f"[bold cyan]{agent_name}:[/bold cyan]  [dim]({elapsed:.1f}s{token_str})[/dim]"
                )
                print_response(text, verbatim=bool(hitl_pending))
                return text, hitl_pending, action_id, usage

            except httpx.TransportError as exc:
                reason = escape(describe_error(url, exc))
                if attempt == 0:
                    console.print(
                        f"\n{error_timestamp()}[red]Disconnected:[/red] {reason}"
                    )
                else:
                    console.print(f"{error_timestamp()}[dim]    → {reason}[/dim]")
                if not safe_to_resend(messages[-1]["content"], exc):
                    _print_unsent_reply_warning()
                    return "", False, None, None

    console.print(
        f"{error_timestamp()}[red]  All retries failed.[/red] "
        f"[dim]{unreachable_hint(url)}[/dim]"
    )
    return "", False, None, None
