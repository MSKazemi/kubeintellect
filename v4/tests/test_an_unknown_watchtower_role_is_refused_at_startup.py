"""`WATCHTOWER_ROLE` is one of the four API-key roles, or the server does not start.

The tools restrict `readonly` and `operator` by exact name, so a misspelled role was not a
narrower one: it ran with `admin`'s ceiling.
"""
from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.core.config import Settings


def _load() -> Settings:
    return Settings(_env_file=None)


@pytest.mark.parametrize("role", ["superadmin", "admin", "operator", "readonly"])
def test_each_api_key_role_is_accepted(monkeypatch, role):
    monkeypatch.setenv("WATCHTOWER_ROLE", role)
    assert _load().WATCHTOWER_ROLE == role


def test_the_default_is_operator(monkeypatch):
    monkeypatch.delenv("WATCHTOWER_ROLE", raising=False)
    assert _load().WATCHTOWER_ROLE == "operator"


@pytest.mark.parametrize(
    "role", ["operater", "read-only", "read_only", "Operator", "READONLY", "viewer", "", " "]
)
def test_any_other_value_is_refused_and_the_setting_is_named(monkeypatch, role):
    monkeypatch.setenv("WATCHTOWER_ROLE", role)
    with pytest.raises(ValidationError, match="WATCHTOWER_ROLE"):
        _load()
