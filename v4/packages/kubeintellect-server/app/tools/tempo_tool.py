"""
query_tempo — read-only trace evidence from Grafana Tempo.

Two reads, both GET, against the Tempo HTTP API (https://grafana.com/docs/tempo/latest/api_docs/):

  - search by TraceQL:  /api/search?q=&start=&end=&limit=
  - one trace by id:    /api/v2/traces/<traceid>

Registered only when TEMPO_URL is set (see `app.tools.registry`).

**An absence is only ever reported when Tempo reported it.** Unconfigured, unreachable, a
non-200 status and a 200 that is not a Tempo answer are all errors, never "no traces".

Output is capped at about 6 000 chars to stay within LLM context budgets.
"""
from __future__ import annotations

import base64
import binascii
import datetime
import re
import time
from urllib.parse import urlsplit, urlunsplit

import httpx
from langchain_core.tools import tool

from app.core.config import settings
from app.tools.namespace_guard import (
    all_withheld_message,
    blocked_namespace_in_query,
    protected_message,
    withheld_note,
)
from app.tools.output_policy import mark_unavailable, truncation_marker
from app.utils.logger import get_logger
from app.utils.redact import redact_identifier

logger = get_logger(__name__)

_OUTPUT_CAP = 6_000
_VALUE_CAP = 300
_LIMIT_CAP = 50
_SPAN_CAP = 60
_ATTR_CAP = 12

_NAMESPACE_KEYS = ("k8s.namespace.name", "namespace")
_POD_KEY = "k8s.pod.name"
# Names that say *where* a span ran. They are printed as they are: a pod or service name is
# long and hyphenated enough for the long-token redaction to destroy it.
_IDENTITY_KEYS = frozenset({
    "service.name", "k8s.namespace.name", "namespace", _POD_KEY,
    "k8s.deployment.name", "k8s.node.name",
})
# Fields added to every search, so each returned span says which namespace it belongs to. Both
# spellings in `_NAMESPACE_KEYS` are asked for: the withholding check can only see what Tempo returns.
_SELECT = "select(resource.k8s.namespace.name, resource.namespace, resource.service.name, name, status)"

_TRACE_ID_RE = re.compile(r"[0-9a-fA-F]{1,32}")
_SINCE_RE = re.compile(r"(\d+)([smhd])")
_QUERY_HINT_RE = re.compile(r"\bwith\s*\([^()]*\)\s*$")

# ── Redaction ─────────────────────────────────────────────────────────────────
_SECRET_KEY_RE = re.compile(
    r"(?i)password|passwd|pwd|secret|token(?!s)|api[_\-]?key|authorization|cookie|credential"
    r"|signature"
)
# Span values are as long as the application made them, so every repeat is bounded: an
# unbounded one makes these patterns quadratic in the length of an unbroken run.
_USERINFO_RE = re.compile(r"(\b[a-z][a-z0-9+.\-]{0,32}://)[^/\s@'\"]+@", re.IGNORECASE)
# `access_token=x`, `X-Api-Key: x`, `PASSWORD 'x'`, `{"password": "x"}` — wherever they sit.
_ASSIGNMENT_RE = re.compile(
    r"(?i)([\w\-]{0,64}(?:password|passwd|pwd|secret|token|api[_\-]?key|authorization|cookie"
    r"|credential|signature)[\w\-]{0,128})(?:\\?[\"']?\s*[=:]\s*|\s+(?=['\"]))"
    r"(\"[^\"]*\"|'[^']*'|(?:bearer|basic)\s+\S+|[^\s&;,]+)"
)
_AUTH_SCHEME_RE = re.compile(r"(?i)\b(bearer|basic)\s+[A-Za-z0-9._~+/\-=]{6,}")


