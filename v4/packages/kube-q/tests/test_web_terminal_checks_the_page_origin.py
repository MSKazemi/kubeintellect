"""The web terminal runs `kq` with the operator's API key, so a foreign web page must not reach it.

Browsers let any page open a WebSocket to any address. Without `PTY_AUTH_TOKEN` the only thing
telling the terminal's own page apart from another site is the `Origin` header.
"""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

_PACKAGE = Path(__file__).resolve().parents[1]
_WEB = _PACKAGE / "web"


def _allowed(headers: dict[str, str], options: dict[str, object] | None = None) -> bool:
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed")
    script = (
        f"import {{ originAllowed }} from {json.dumps((_WEB / 'pty-origin.mjs').as_uri())};\n"
        f"console.log(originAllowed({json.dumps(headers)}, {json.dumps(options or {})}));\n"
    )
    out = subprocess.run(
        [node, "--input-type=module", "-e", script],
        capture_output=True, text=True, encoding="utf-8", timeout=60, check=True,
    ).stdout.strip()
    assert out in {"true", "false"}, out
    return out == "true"


@pytest.mark.parametrize(
    ("headers", "options"),
    [
        ({"host": "localhost:3000"}, None),
        ({"host": "localhost:3000", "origin": "http://localhost:3000"}, None),
        ({"host": "kq.example.com", "origin": "https://kq.example.com"}, None),
        ({"host": "kq.example.com:443", "origin": "https://kq.example.com"}, None),
        ({"host": "127.0.0.1:3000", "x-forwarded-host": "kq.example.com",
          "origin": "https://kq.example.com"}, None),
        ({"host": "127.0.0.1:3000", "origin": "https://kq.example.com"},
         {"allowed": ["https://kq.example.com"]}),
        ({"host": "127.0.0.1:3000", "origin": "https://kq.example.com"}, {"token": "t"}),
        ({"host": "localhost:3001", "origin": "http://localhost:3000"}, {"ignorePort": True}),
    ],
)
def test_the_terminals_own_page_may_connect(headers, options) -> None:
    assert _allowed(headers, options)


@pytest.mark.parametrize(
    ("headers", "options"),
    [
        ({"host": "localhost:3000", "origin": "https://other.example"}, None),
        ({"host": "localhost:3000", "origin": "http://localhost:8080"}, None),
        ({"host": "localhost:3000", "origin": "null"}, None),
        ({"origin": "https://other.example"}, None),
        ({"host": "localhost:3001", "origin": "https://other.example"}, {"ignorePort": True}),
    ],
)
def test_another_page_may_not_connect_without_a_token(headers, options) -> None:
    assert not _allowed(headers, options)


@pytest.mark.parametrize("server", ["server.mjs", "pty-server.mjs"])
def test_both_servers_check_the_origin(server: str) -> None:
    assert "originAllowed(req.headers" in (_WEB / server).read_text(encoding="utf-8")


def test_the_image_ships_the_check() -> None:
    dockerfile = (_PACKAGE / "Dockerfile").read_text(encoding="utf-8")
    assert "/build/web/pty-origin.mjs pty-origin.mjs" in dockerfile
