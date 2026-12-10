"""`query_tempo` — read-only trace evidence from Grafana Tempo (issue #18).

The properties this file holds are about what the tool may *claim*. A trace backend that is not
configured, cannot be reached or answers with something unreadable must produce an error, never
an empty list that reads as "there are no traces". The namespace blocklist and secret redaction
apply to spans as they apply to logs.

Every request goes through `httpx.MockTransport`: no real Tempo is contacted.
"""
from __future__ import annotations

import base64
import time

import httpx
import pytest

from app.core.config import Settings, settings
from app.tools import registry
from app.tools import tempo_tool
from app.tools.output_policy import POLICY_LINE_RE, UNAVAILABLE_MARKER
from app.tools.tempo_tool import query_tempo

_URL = "http://tempo.invalid:3200"
_TRACE_ID = "2f3e0cee77ae5dc9c17ade3689eb2e54"


@pytest.fixture(autouse=True)
def _configured(monkeypatch):
    monkeypatch.setattr(settings, "TEMPO_URL", _URL)


@pytest.fixture
def tempo(monkeypatch):
    """Serve `handler` as Tempo; returns the list of requests the tool sent."""
    real_client = httpx.Client

    def install(handler):
        sent: list[httpx.Request] = []

        def record(request):
            sent.append(request)
            return handler(request)

        monkeypatch.setattr(
            tempo_tool.httpx, "Client",
            lambda **kw: real_client(transport=httpx.MockTransport(record), **kw),
        )
        return sent

    return install


def _answer(payload, status=200):
    return lambda _req: httpx.Response(status, json=payload)


def _attr(key, value):
    if isinstance(value, bool):
        return {"key": key, "value": {"boolValue": value}}
    if isinstance(value, int):
        return {"key": key, "value": {"intValue": str(value)}}
    return {"key": key, "value": {"stringValue": value}}


def _b64(hex_id):
    return base64.b64encode(bytes.fromhex(hex_id)).decode()


def _span(name, *, span_id="563d623c76514f8e", start=1_700_000_000_000_000_000,
          ms=5, error="", attrs=None, events=None):
    span = {
        "spanId": _b64(span_id), "name": name,
        "startTimeUnixNano": str(start), "endTimeUnixNano": str(start + ms * 1_000_000),
        "attributes": [_attr(k, v) for k, v in (attrs or {}).items()],
    }
    if error:
        span["status"] = {"code": "STATUS_CODE_ERROR", "message": error}
    if events:
        span["events"] = events
    return span


def _resource(service, namespace, spans, **extra):
    attrs = {"service.name": service, "k8s.namespace.name": namespace, **extra}
    return {
        "resource": {"attributes": [_attr(k, v) for k, v in attrs.items()]},
        "scopeSpans": [{"spans": spans}],
    }


def _trace(*resources, **extra):
    return {"trace": {"resourceSpans": list(resources)}, **extra}


def _found(trace_id, *spans, root="frontend"):
    return {
        "traceID": trace_id, "rootServiceName": root, "rootTraceName": f"GET /{root}",
        "startTimeUnixNano": "1700000000000000000", "durationMs": 557,
        "spanSets": [{"spans": list(spans), "matched": len(spans)}],
    }


def _hit(namespace, service="shop", name="update-billing"):
    return {
        "spanID": "563d623c76514f8e", "name": name, "durationNanos": "446979497",
        "attributes": [_attr("k8s.namespace.name", namespace), _attr("service.name", service)],
    }


def search(**kwargs):
    return str(query_tempo.invoke(kwargs))


# ── Never read a failure as "no traces" ──────────────────────────────────────