def _clean(text: object) -> str:
    """One line of free text from a span, with credentials removed and its length bounded."""
    value = " ".join(str(text).split())
    if "-----BEGIN" in value:
        return "<redacted-pem-block>"
    value = _USERINFO_RE.sub(r"\1<redacted>@", value)
    value = _ASSIGNMENT_RE.sub(r"\1=<redacted>", value)
    value = _AUTH_SCHEME_RE.sub(r"\1 <redacted>", value)
    value = redact_identifier(value)
    if len(value) > _VALUE_CAP:
        value = f"{value[:_VALUE_CAP]} {truncation_marker(len(value) - _VALUE_CAP)}"
    return value


def _attribute(key: str, value: object) -> str:
    if key in _IDENTITY_KEYS:
        return f"{key}={' '.join(str(value).split())[:_VALUE_CAP]}"
    if _SECRET_KEY_RE.search(key):
        return f"{_clean(key)}=<redacted>"
    return f"{_clean(key)}={_clean(value)}"


def _attribute_list(attrs: dict) -> str:
    shown = [_attribute(k, v) for k, v in list(attrs.items())[:_ATTR_CAP]]
    if len(attrs) > _ATTR_CAP:
        shown.append(truncation_marker(len(attrs) - _ATTR_CAP, "attributes"))
    return ", ".join(shown)


# ── The tool ──────────────────────────────────────────────────────────────────

@tool
def query_tempo(traceql: str = "", trace_id: str = "", since: str = "1h", limit: int = 20) -> str:
    """Read distributed traces from Grafana Tempo (read-only).

    Use this for request-level evidence: which service in a call chain is slow or failing, and
    the error or exception recorded on the span. NOT for logs (query_loki), metrics
    (query_prometheus) or resource state (run_kubectl).

    Search first, then fetch one trace by its id.

    Args:
        traceql: A TraceQL search query. Empty means all traces. Examples:
            { resource.service.name = "checkout" && status = error }
            { resource.k8s.namespace.name = "production" && duration > 2s }
            { span.http.response.status_code >= 500 }
        trace_id: A hex trace id. Fetches that one trace with all its spans.
            Give either traceql or trace_id, not both.
        since: How far back a search looks, e.g. "15m", "1h", "24h". Default "1h".
        limit: Maximum number of traces a search returns (default 20, max 50).

    Returns:
        Matching traces or the spans of one trace, capped at about 6 000 characters.
        Traces are usually sampled, so a request missing here may still have happened.
    """
    if not settings.TEMPO_URL.strip():
        return mark_unavailable(
            "Tempo is not configured, so no traces were searched. "
            "Set TEMPO_URL in ~/.kubeintellect/.env and restart.",
            "Tempo is not configured.",
        )

    trace_id = trace_id.strip()
    traceql = traceql.strip()
    if trace_id:
        if traceql:
            return "Tempo error: give either traceql or trace_id, not both. Nothing was queried."
        if not _TRACE_ID_RE.fullmatch(trace_id):
            return (
                "Tempo error: trace_id must be 1 to 32 hexadecimal characters. "
                "Nothing was queried."
            )
        return _get_trace(trace_id)
    return _search(traceql or "{}", since.strip().lower(), max(1, min(limit, _LIMIT_CAP)))


# ── Transport ─────────────────────────────────────────────────────────────────

def _base_url() -> str:
    url = settings.TEMPO_URL.strip()
    if not url.startswith(("http://", "https://")):
        url = f"http://{url}"
    return url.rstrip("/")


def _without_credentials(url: str) -> str:
    parts = urlsplit(url)
    return urlunsplit(parts._replace(netloc=parts.netloc.rpartition("@")[2]))


