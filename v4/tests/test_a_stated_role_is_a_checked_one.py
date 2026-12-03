"""A page that states its own permissions has to have asked.

`deploy/huggingface-space/app.py` printed, in fixed HTML, *"This demo key holds the
`readonly` role, so a write is refused by RBAC before it runs"*. Nothing read the key's
actual role. `KI_API_KEY` is an environment variable, the `ki-op-`/`ki-ro-` prefix is a
naming convention rather than a grant, and an unrecognised key is `readonly` while a
deployment with no keys configured makes every caller `admin` — so the sentence was true
only for the one deployment it was written for.

It cost a real take: the first chat-UI recording (2026-08-28, `scripts/demo/chat-ui/`) was
made with an operator key, and the page asserted `readonly` underneath an agent that would
have executed the write. Cropping the frame was available and wrong.

The fix is the missing question, not better wording: the server grew `GET /v1/auth/whoami`,
which reports the caller's own role and no one else's. The Space page that asked it was removed
on 2026-12-03, when the Space became a replay that holds no key
(`test_the_space_needs_no_server.py`); what is pinned here is the server's answer, which any
client that states its permissions still has to ask for.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.core import config
from app.main import app


# ── the server side: /v1/auth/whoami ─────────────────────────────────────────


@pytest.fixture
def keyed(monkeypatch):
    """A server with one key of each role configured."""
    monkeypatch.setattr(config.settings, "KUBEINTELLECT_SUPERADMIN_KEYS", "ki-sa-test", raising=False)
    monkeypatch.setattr(config.settings, "KUBEINTELLECT_ADMIN_KEYS", "ki-admin-test", raising=False)
    monkeypatch.setattr(config.settings, "KUBEINTELLECT_OPERATOR_KEYS", "ki-op-test", raising=False)
    monkeypatch.setattr(config.settings, "KUBEINTELLECT_READONLY_KEYS", "ki-ro-test", raising=False)
    return TestClient(app)


@pytest.mark.parametrize(
    "key,role",
    [
        ("ki-sa-test", "superadmin"),
        ("ki-admin-test", "admin"),
        ("ki-op-test", "operator"),
        ("ki-ro-test", "readonly"),
    ],
)
def test_whoami_reports_the_callers_own_role(keyed, key, role):
    response = keyed.get("/v1/auth/whoami", headers={"Authorization": f"Bearer {key}"})
    assert response.status_code == 200
    assert response.json() == {"role": role}


def test_whoami_is_not_a_way_to_probe_without_a_key(keyed):
    """It sits on the authenticated router, so an absent key never reaches the handler."""
    assert keyed.get("/v1/auth/whoami").status_code == 401
    assert keyed.get(
        "/v1/auth/whoami", headers={"Authorization": "Bearer ki-not-a-key"}
    ).status_code in (401, 403)