class TestAFailureIsAnError:
    def _assert_error(self, out):
        assert "error" in out.lower() or "not configured" in out.lower(), out
        assert "no traces matched" not in out.lower(), out

    def test_unconfigured(self, monkeypatch, tempo):
        monkeypatch.setattr(settings, "TEMPO_URL", "")
        sent = tempo(_answer({"traces": []}))
        out = search()
        assert "not configured" in out and UNAVAILABLE_MARKER in out
        assert not sent
        self._assert_error(out)

    @pytest.mark.parametrize("kwargs", [{}, {"trace_id": _TRACE_ID}])
    def test_unreachable(self, tempo, kwargs):
        def refuse(req):
            raise httpx.ConnectError("connection refused", request=req)

        tempo(refuse)
        out = search(**kwargs)
        assert "Cannot reach Tempo" in out and UNAVAILABLE_MARKER in out
        self._assert_error(out)

    def test_timeout(self, tempo):
        def slow(req):
            raise httpx.ReadTimeout("slow", request=req)

        tempo(slow)
        out = search()
        assert "timed out" in out
        self._assert_error(out)

    @pytest.mark.parametrize("status", [302, 400, 401, 500])
    def test_http_status(self, tempo, status):
        tempo(lambda _r: httpx.Response(status, text="parse error"))
        out = search()
        assert f"HTTP {status}" in out
        self._assert_error(out)

    @pytest.mark.parametrize("kwargs", [{}, {"trace_id": _TRACE_ID}])
    @pytest.mark.parametrize("body", ["<html>login</html>", "[]", "{}", '{"status": "ok"}'])
    def test_a_200_that_is_not_a_tempo_answer(self, tempo, kwargs, body):
        tempo(lambda _r: httpx.Response(200, text=body))
        out = search(**kwargs)
        self._assert_error(out)
        assert "Tempo error" in out

    def test_a_real_empty_search_says_what_was_asked(self, tempo):
        # Tempo's protobuf JSON omits an empty `traces` array and keeps `metrics`.
        tempo(_answer({"metrics": {"completedJobs": 1}}))
        out = search(traceql="{ status = error }", since="15m")
        assert "No traces matched" in out and "{ status = error }" in out and "15m" in out
        assert "sampl" in out.lower()

    def test_an_unknown_trace_id(self, tempo):
        tempo(lambda _r: httpx.Response(404, text="trace not found"))
        out = search(trace_id=_TRACE_ID)
        assert "HTTP 404" in out and _TRACE_ID in out


class TestArguments:
    @pytest.mark.parametrize("kwargs", [
        {"trace_id": "../../status/config"},
        {"trace_id": "abc?x=1"},
        {"trace_id": _TRACE_ID, "traceql": "{}"},
        {"since": "yesterday"},
        {"since": "0m"},
    ])
    def test_a_bad_argument_sends_nothing(self, tempo, kwargs):
        sent = tempo(_answer({"traces": []}))
        out = search(**kwargs)
        assert "Tempo error" in out
        assert not sent


# ── Requests ─────────────────────────────────────────────────────────────────

class TestRequests:
    def test_search_parameters(self, tempo):
        sent = tempo(_answer({"traces": []}))
        search(traceql='{ resource.service.name = "shop" }', since="2h", limit=500)
        (req,) = sent
        assert req.method == "GET" and req.url.path == "/api/search"
        q = req.url.params["q"]
        assert q.startswith('{ resource.service.name = "shop" } | select(')
        assert "resource.k8s.namespace.name" in q
        assert "resource.namespace," in q, "the other namespace spelling must come back to be checked"
        assert req.url.params["limit"] == "50"
        assert int(req.url.params["end"]) - int(req.url.params["start"]) == 7200

    def test_select_goes_before_a_query_hint(self, tempo):
        sent = tempo(_answer({"traces": []}))
        search(traceql="{ status = error } with (most_recent=true)")
        q = sent[0].url.params["q"]
        assert q.endswith("with (most_recent=true)")
        assert q.index("| select(") < q.index("with (")

    def test_trace_by_id_uses_the_v2_endpoint(self, tempo):
        sent = tempo(_answer(_trace(_resource("shop", "prod", [_span("GET /")]))))
        search(trace_id=_TRACE_ID)
        assert sent[0].url.path == f"/api/v2/traces/{_TRACE_ID}"

    def test_a_url_without_a_scheme_or_with_a_slash(self, monkeypatch, tempo):
        monkeypatch.setattr(settings, "TEMPO_URL", "tempo.invalid:3200/")
        sent = tempo(_answer({"traces": []}))
        search()
        assert str(sent[0].url).startswith("http://tempo.invalid:3200/api/search?")


# ── Rendering ────────────────────────────────────────────────────────────────