def _request(path: str, params: dict | None = None) -> tuple[dict | None, str]:
    """(JSON object, "") on a 200 that parsed, otherwise (None, the error to return)."""
    base_url = _base_url()
    try:
        with httpx.Client(timeout=15.0) as client:
            resp = client.get(f"{base_url}{path}", params=params)
        if resp.status_code != 200:
            error = f"Tempo error: HTTP {resp.status_code}: {_clean(resp.text)}"
            if resp.status_code in (401, 403):
                return None, mark_unavailable(error, "Tempo refused the request.")
            return None, error
        data = resp.json()
    except httpx.ConnectError:
        return None, mark_unavailable(
            f"Tempo error: Cannot reach Tempo at {_without_credentials(base_url)}. "
            "No traces were searched.",
            "Tempo cannot be reached.",
        )
    except httpx.TimeoutException:
        return None, "Tempo error: the query timed out (15s). There is no result to read."
    except ValueError:
        return None, "Tempo error: HTTP 200 but the body is not JSON. Check TEMPO_URL."
    except Exception as exc:
        return None, f"Tempo error: {_clean(exc)}"
    if not isinstance(data, dict):
        return None, _unreadable()
    return data, ""


def _unreadable() -> str:
    return (
        "Tempo error: HTTP 200 but the body is not a Tempo response. Check TEMPO_URL. "
        "This says nothing about whether traces exist."
    )


# ── Reading OTLP JSON ─────────────────────────────────────────────────────────

def _value(any_value: dict) -> object:
    for key in ("stringValue", "intValue", "doubleValue", "boolValue"):
        if key in any_value:
            return any_value[key]
    if "arrayValue" in any_value:
        return [_value(v) for v in any_value["arrayValue"].get("values", [])]
    if "kvlistValue" in any_value:
        return _attributes(any_value["kvlistValue"].get("values", []))
    return ""


def _attributes(pairs: list[dict]) -> dict[str, object]:
    return {str(p.get("key", "")): _value(p.get("value", {})) for p in pairs}


def _blocked(*attribute_sets: dict) -> bool:
    blocked = settings.kubectl_blocked_namespaces
    return any(
        str(attrs.get(key, "")).lower() in blocked
        for attrs in attribute_sets
        for key in _NAMESPACE_KEYS
    )


def _hex_id(raw: str) -> str:
    """Span ids arrive base64-encoded in OTLP JSON; search results already carry hex."""
    if not raw or re.fullmatch(r"[0-9a-f]{16}", raw):
        return raw
    try:
        return base64.b64decode(raw, validate=True).hex()
    except (binascii.Error, ValueError):
        return _clean(raw)


def _utc(unix_nano: int) -> str:
    moment = datetime.datetime.fromtimestamp(unix_nano / 1e9, tz=datetime.UTC)
    return moment.strftime("%Y-%m-%d %H:%M:%S UTC")


def _bounded(lines: list[str], notes: list[str]) -> str:
    """Cap the body, then add the notes about it, which must survive the cap."""
    body = "\n".join(lines)
    if len(body) > _OUTPUT_CAP:
        body = (
            f"{body[:_OUTPUT_CAP]}\n"
            f"{truncation_marker(len(body) - _OUTPUT_CAP, hint='narrow the query')}"
        )
    return "\n".join([body, *notes])


# ── Search ────────────────────────────────────────────────────────────────────

def _search(traceql: str, since: str, limit: int) -> str:
    match = _SINCE_RE.fullmatch(since)
    seconds = int(match[1]) * {"s": 1, "m": 60, "h": 3600, "d": 86400}[match[2]] if match else 0
    if seconds <= 0:
        return 'Tempo error: since must look like "15m", "1h" or "2d". Nothing was queried.'

    # `k8s.namespace.name` is the OpenTelemetry spelling of the label the guard knows.
    blocked_ns = blocked_namespace_in_query(
        re.sub(r'"?k8s\.namespace\.name"?', "namespace", traceql)
    )
    if blocked_ns:
        logger.warning(f"query_tempo: refused — query selects blocked namespace {blocked_ns!r}")
        return protected_message(blocked_ns)

    hint = _QUERY_HINT_RE.search(traceql)
    head = traceql[: hint.start()].rstrip() if hint else traceql
    sent = f"{head} | {_SELECT}" + (f" {hint[0].strip()}" if hint else "")

    end = int(time.time())
    logger.debug(f"query_tempo: search since={since} limit={limit}")
    data, error = _request(
        "/api/search", {"q": sent, "limit": limit, "start": end - seconds, "end": end}
    )
    if data is None:
        return error
    # Tempo omits an empty `traces` array but always reports `metrics`.
    if "traces" not in data and "metrics" not in data:
        return _unreadable()
    try:
        return _render_search(_clean(traceql), since, limit, data.get("traces") or [])
    except (AttributeError, KeyError, TypeError, ValueError):
        return _unreadable()


