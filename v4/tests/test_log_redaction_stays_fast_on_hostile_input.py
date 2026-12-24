"""Log redaction runs on text a caller or a model wrote, so it must not slow down on any of it.

Two patterns took seconds on a few thousand repeated characters, on the request path.
"""

from __future__ import annotations

import time

import pytest
from app.utils.redact import redact_command, redact_secrets

HOSTILE = {
    "dashes": "--" * 10_000,
    "flag words": "--" + "-token" * 3_300,
    "secret words": "token" * 4_000,
    "url colons": "://" + ":" * 20_000,
    "schemes": "://!" * 5_000,
    "spaces after a name": "password" + " " * 20_000,
}


@pytest.mark.parametrize("text", HOSTILE.values(), ids=HOSTILE.keys())
@pytest.mark.parametrize("redact", [redact_command, redact_secrets])
def test_hostile_input_is_redacted_quickly(redact, text):
    started = time.perf_counter()
    redact(text)
    assert time.perf_counter() - started < 0.5


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        ("x --verbose --token=abc123 -n demo", "x --verbose --token=<redacted> -n demo"),
        ("x --from-literal password=hunter2", "x --from-literal <redacted>"),
        ("x --client-key 'a b' --namespace demo", "x --client-key <redacted> --namespace demo"),
        ("env DB_PASSWORD=hunter2,A=1", "env DB_PASSWORD=<redacted>,A=1"),
        ('{"api-key": "k1", "n": 1}', '{"api-key": <redacted>, "n": 1}'),
        ("get postgres://u:p@db:5432/x", "get postgres://<redacted>@db:5432/x"),
        ("describe secret token-reader", "describe secret token-reader"),
    ],
)
def test_the_same_values_are_still_removed(command, expected):
    assert redact_command(command) == expected
