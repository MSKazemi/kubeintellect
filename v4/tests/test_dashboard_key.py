"""A key for a dashboard has to be narrower than `readonly`.

Anything that can use a dashboard's stored credential can usually craft its own request through
it. A `readonly` key may still POST a chat turn, which runs the agent and spends model budget, so
a dashboard key reads a fixed list of GET paths and nothing else.
"""
from __future__ import annotations

import contextlib

import pytest
from fastapi import HTTPException
from starlette.requests import Request

from app import cli
from app.api.v1.auth import DASHBOARD_PATHS, get_user_role
from app.core.config import settings


def _req(method, path, key="dash-key", headers=()):
    return Request(
        {
            "type": "http",
            "method": method,
            "path": path,
            "query_string": b"",
            "headers": [*headers, (b"authorization", f"Bearer {key}".encode())],
        }
    )


@pytest.fixture(autouse=True)
def only_a_dashboard_key(monkeypatch):
    for name in (
        "KUBEINTELLECT_SUPERADMIN_KEYS",
        "KUBEINTELLECT_ADMIN_KEYS",
        "KUBEINTELLECT_OPERATOR_KEYS",
        "KUBEINTELLECT_READONLY_KEYS",
        "DEMO_KEY_HMAC_SECRET",
    ):
        monkeypatch.setattr(settings, name, "")
    monkeypatch.setattr(settings, "KUBEINTELLECT_DASHBOARD_KEYS", "dash-key")


def test_the_dashboard_paths_are_exactly_the_four_reads():
    assert DASHBOARD_PATHS == {"/v1/findings", "/v1/digest", "/v1/v5/status", "/v1/auth/whoami"}


@pytest.mark.parametrize("path", ["/v1/findings", "/v1/digest", "/v1/v5/status", "/v1/auth/whoami"])
def test_reads_the_dashboard_paths_as_readonly(path):
    assert get_user_role(_req("GET", path)) == "readonly"


@pytest.mark.parametrize(
    "method,path",
    [
        ("POST", "/v1/chat/completions"),
        ("POST", "/v1/findings"),
        ("HEAD", "/v1/findings"),
        ("GET", "/v1/preferences"),
        ("GET", "/v1/findings/"),
        ("GET", "/v1/episodes/x/postmortem"),
        ("GET", "/v1/events/replay/s"),
    ],
)
def test_everything_else_is_forbidden(method, path):
    with pytest.raises(HTTPException) as e:
        get_user_role(_req(method, path))
    assert e.value.status_code == 403


def test_a_forged_host_header_cannot_rename_the_path():
    forged = [(b"host", b"x/v1/findings?")]
    with pytest.raises(HTTPException) as e:
        get_user_role(_req("GET", "/v1/preferences", headers=forged))
    assert e.value.status_code == 403


def test_a_dashboard_key_alone_turns_authentication_on():
    with pytest.raises(HTTPException) as e:
        get_user_role(_req("GET", "/v1/findings", key="wrong"))
    assert e.value.status_code == 401


def test_the_restriction_wins_when_a_key_is_listed_twice(monkeypatch):
    monkeypatch.setattr(settings, "KUBEINTELLECT_ADMIN_KEYS", "dash-key")
    with pytest.raises(HTTPException) as e:
        get_user_role(_req("POST", "/v1/chat/completions"))
    assert e.value.status_code == 403


def test_the_running_app_enforces_it():
    from fastapi.testclient import TestClient

    from app.main import app

    client = TestClient(app)  # no lifespan: authentication happens before any handler needs it
    auth = {"Authorization": "Bearer dash-key"}
    assert client.get("/v1/auth/whoami", headers=auth).json() == {"role": "readonly"}
    chat = {"messages": [{"role": "user", "content": "hi"}]}
    assert client.post("/v1/chat/completions", json=chat, headers=auth).status_code == 403


def test_status_does_not_call_a_dashboard_only_setup_open(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(cli, "_CONFIG_FILE", tmp_path / "user.env")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cli, "_cluster_reachable", lambda _p: None)
    for var in ("KUBEINTELLECT_ADMIN_KEYS", "KUBEINTELLECT_OPERATOR_KEYS",
                "KUBEINTELLECT_READONLY_KEYS", "PROMETHEUS_URL", "LOKI_URL", "DATABASE_URL"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("USE_SQLITE", "true")
    monkeypatch.setenv("KUBECONFIG_PATH", str(tmp_path / "kubeconfig"))
    monkeypatch.setenv("KUBEINTELLECT_DASHBOARD_KEYS", "ki-dash-very-secret-value")
    with contextlib.suppress(SystemExit):
        cli.cmd_status(None)
    out = capsys.readouterr().out
    assert "open access" not in out
    assert "dashboard" in out
    assert "very-secret" not in out
    assert "KUBEINTELLECT_DASHBOARD_KEYS" in cli._MASK_KEYS


def test_the_chart_passes_the_key_to_the_server():
    import yaml
    from pathlib import Path

    chart = Path(__file__).resolve().parents[1] / "deploy" / "helm" / "kubeintellect"
    assert yaml.safe_load((chart / "values.yaml").read_text(encoding="utf-8"))["secrets"]["dashboardApiKeys"] == ""
    secret = (chart / "templates" / "secret.yaml").read_text(encoding="utf-8")
    assert "KUBEINTELLECT_DASHBOARD_KEYS: {{ .Values.secrets.dashboardApiKeys" in secret


# ── several people looking at one dashboard share one key, so one rate-limit bucket ──

def _limited_client(monkeypatch, **values):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from app.api.rate_limit import RateLimitMiddleware

    defaults = {"RATE_LIMIT_ENABLED": True, "RATE_LIMIT_PER_MIN": 1, "RATE_LIMIT_BURST": 3,
                "KUBEINTELLECT_DASHBOARD_KEYS": "dash-secret"}
    for name, value in {**defaults, **values}.items():
        monkeypatch.setattr(settings, name, value)
    app = FastAPI()
    app.add_middleware(RateLimitMiddleware)

    @app.get("/v1/findings")
    def findings():
        return {}

    return TestClient(app)


def _statuses(client, token, count):
    headers = {"Authorization": f"Bearer {token}"}
    return [client.get("/v1/findings", headers=headers).status_code for _ in range(count)]


def test_viewers_sharing_the_dashboard_key_are_not_limited_as_one_person(monkeypatch):
    client = _limited_client(monkeypatch)
    assert set(_statuses(client, "dash-secret", 96)) == {200}  # six overview loads at once


def test_the_dashboard_key_is_still_limited(monkeypatch):
    client = _limited_client(monkeypatch, RATE_LIMIT_DASHBOARD_PER_MIN=1, RATE_LIMIT_DASHBOARD_BURST=5)
    assert _statuses(client, "dash-secret", 6) == [200] * 5 + [429]
    refused = client.get("/v1/findings", headers={"Authorization": "Bearer dash-secret"})
    assert refused.headers["X-RateLimit-Limit"] == "1"
    assert "burst 5" in refused.json()["detail"]


@pytest.mark.parametrize("token", ["ro-secret", "made-up"])
def test_only_a_configured_dashboard_key_gets_the_larger_budget(monkeypatch, token):
    client = _limited_client(monkeypatch)
    assert _statuses(client, token, 4) == [200, 200, 200, 429]


def test_a_token_that_is_not_ascii_does_not_break_the_limiter(monkeypatch):
    client = _limited_client(monkeypatch)
    reply = client.get("/v1/findings", headers={"Authorization": "Bearer clé".encode("latin-1")})
    assert reply.status_code == 200