def _render_search(query: str, since: str, limit: int, traces: list[dict]) -> str:
    notes = []
    if len(traces) >= limit:
        notes.append(
            f"[truncated] the result limit of {limit} traces was reached; more may match. "
            "Narrow the query."
        )
    if not traces:
        return (
            f"No traces matched {query} in the last {since}. Tempo answered; traces are "
            "usually sampled and expire, so this does not show the requests did not happen."
        )

    lines: list[str] = []
    shown = dropped = 0
    incomplete = bool(notes)
    for trace in traces:
        span_sets = trace.get("spanSets") or [trace.get("spanSet") or {}]
        spans = [(s, _attributes(s.get("attributes", [])))
                 for span_set in span_sets for s in span_set.get("spans", [])]
        # Tempo returns only a few spans of each set; `matched` is how many there were.
        unseen = sum(
            max(0, int(span_set.get("matched", 0)) - len(span_set.get("spans", [])))
            for span_set in span_sets
        )
        incomplete = incomplete or unseen > 0
        allowed = [(s, a) for s, a in spans if not _blocked(a)]
        dropped += len(spans) - len(allowed)
        if spans and not allowed:
            continue
        shown += 1
        # The trace's root service and root name are deliberately not printed: Tempo does not
        # say which namespace the root span ran in, so they cannot be checked.
        lines.append(
            f"\ntrace {_hex_trace_id(trace['traceID'])}  "
            f"start {_utc(int(trace.get('startTimeUnixNano', 0)))}  "
            f"duration {int(trace.get('durationMs', 0))} ms"
        )
        for span, attrs in allowed:
            name = span.get("name") or attrs.get("name", "")
            extra = _attribute_list({
                k: v for k, v in attrs.items()
                if k not in ("service.name", "k8s.namespace.name", "name")
            })
            lines.append(
                f"  span {_hex_id(span.get('spanID', ''))}  "
                f"{int(span.get('durationNanos', 0)) / 1e6:.1f} ms  "
                f"{_attribute('service.name', attrs.get('service.name', 'unknown'))}  "
                f"{_attribute('k8s.namespace.name', attrs.get('k8s.namespace.name', 'unknown'))}  "
                f"name={_clean(name)}" + (f"  {extra}" if extra else "")
            )
        if unseen:
            hint = f"fetch trace {_hex_trace_id(trace['traceID'])} for all of them"
            lines.append("  " + truncation_marker(unseen, "matched spans", hint))

    if not shown:
        # "Nothing else matched" would be a guess when not every match was seen.
        if incomplete:
            return "\n".join([withheld_note(dropped, "span").strip(), *notes])
        return all_withheld_message(dropped)
    if dropped:
        notes.append(withheld_note(dropped, "span").strip())
    header = [f"TraceQL: {query}  (last {since})", f"Traces: {shown}"]
    return _bounded(header + lines, notes)


def _hex_trace_id(raw: str) -> str:
    return raw if _TRACE_ID_RE.fullmatch(raw) else _clean(raw)


# ── One trace ─────────────────────────────────────────────────────────────────