class TestRendering:
    def test_search_results(self, tempo):
        tempo(_answer({"traces": [_found(_TRACE_ID, _hit("prod"))]}))
        out = search()
        for expected in (_TRACE_ID, "557", "shop", "update-billing", "prod", "447"):
            assert expected in out, out

    def test_reaching_the_limit_is_said(self, tempo):
        tempo(_answer({"traces": [_found(_TRACE_ID, _hit("prod"))]}))
        out = search(limit=1)
        assert any(POLICY_LINE_RE.search(line) and "limit" in line for line in out.splitlines())

    def test_matched_spans_that_were_not_returned_are_counted(self, tempo):
        hit = _found(_TRACE_ID, _hit("prod"))
        hit["spanSets"][0]["matched"] = 40
        tempo(_answer({"traces": [hit]}))
        line = next(ln for ln in search().splitlines() if "matched spans" in ln)
        assert POLICY_LINE_RE.search(line) and "39 matched spans omitted" in line
        assert _TRACE_ID in line

    def test_a_trace_shows_errors_and_exceptions_first(self, tempo):
        events = [{"name": "exception", "attributes": [
            _attr("exception.type", "CardDeclined"), _attr("exception.message", "no funds")]}]
        tempo(_answer(_trace(_resource("billing", "prod", [
            _span("GET /health", ms=900),
            _span("charge", span_id="00000000000000ab", error="payment failed", events=events,
                  attrs={"http.response.status_code": 502}),
        ], **{"k8s.pod.name": "billing-service-7d9f8b6c5d-x2k4p"}))))
        out = search(trace_id=_TRACE_ID)
        for expected in (_TRACE_ID, "billing", "charge", "ERROR", "payment failed",
                         "CardDeclined", "no funds", "502", "00000000000000ab", "900",
                         "billing-service-7d9f8b6c5d-x2k4p"):
            assert expected in out, out
        assert out.index("charge") < out.index("GET /health")

    def test_the_older_batches_field_is_read(self, tempo):
        resource = _resource("shop", "prod", [_span("legacy-span")])
        tempo(_answer({"trace": {"batches": [resource]}}))
        assert "legacy-span" in search(trace_id=_TRACE_ID)

    def test_a_partial_trace_says_so(self, tempo):
        tempo(_answer(_trace(_resource("shop", "prod", [_span("a")]),
                             status="PARTIAL", message="trace exceeds max size")))
        out = search(trace_id=_TRACE_ID)
        line = next(ln for ln in out.splitlines() if "partial" in ln.lower())
        assert POLICY_LINE_RE.search(line) and "max size" in line

    def test_a_large_trace_is_bounded_and_says_so(self, tempo):
        spans = [_span(f"operation-number-{i:04d}", ms=i) for i in range(400)]
        tempo(_answer(_trace(_resource("shop", "prod", spans))))
        out = search(trace_id=_TRACE_ID)
        assert len(out) < 7_000
        assert "[truncated" in out and "omitted" in out


    def test_dropped_attributes_are_counted(self, tempo):
        attrs = {f"attr.{i:02d}": "v" for i in range(20)}
        tempo(_answer(_trace(_resource("shop", "prod", [_span("q", error="x", attrs=attrs)]))))
        assert "8 attributes omitted" in search(trace_id=_TRACE_ID)

    def test_an_answer_with_metrics_but_no_trace_is_no_spans(self, tempo):
        tempo(_answer({"metrics": {"inspectedBytes": "12"}}))
        out = search(trace_id=_TRACE_ID)
        assert "no spans" in out and _TRACE_ID in out and "Tempo error" not in out


# ── Namespace blocklist ──────────────────────────────────────────────────────

class TestBlockedNamespaces:
    @pytest.mark.parametrize("query", [
        '{ resource.k8s.namespace.name = "kube-system" }',
        '{ .k8s.namespace.name="kube-system" }',
        '{ resource.k8s.namespace.name =~ "kube-.*" }',
        '{ resource."k8s.namespace.name" = "kube-system" }',
        '{ resource.namespace = "kube-system" }',
    ])
    def test_a_query_naming_one_is_refused(self, tempo, query):
        sent = tempo(_answer({"traces": []}))
        assert "[Protected]" in search(traceql=query)
        assert not sent

    def test_search_hits_from_one_are_dropped(self, tempo):
        hidden_id = "a" * 32
        tempo(_answer({"traces": [
            _found(hidden_id, _hit("kube-system", "coredns", "secret-op"), root="coredns"),
            _found(_TRACE_ID, _hit("prod"), _hit("kube-system", "coredns", "secret-op"),
                   root="coredns"),
        ]}))
        out = search()
        assert _TRACE_ID in out and "[Protected]" in out
        assert "coredns" not in out and "secret-op" not in out and hidden_id not in out

    def test_spans_from_one_are_dropped(self, tempo):
        tempo(_answer(_trace(
            _resource("shop", "prod", [_span("visible")]),
            _resource("coredns", "kube-system", [_span("hidden-op", error="hidden-detail")]),
        )))
        out = search(trace_id=_TRACE_ID)
        assert "visible" in out and "[Protected]" in out
        assert "coredns" not in out and "hidden" not in out

    def test_everything_withheld_is_not_an_empty_result(self, tempo):
        tempo(_answer(_trace(_resource("coredns", "kube-system", [_span("x")]))))
        out = search(trace_id=_TRACE_ID)
        assert "[Protected]" in out and "withheld" in out and "coredns" not in out

    @pytest.mark.parametrize("matched, limit", [(40, 20), (1, 1)])
    def test_all_withheld_with_more_unseen_does_not_say_nothing_else_matched(
            self, tempo, matched, limit):
        hit = _found(_TRACE_ID, _hit("kube-system"))
        hit["spanSets"][0]["matched"] = matched
        tempo(_answer({"traces": [hit]}))
        out = search(limit=limit)
        assert "withheld" in out and "Nothing else matched" not in out

    def test_all_withheld_from_a_partial_trace_keeps_the_partial_notice(self, tempo):
        tempo(_answer(_trace(_resource("coredns", "kube-system", [_span("x")]),
                             status="PARTIAL", message="trace exceeds max size")))
        out = search(trace_id=_TRACE_ID)
        assert "withheld" in out and "partial" in out and "Nothing else matched" not in out


