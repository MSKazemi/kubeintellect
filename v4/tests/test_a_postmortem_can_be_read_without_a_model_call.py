"""Opening a page must not spend tokens.

With POSTMORTEM_LLM_NARRATIVE on, reading a postmortem calls a model. A screen that shows an
investigation's stored conclusion needs the deterministic fields only.
"""

from unittest.mock import AsyncMock

import pytest
from app.core.config import settings
from app.db import flight_recorder
from app.digest import postmortem
from app.main import app
from fastapi.testclient import TestClient


@pytest.fixture()
def recorded(monkeypatch):
    row = {
        "seq": 0,
        "kind": "tool_call",
        "payload": {"command": "kubectl get pods"},
        "created_at": 1.0,
    }
    monkeypatch.setattr(flight_recorder, "fetch_episode", AsyncMock(return_value=[row]))
    monkeypatch.setattr(
        flight_recorder,
        "verify_episode",
        AsyncMock(return_value=flight_recorder.ChainVerdict(True, True)),
    )
    monkeypatch.setattr(settings, "POSTMORTEM_LLM_NARRATIVE", True)
    model = AsyncMock(return_value=None)
    monkeypatch.setattr(postmortem, "synthesize_narrative", model)
    return model


@pytest.mark.asyncio
async def test_narrative_false_never_reaches_the_model(recorded):
    pm = await postmortem.build_postmortem("s1", narrative=False)
    recorded.assert_not_awaited()
    assert pm["narrative"] is None and pm["timeline"]


def test_the_route_passes_the_choice_through(recorded):
    r = TestClient(app).get("/v1/episodes/s1/postmortem?narrative=false")
    assert r.status_code == 200
    recorded.assert_not_awaited()


@pytest.mark.asyncio
async def test_the_default_is_unchanged(recorded):
    await postmortem.build_postmortem("s1")
    recorded.assert_awaited_once()