def _get_trace(trace_id: str) -> str:
    logger.debug(f"query_tempo: trace {trace_id}")
    data, error = _request(f"/api/v2/traces/{trace_id}")
    if data is None:
        if "HTTP 404" in error:
            return (
                f"{error}\nTempo has no trace {trace_id} (it may be sampled out or expired), "
                "or TEMPO_URL does not point at a Tempo query API."
            )
        return error
    # As in search, an empty message may be omitted while `metrics` is still reported.
    trace = data.get("trace", {} if "metrics" in data else None)
    if not isinstance(trace, dict):
        return _unreadable()
    try:
        return _render_trace(trace_id, trace, data)
    except (AttributeError, KeyError, TypeError, ValueError):
        return _unreadable()


def _render_trace(trace_id: str, trace: dict, response: dict) -> str:
    spans: list[tuple[dict, dict, dict]] = []
    dropped = 0
    for batch in trace.get("resourceSpans") or trace.get("batches") or []:
        resource = _attributes(batch.get("resource", {}).get("attributes", []))
        for scope in batch.get("scopeSpans") or batch.get("instrumentationLibrarySpans") or []:
            for span in scope.get("spans", []):
                attrs = _attributes(span.get("attributes", []))
                if _blocked(resource, attrs):
                    dropped += 1
                else:
                    spans.append((span, attrs, resource))

    notes = []
    if response.get("status") in ("PARTIAL", 1):
        notes.append(
            "[truncated] Tempo returned a partial trace, so spans are missing: "
            f"{_clean(response.get('message', 'no reason given'))}"
        )
    if dropped:
        if not spans:
            if notes:  # a partial trace: the spans not sent may be allowed ones
                return "\n".join([withheld_note(dropped, "span").strip(), *notes])
            return all_withheld_message(dropped)
        notes.append(withheld_note(dropped, "span").strip())
    if not spans:
        return "\n".join(
            [f"Tempo answered with no spans for trace {trace_id}.", *notes]
        )

    def start(span: dict) -> int:
        return int(span.get("startTimeUnixNano", 0))

    def duration_ms(span: dict) -> float:
        return (int(span.get("endTimeUnixNano", 0)) - start(span)) / 1e6

    def failed(span: dict) -> bool:
        return span.get("status", {}).get("code") in ("STATUS_CODE_ERROR", 2)

    # Errors first, then the slowest, so a cut removes the least useful spans.
    spans.sort(key=lambda s: (not failed(s[0]), -duration_ms(s[0])))
    began = min(start(span) for span, _, _ in spans)
    errors = sum(failed(span) for span, _, _ in spans)

    lines = [
        f"Tempo trace {trace_id}",
        f"Spans: {len(spans)}  with errors: {errors}  start {_utc(began)}",
    ]
    for span, attrs, resource in spans[:_SPAN_CAP]:
        where = "  ".join(
            _attribute(key, resource[key])
            for key in ("service.name", "k8s.namespace.name", _POD_KEY)
            if key in resource
        )
        parent = _hex_id(span.get("parentSpanId", ""))
        line = (
            f"\nspan {_hex_id(span.get('spanId', ''))}"
            + (f" parent {parent}" if parent else " (root)")
            + f"  +{(start(span) - began) / 1e6:.1f} ms  took {duration_ms(span):.1f} ms  "
            f"{where}  name={_clean(span.get('name', ''))}"
        )
        if failed(span):
            line += f"  ERROR {_clean(span.get('status', {}).get('message', ''))}".rstrip()
        lines.append(line)
        if failed(span) and attrs:
            lines.append(f"  {_attribute_list(attrs)}")
        for event in span.get("events", []):
            event_attrs = _attributes(event.get("attributes", []))
            if event.get("name") == "exception" or failed(span):
                lines.append(
                    f"  event {_clean(event.get('name', ''))}: {_attribute_list(event_attrs)}"
                )
    if len(spans) > _SPAN_CAP:
        lines.append(truncation_marker(len(spans) - _SPAN_CAP, "spans"))
    return _bounded(lines, notes)
