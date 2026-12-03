"""The shipped Grafana dashboards must not be able to look healthy by accident.

A dashboard fails quietly: a misspelled metric draws an empty panel, `or vector(0)` turns a
missing series into a reassuring zero, and a green default colours the absence of an answer.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path
from urllib.parse import urlsplit

import pytest
import yaml

from app.api.v1.auth import DASHBOARD_PATHS

CHART = Path(__file__).resolve().parents[1] / "deploy" / "helm" / "kubeintellect"
DASHBOARDS = {"ki-overview": "kubeintellect-overview.json", "ki-agent": "kubeintellect-agent.json"}
INFINITY = "yesoreyeram-infinity-datasource"


def _load(uid: str) -> dict:
    return json.loads((CHART / "dashboards" / DASHBOARDS[uid]).read_text(encoding="utf-8"))


def _panels(uid: str) -> list[dict]:
    return [p for p in _load(uid)["panels"] if p["type"] != "row"]


def _all_panels() -> list[tuple[str, dict]]:
    return [(uid, p) for uid in DASHBOARDS for p in _panels(uid)]


def _targets() -> list[tuple[str, str, dict]]:
    return [(uid, p["title"], t) for uid, p in _all_panels() for t in p["targets"]]


@pytest.mark.parametrize("uid", DASHBOARDS)
def test_dashboards_parse(uid):
    board = _load(uid)
    assert board["uid"] == uid
    assert len({p["id"] for p in board["panels"]}) == len(board["panels"])
    names = {v["name"] for v in board["templating"]["list"]}
    assert "prometheus" in names
    if uid == "ki-overview":
        assert {"kubeintellect", "headlampUrl"} <= names


def test_every_panel_uses_a_datasource_variable():
    allowed = {"${prometheus}": "prometheus", "${kubeintellect}": INFINITY}
    for uid, panel in _all_panels():
        for source in [panel["datasource"], *(t["datasource"] for t in panel["targets"])]:
            assert source["uid"] in allowed, (uid, panel["title"], source)
            assert source["type"] == allowed[source["uid"]], (uid, panel["title"], source)


def test_no_query_invents_zero():
    for uid, title, target in _targets():
        assert "vector(" not in target.get("expr", ""), (uid, title)


def test_missing_data_is_never_blank_or_green():
    for uid, panel in _all_panels():
        defaults = panel["fieldConfig"]["defaults"]
        if panel["type"] != "timeseries":
            assert defaults.get("noValue"), (uid, panel["title"], "says nothing when empty")
        for step in defaults.get("thresholds", {}).get("steps", [])[:1]:
            assert step["color"] != "green", (uid, panel["title"], "base colour is green")


def test_every_kubeintellect_and_http_metric_exists_in_a_real_scrape():
    from fastapi.testclient import TestClient

    from app.main import app

    client = TestClient(app)
    client.get("/v1/auth/whoami")
    declared = set(re.findall(r"^# TYPE (\S+)", client.get("/metrics").text, re.M))
    declared |= {name.removesuffix("_total") for name in declared}
    used = set()
    for _uid, _title, target in _targets():
        used |= set(re.findall(r"\b((?:kubeintellect|http|process)_[a-z0-9_]+)", target.get("expr", "")))
    assert used, "no KubeIntellect metric is queried at all"
    for name in used:
        family = re.sub(r"_(total|bucket|sum|count)$", "", name)
        assert name in declared or family in declared, f"{name} is not exposed by /metrics"


def test_generic_metrics_are_scoped_to_the_kubeintellect_job():
    for uid, title, target in _targets():
        for selector in re.findall(r"\b(?:http_|process_|up\b)[a-z0-9_]*(\{[^}]*\})?", target.get("expr", "")):
            assert 'job="$job"' in selector, (uid, title, target["expr"])


def test_every_infinity_url_is_a_dashboard_path():
    urls = [t["url"] for _u, _p, t in _targets() if t["datasource"]["type"] == INFINITY]
    assert urls
    for url in urls:
        assert urlsplit(url).path in DASHBOARD_PATHS, url
        assert not urlsplit(url).netloc, "the host comes from the datasource, not the dashboard"


def test_coverage_is_the_first_row():
    panels = _load("ki-overview")["panels"]
    assert panels[0]["type"] == "row" and panels[0]["title"] == "Coverage"
    first = min((p for p in panels if p["type"] != "row"), key=lambda p: (p["gridPos"]["y"], p["gridPos"]["x"]))
    assert first["targets"][0]["url"] == "/v1/findings"
    assert first["title"] == "Known gaps in detection"


def _render(*sets: str) -> list[dict]:
    helm = shutil.which("helm")
    if helm is None:
        pytest.skip("helm is not installed")
    command = [helm, "template", "ki", str(CHART), "--namespace", "ki"]
    for item in sets:
        command += ["--set", item]
    out = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", check=True).stdout
    return [d for d in yaml.safe_load_all(out) if d]


def _dashboard_maps(docs: list[dict]) -> list[dict]:
    return [d for d in docs if d["kind"] == "ConfigMap" and "kubeintellect-overview.json" in d.get("data", {})]


def test_configmap_renders_only_when_enabled():
    assert _dashboard_maps(_render()) == []
    (rendered,) = _dashboard_maps(_render("grafanaDashboard.enabled=true"))
    assert rendered["metadata"]["labels"]["grafana_dashboard"] == "1"
    assert rendered["metadata"]["namespace"] == "kubeintellect"  # the chart's `namespace` value
    (moved,) = _dashboard_maps(
        _render("grafanaDashboard.enabled=true", "grafanaDashboard.namespace=monitoring")
    )
    assert moved["metadata"]["namespace"] == "monitoring"
    for uid, name in DASHBOARDS.items():
        assert json.loads(rendered["data"][name]) == _load(uid)


def test_a_headlamp_address_reaches_the_dashboard():
    (rendered,) = _dashboard_maps(
        _render("grafanaDashboard.enabled=true", "grafanaDashboard.headlampUrl=https://headlamp.example.com")
    )
    board = json.loads(rendered["data"]["kubeintellect-overview.json"])
    (variable,) = [v for v in board["templating"]["list"] if v["name"] == "headlampUrl"]
    assert variable["query"] == variable["current"]["value"] == "https://headlamp.example.com"
