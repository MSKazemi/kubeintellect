"""The web console is served only when asked, and serving it opens nothing else.

Four things could go wrong: it appears on a server whose operator never turned it on, a crafted path
reads a file outside the build, a build that is missing answers as if all were well, and the rate-limit
exemption for page files turns into a way around the limit on the API.
"""

import pytest
from app.api.rate_limit import RateLimitMiddleware
from app.core.config import Settings, settings
from app.main import app as real_app
from app.web_console import is_console_asset, mount_console
from fastapi import FastAPI
from fastapi.testclient import TestClient


@pytest.fixture()
def dist(tmp_path):
    root = tmp_path / "web_dist"
    (root / "assets").mkdir(parents=True)
    (root / "index.html").write_text(
        "<!doctype html><title>console</title>", encoding="utf-8"
    )
    (root / "assets" / "app.js").write_text("1", encoding="utf-8")
    (tmp_path / "secret.txt").write_text("outside", encoding="utf-8")
    return root


def _client(dist):
    app = FastAPI()
    mount_console(app, dist)
    return TestClient(app)


def test_it_is_off_by_default():
    assert Settings.model_fields["WEB_CONSOLE_ENABLED"].default is False
    assert TestClient(real_app).get("/ui/").status_code == 404


@pytest.mark.parametrize("path", ["/ui/", "/ui/investigations/auto-fnd-1.v2"])
def test_pages_answer_with_the_app_and_its_headers(dist, path):
    r = _client(dist).get(path)
    assert r.status_code == 200 and "console" in r.text
    assert "frame-ancestors 'none'" in r.headers["content-security-policy"]
    assert r.headers["x-content-type-options"] == "nosniff"
    assert r.headers["referrer-policy"] == "no-referrer"
    assert r.headers["cache-control"] == "no-cache"


def test_assets_are_served_and_a_missing_one_is_404(dist):
    client = _client(dist)
    assert "immutable" in client.get("/ui/assets/app.js").headers["cache-control"]
    assert client.get("/ui/assets/gone.js").status_code == 404


@pytest.mark.parametrize(
    "path",
    ["/ui/%2e%2e/secret.txt", "/ui/..%2fsecret.txt", "/ui/assets/..%2f..%2fsecret.txt"],
)
def test_nothing_outside_the_build_is_served(dist, path):
    assert "outside" not in _client(dist).get(path).text


def test_missing_files_are_said_out_loud(tmp_path):
    r = _client(tmp_path / "nowhere").get("/ui/")
    assert r.status_code == 503 and "files are missing" in r.text


@pytest.mark.parametrize(
    "method,path,expected",
    [
        ("GET", "/ui", True),
        ("HEAD", "/ui/assets/app.js", True),
        ("POST", "/ui/", False),
        ("GET", "/uix", False),
        ("GET", "/v1/findings", False),
    ],
)
def test_which_requests_are_assets(method, path, expected):
    assert is_console_asset(method, path) is expected


def _limited(monkeypatch, enabled):
    monkeypatch.setattr(settings, "WEB_CONSOLE_ENABLED", enabled)
    monkeypatch.setattr(settings, "RATE_LIMIT_ENABLED", True)
    monkeypatch.setattr(settings, "RATE_LIMIT_BURST", 1)
    monkeypatch.setattr(settings, "RATE_LIMIT_PER_MIN", 1)
    app = FastAPI()
    app.add_middleware(RateLimitMiddleware)
    app.get("/ui/x")(lambda: "ok")
    app.get("/v1/x")(lambda: "ok")
    return TestClient(app)


def test_assets_are_not_rate_limited_but_the_api_still_is(monkeypatch):
    client = _limited(monkeypatch, True)
    assert [client.get("/ui/x").status_code for _ in range(3)] == [200, 200, 200]
    client.get("/v1/x")
    assert client.get("/v1/x").status_code == 429
    assert client.get("/v1/x", headers={"Host": "h/ui/"}).status_code == 429


def test_with_the_flag_off_nothing_is_exempt(monkeypatch):
    client = _limited(monkeypatch, False)
    client.get("/ui/x")
    assert client.get("/ui/x").status_code == 429


@pytest.mark.parametrize("path", ["/ui/%00", "/ui/" + "a" * 300, "/ui/assets/%00.js"])
def test_a_path_the_filesystem_refuses_is_not_a_crash(dist, path):
    assert _client(dist).get(path).status_code < 500


def test_the_bare_prefix_leads_to_the_console(dist):
    r = _client(dist).get("/ui", follow_redirects=False)
    assert r.status_code in (307, 308) and r.headers["location"] == "/ui/"
