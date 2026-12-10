"""The namespace filter reads each result's own label, so a query may not choose what it says."""
from __future__ import annotations

import pytest

from app.tools import loki_tool as lt
from app.tools import namespace_guard as ng
from app.tools import prometheus_tool as pt


@pytest.fixture(autouse=True)
def no_requests(monkeypatch):
    """A refused query must not reach a datasource at all."""

    def _boom(*args, **kwargs):
        raise AssertionError("a request was made")

    monkeypatch.setattr(lt.httpx, "Client", _boom)
    monkeypatch.setattr(pt.httpx, "Client", _boom)
    monkeypatch.setattr(lt.settings, "LOKI_URL", "http://loki.invalid")


@pytest.mark.parametrize(
    "logql",
    [
        '{app="dns"} | drop namespace',
        '{app="dns"} | keep app',
        '{app="dns"} | label_format namespace="shop"',
        '{app="dns"} | label_format ns=namespace',
        '{app="dns"} # "\n | drop namespace |= "x"',
    ],
)
def test_loki_refuses_a_stage_that_removes_the_label(logql):
    out = lt.query_loki.func(logql)
    assert out.startswith("[Protected]") and "namespace" in out


def test_prometheus_refuses_label_replace_onto_namespace():
    query = 'label_replace(kube_pod_info{pod=~"dns.*"}, "namespace", "shop", "pod", "(.*)")'
    assert pt.query_prometheus.func(query).startswith("[Protected]")


@pytest.mark.parametrize(
    "query",
    [
        "{namespace=`kube-system`}",
        "{namespace='kube-system'}",
        r'{namespace="kube\x2dsystem"}',
        "{namespace=~`kube-.*`}",
        '{namespace # c\n = "kube-system"}',
    ],
)
def test_every_string_form_of_a_blocked_namespace_is_seen(query):
    assert ng.blocked_namespace_in_query(query) is not None


@pytest.mark.parametrize(
    "query",
    [
        '{app="web"} |= "drop namespace"',
        '{app="web"} |= "# not a comment" | drop pod',
        '{app="web"} | json | keep namespace, level',
        'sum by (namespace) (rate({app="web"} | keep namespace [5m]))',
        'label_replace(up, "service", "$1", "endpoint", "(.*)")',
        'up{namespace!=`kube-system`}',
    ],
)
def test_ordinary_queries_are_not_refused(query):
    assert not ng.query_rewrites_namespace_label(query)
    assert ng.blocked_namespace_in_query(query) is None
