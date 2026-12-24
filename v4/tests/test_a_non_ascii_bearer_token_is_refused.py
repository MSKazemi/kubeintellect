"""A non-ASCII bearer token is a wrong key (401), not a server error."""
from __future__ import annotations

import pytest
from app.api.v1.auth import get_user_role
from app.core.config import settings
from fastapi import HTTPException, Request


def _request(token: str) -> Request:
    # Starlette decodes header bytes as latin-1, so this is what a client can deliver.
    header = f"Bearer {token}".encode("latin-1")
    return Request({
        "type": "http", "method": "GET", "path": "/v1/findings",
        "headers": [(b"authorization", header)],
    })


@pytest.fixture
def keys(monkeypatch):
    monkeypatch.setattr(settings, "KUBEINTELLECT_ADMIN_KEYS", "synthetic-admin-key")
    monkeypatch.setattr(settings, "KUBEINTELLECT_OPERATOR_KEYS", "")
    monkeypatch.setattr(settings, "DEMO_KEY_HMAC_SECRET", "synthetic-hmac-secret")
    monkeypatch.setattr(settings, "AUTH_BACKEND", "hmac")


@pytest.mark.parametrize("token", [
    "synthetic-admin-ké",
    "\xff\xfe",
    "ki-ro-cGF5bG9hZA.é",
])
def test_it_is_an_ordinary_401(keys, token: str) -> None:
    with pytest.raises(HTTPException) as caught:
        get_user_role(_request(token))
    assert caught.value.status_code == 401


def test_a_correct_key_still_matches(keys) -> None:
    assert get_user_role(_request("synthetic-admin-key")) == "admin"
