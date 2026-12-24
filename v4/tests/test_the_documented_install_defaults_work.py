"""What a new user copies from the example file and the install steps has to work.

`.env.example` selected Azure while the server defaults to OpenAI, so `cp .env.example .env`
plus an OpenAI key did not start. The Compose steps ran that `cp` in the repository root, where
there is no such file. And the one-off Postgres containers we start or suggest were published
on every interface.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

from app import cli
from app.core.config import Settings

_V4 = Path(__file__).resolve().parents[1]
_EXAMPLE = _V4 / ".env.example"


def test_the_example_env_works_with_only_an_openai_key(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("LLM_PROVIDER", "AZURE_OPENAI_API_KEY", "AZURE_OPENAI_ENDPOINT"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")

    settings = Settings(_env_file=_EXAMPLE)  # type: ignore[call-arg]

    assert settings.LLM_PROVIDER == Settings.model_fields["LLM_PROVIDER"].default


@pytest.mark.parametrize("page", ["README.md", "docs/index.md", "docs/deploy/docker-compose.md"])
def test_the_install_steps_copy_the_example_from_the_directory_that_has_it(page: str) -> None:
    directory, copies = "", []
    for line in (_V4 / page).read_text(encoding="utf-8").splitlines():
        words = line.split("#")[0].split()
        if words[:2] == ["git", "clone"]:
            directory = ""
        elif words[:1] == ["cd"]:
            directory = f"{directory}/{words[1]}".lstrip("/")
        elif words == ["cp", ".env.example", ".env"]:
            copies.append(directory)

    assert copies, f"{page} no longer copies the example file"
    assert set(copies) == {"kubeintellect/v4"}


def test_every_suggested_postgres_container_is_published_on_loopback() -> None:
    sources = [
        *_V4.glob("docs/**/*.md"),
        *_V4.glob("scripts/*.sh"),
        *_V4.glob("packages/kubeintellect-server/app/**/*.py"),
    ]
    suggestions = [
        (f"{path.relative_to(_V4)}", published)
        for path in sources
        for published in re.findall(r"-p (\S+):5432\b", path.read_text(encoding="utf-8"))
    ]

    assert len(suggestions) >= 4
    assert [s for s in suggestions if not s[1].startswith("127.0.0.1:")] == []


def test_the_postgres_container_we_start_is_published_on_loopback(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    calls: list[list[str]] = []

    def run(command: list[str], **_: object) -> object:
        calls.append(command)
        return type("Done", (), {"returncode": 0, "stdout": "", "stderr": ""})()

    monkeypatch.setattr(cli.subprocess, "run", run)
    monkeypatch.setattr("time.sleep", lambda _: None)
    monkeypatch.setattr(cli, "_CONFIG_DIR", tmp_path)
    monkeypatch.setattr(cli, "_CONFIG_FILE", tmp_path / ".env")
    monkeypatch.setenv("POSTGRES_PASSWORD", "test-only")
    monkeypatch.setenv("POSTGRES_PORT", "6543")

    cli._start_postgres_container()

    assert calls[0][calls[0].index("-p") + 1] == "127.0.0.1:6543:5432"
