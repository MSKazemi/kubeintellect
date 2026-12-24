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


# ── the datasource ────────────────────────────────────────────────────────────

_ON = ("grafanaDashboard.datasource.enabled=true", "secrets.dashboardApiKeys=ki-dash-abc",
       "grafanaDashboard.datasource.key=ki-dash-abc")


def _datasource_secrets(docs: list[dict]) -> list[dict]:
    return [d for d in docs if d["kind"] == "Secret" and "grafana_datasource" in d["metadata"].get("labels", {})]


def _datasource(docs: list[dict]) -> tuple[dict, dict]:
    (secret,) = _datasource_secrets(docs)
    (source,) = yaml.safe_load(secret["stringData"]["kubeintellect-datasource.yaml"])["datasources"]
    return secret, source


def test_no_datasource_secret_by_default():
    assert _datasource_secrets(_render()) == []
    assert _datasource_secrets(_render("grafanaDashboard.enabled=true")) == []


def test_the_datasource_matches_the_dashboard_and_the_service():
    docs = _render(*_ON)
    secret, source = _datasource(docs)
    assert secret["metadata"]["labels"]["grafana_datasource"] == "1"
    # kube-prometheus-stack looks for datasources only in Grafana's own namespace.
    assert secret["metadata"]["namespace"] == "monitoring"
    (service,) = [d for d in docs if d["kind"] == "Service" and d["metadata"]["name"] == "kubeintellect"]
    url = f"http://kubeintellect.{service['metadata']['namespace']}.svc:{service['spec']['ports'][0]['port']}"
    assert source["url"] == url
    assert source["jsonData"] == {"auth_method": "bearerToken", "allowedHosts": [url]}
    assert source["uid"] == "kubeintellect-api"
    assert source["type"] == INFINITY
    assert source["secureJsonData"] == {"bearerToken": "ki-dash-abc"}
    variables = {v["name"]: v for v in _load("ki-overview")["templating"]["list"]}
    assert variables["kubeintellect"]["current"]["value"] == source["uid"]


def test_a_dollar_in_the_key_survives_grafanas_variable_expansion():
    _secret, source = _datasource(_render(
        "grafanaDashboard.datasource.enabled=true",
        "secrets.dashboardApiKeys=ki$abc", "grafanaDashboard.datasource.key=ki$abc"))
    assert source["secureJsonData"]["bearerToken"] == "ki$$abc"


@pytest.mark.parametrize("sets,message", [
    (("grafanaDashboard.datasource.enabled=true",), "datasource.key is empty"),
    (("grafanaDashboard.datasource.enabled=true", "secrets.readonlyApiKeys=ki-ro-abc",
      "grafanaDashboard.datasource.key=ki-ro-abc"), "must be one of secrets.dashboardApiKeys"),
    # A standby replica answers with no findings, and each panel is a separate request through
    # the Service: "No known gaps" from the leader could sit above an empty list from a standby.
    (("grafanaDashboard.datasource.enabled=true", "secrets.dashboardApiKeys=dash",
      "grafanaDashboard.datasource.key=dash", "replicaCount=2"), "needs replicaCount=1"),
])
def test_the_datasource_refuses_a_key_that_is_not_a_dashboard_key(sets, message):
    helm = shutil.which("helm")
    if helm is None:
        pytest.skip("helm is not installed")
    command = [helm, "template", "ki", str(CHART)]
    for item in sets:
        command += ["--set", item]
    out = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", check=False)
    assert out.returncode != 0
    assert message in out.stderr


def _ingress_namespaces(docs: list[dict]) -> list[dict]:
    (policy,) = [d for d in docs if d["kind"] == "NetworkPolicy" and d["metadata"]["name"] == "kubeintellect"]
    return policy["spec"]["ingress"][0]["from"]


