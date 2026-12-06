"""The web console is built, never committed, so every way of shipping the server must build it."""

import tomllib
from pathlib import Path

V4 = Path(__file__).resolve().parents[1]
ROOT = V4.parent


def _text(path):
    return path.read_text(encoding="utf-8")


def test_the_build_output_is_packaged():
    project = tomllib.loads(_text(V4 / "packages/kubeintellect-server/pyproject.toml"))
    build = project["tool"]["hatch"]["build"]
    assert "app/web_dist/**" in build["artifacts"]
    # A target's own list replaces the shared one, so the wheel has to name both.
    assert {"app/db/schema.sql", "app/web_dist/**"} <= set(
        build["targets"]["wheel"]["artifacts"]
    )


def test_the_image_builds_and_copies_it():
    dockerfile = _text(V4 / "Dockerfile")
    assert (
        "AS web" in dockerfile
        and "COPY --from=web" in dockerfile
        and "app/web_dist" in dockerfile
    )
    ignored = _text(V4 / ".dockerignore")
    # A developer's own build or packages must not stand in for the ones the image builds.
    assert (
        "**/node_modules/" in ignored
        and "packages/kubeintellect-server/app/web_dist/" in ignored
    )


def test_publishing_builds_it_before_the_wheel():
    workflow = _text(ROOT / ".github/workflows/publish.yml")
    assert (
        0
        <= workflow.find("kubeintellect-web")
        < workflow.find("python -m build --outdir dist packages/kubeintellect-server")
    )
    assert (
        0
        <= workflow.find("app/web_dist/index.html")
        < workflow.find("pypa/gh-action-pypi-publish")
    )


def test_ci_checks_the_console_the_wheel_and_the_image():
    workflow = _text(ROOT / ".github/workflows/ci.yml")
    for needle in (
        "npm run e2e",
        "app/web_dist/index.html",
        "WEB_CONSOLE_ENABLED=true",
        "/ui/",
    ):
        assert needle in workflow


def test_its_dependencies_are_watched():
    assert 'directory: "/v4/packages/kubeintellect-web"' in _text(
        ROOT / ".github/dependabot.yml"
    )


def test_it_is_not_committed():
    assert "v4/packages/kubeintellect-server/app/web_dist/" in _text(
        ROOT / ".gitignore"
    )