# ── Secrets ──────────────────────────────────────────────────────────────────

class TestRedaction:
    def test_attributes_events_and_messages(self, tempo):
        attrs = {
            "http.request.header.authorization": "Bearer hunter2-a",
            "url.full": "https://api.example.com/v1?access_token=hunter2-b&x=1",
            "db.connection_string": "postgres://svc:hunter2-c@db:5432/shop",
            "db.statement": "ALTER USER svc WITH PASSWORD 'hunter2-d'",
        }
        events = [{"name": "exception", "attributes": [
            _attr("exception.message", "refused: password=hunter2-e")]}]
        tempo(_answer(_trace(_resource("shop", "prod", [
            _span("q", error="auth failed for Bearer hunter2-f", attrs=attrs, events=events)]))))
        out = search(trace_id=_TRACE_ID)
        assert "hunter2" not in out, out
        assert "<redacted" in out and "auth failed" in out

    def test_search_span_names(self, tempo):
        tempo(_answer({"traces": [
            _found(_TRACE_ID, _hit("prod", name="GET /reset?token=hunter2-g"))]}))
        out = search()
        assert "hunter2" not in out and _TRACE_ID in out

    def test_credentials_in_the_configured_url_are_not_echoed(self, monkeypatch, tempo):
        monkeypatch.setattr(settings, "TEMPO_URL", "http://svc:hunter2@tempo.invalid:3200")

        def refuse(req):
            raise httpx.ConnectError("refused", request=req)

        tempo(refuse)
        out = search()
        assert "hunter2" not in out and "Cannot reach Tempo" in out

    def test_an_error_body_is_redacted(self, tempo):
        tempo(lambda _r: httpx.Response(500, text="token=hunter2-h rejected"))
        assert "hunter2" not in search()

    def test_quoted_keys_in_a_body_or_a_key_value_list(self, tempo):
        events = [{"name": "exception", "attributes": [
            {"key": "exception.context", "value": {"kvlistValue": {"values": [
                _attr("password", "hunter2-i")]}}}]}]
        attrs = {
            "http.request.body": '{"user": "a", "password": "hunter2-j"}',
            "rpc.payload": '{\\"api_key\\": \\"hunter2-k\\"}',
            "db.pwd": "hunter2-l",
        }
        tempo(_answer(_trace(_resource("shop", "prod", [
            _span("q", error="x", attrs=attrs, events=events)]))))
        out = search(trace_id=_TRACE_ID)
        assert "hunter2" not in out, out

    def test_a_long_unbroken_value_does_not_stall_the_redaction(self, tempo):
        attrs = {"payload": "a" * 100_000, "dotted": "a." * 50_000}
        tempo(_answer(_trace(_resource("shop", "prod", [_span("q", error="x", attrs=attrs)]))))
        began = time.monotonic()
        out = search(trace_id=_TRACE_ID)
        assert time.monotonic() - began < 30
        assert "chars omitted" in out

# ── Registration ─────────────────────────────────────────────────────────────

class TestOffByDefault:
    def test_the_setting_is_empty_by_default(self):
        assert Settings.model_fields["TEMPO_URL"].default == ""

    @pytest.mark.parametrize("url", ["", "   "])
    def test_without_a_url_there_is_no_tool(self, monkeypatch, url):
        monkeypatch.setattr(settings, "TEMPO_URL", url)
        assert [t.name for t in registry.build_tools()] == [
            "run_kubectl", "run_helm", "query_prometheus", "query_loki"]

    def test_with_a_url_it_is_registered_last(self):
        assert [t.name for t in registry.build_tools()][-1] == "query_tempo"