def test_a_narrowed_network_policy_still_lets_grafana_in():
    narrowed = ("networkPolicy.enabled=true",
                "networkPolicy.ingressFrom[0].podSelector.matchLabels.app=gateway")
    monitoring = {"namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "monitoring"}}}
    assert monitoring not in _ingress_namespaces(_render(*narrowed))
    assert monitoring in _ingress_namespaces(_render(*narrowed, *_ON))


def test_the_kind_monitoring_stack_installs_a_pinned_infinity_plugin():
    values = yaml.safe_load(
        (CHART.parents[3] / "deploy" / "kind" / "monitoring-values.yaml").read_text(encoding="utf-8"))
    assert f"{INFINITY}@4.1.8" in values["grafana"]["plugins"]


# ── what only a live Grafana showed ───────────────────────────────────────────

def _infinity_tables() -> list[dict]:
    return [p for _u, p in _all_panels() if p["type"] == "table" and p["datasource"]["type"] == INFINITY]


def test_a_prometheus_number_does_not_show_its_timestamp():
    for uid, panel in _all_panels():
        if panel["type"] == "stat" and panel["datasource"]["type"] == "prometheus":
            assert panel["options"]["reduceOptions"]["fields"] == "", (uid, panel["title"])


def test_an_empty_cell_does_not_repeat_the_empty_table_message():
    """`noValue` also fills null cells: a healthy stream's blank error read "No watch streams reported"."""
    for panel in _infinity_tables():
        own = {
            o["matcher"]["options"]: prop["value"]
            for o in panel["fieldConfig"]["overrides"]
            for prop in o["properties"] if prop["id"] == "noValue"
        }
        for column in panel["targets"][0]["columns"]:
            assert own.get(column["text"]), (panel["title"], column["text"])
            assert own[column["text"]] != panel["fieldConfig"]["defaults"]["noValue"]


def test_an_unknown_restore_point_says_unknown():
    (panel,) = [p for p in _infinity_tables() if p["title"] == "State captured before changes"]
    (override,) = [o for o in panel["fieldConfig"]["overrides"] if o["matcher"]["options"] == "Restorable"]
    assert {"id": "noValue", "value": "unknown"} in override["properties"]


def test_columns_keep_the_order_they_are_written_in():
    for panel in _infinity_tables():
        (organize,) = [t for t in panel["transformations"] if t["id"] == "organize"]
        wanted = [c["text"] for c in panel["targets"][0]["columns"]]
        assert sorted(organize["options"]["indexByName"], key=organize["options"]["indexByName"].get) == wanted


@pytest.mark.parametrize("uid", DASHBOARDS)
def test_every_line_of_panels_is_full_width(uid):
    """Grafana floats a panel up into any hole above it, which reorders the page."""
    lines: dict[int, int] = {}
    for panel in _panels(uid):
        lines[panel["gridPos"]["y"]] = lines.get(panel["gridPos"]["y"], 0) + panel["gridPos"]["w"]
    assert set(lines.values()) == {24}, lines


# ── `helm upgrade --reuse-values` keeps the old release's values, without the new defaults ──

def test_an_upgrade_that_reuses_older_values_still_renders():
    documents = _render("grafanaDashboard=null", "secrets.dashboardApiKeys=null", "networkPolicy.enabled=true")
    assert documents
    assert _dashboard_maps(documents) == []


def test_turning_it_on_over_older_values_keeps_the_sidecar_labels():
    """Without the label the sidecar ignores the object, and nothing says why."""
    documents = _render(
        # helm cannot null a block and set inside it, so remove the defaults an old release lacks
        "grafanaDashboard.labels=null",
        "grafanaDashboard.datasource.labels=null",
        "grafanaDashboard.enabled=true",
        "grafanaDashboard.datasource.enabled=true",
        "grafanaDashboard.datasource.key=dash",
        "secrets.dashboardApiKeys=dash",
    )
    (board,) = _dashboard_maps(documents)
    assert board["metadata"]["labels"]["grafana_dashboard"] == "1"
    (source,) = [
        d for d in documents
        if d["kind"] == "Secret" and d["metadata"]["name"].endswith("-grafana-datasource")
    ]
    assert source["metadata"]["labels"]["grafana_datasource"] == "1"


# ── a failed query must not read as a clean one ───────────────────────────────

def test_an_empty_table_never_asserts_that_there_is_nothing():
    """Grafana shows a table's `noValue` when the query failed too, beside a small error mark."""
    honest = ("Nothing returned.", "Unknown:", "No digest", "No data")
    for uid, panel in _all_panels():
        if panel["type"] != "table":
            continue
        text = panel["fieldConfig"]["defaults"].get("noValue", "")
        assert text.startswith(honest), (uid, panel["title"], text)


def test_recent_detections_asks_for_everything_the_server_holds():
    """The endpoint returns the latest 100 unless asked; the panel is titled "since restart"."""
    from app.detectors.engine import _FINDINGS_RING_SIZE

    (panel,) = [p for p in _panels("ki-overview") if p["title"].startswith("Recent detections")]
    assert urlsplit(panel["targets"][0]["url"]).query == f"limit={_FINDINGS_RING_SIZE}"


# ── the load one dashboard puts on the server ─────────────────────────────────

def test_several_viewers_fit_in_the_dashboard_keys_rate_budget():
    from app.core.config import Settings

    board = _load("ki-overview")
    per_load = sum(len(p["targets"]) for p in _panels("ki-overview") if p["datasource"]["type"] == INFINITY)
    refresh = int(board["refresh"].removesuffix("s"))
    defaults = Settings.model_fields
    viewers = 6
    assert per_load * viewers <= defaults["RATE_LIMIT_DASHBOARD_BURST"].default
    assert per_load * viewers * (60 / refresh) <= defaults["RATE_LIMIT_DASHBOARD_PER_MIN"].default
