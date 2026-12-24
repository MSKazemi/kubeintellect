"""Consolidation is a singleton: with several replicas, only the leader runs it.

`app/core/leader.py` names it with the sensorium and the watchtower, but the memory service started both the startup
pass and the schedule on every replica, so two of them wrote the same episodes, promotions and re-checks.
"""
from __future__ import annotations

import asyncio
from unittest import mock

import pytest

from app.core import leader
from app.memory import consolidation, service


class _Election:
    is_leader = False


class _Pool:
    async def close(self) -> None:
        return None


@pytest.fixture
def passes(monkeypatch):
    """A live hierarchy whose consolidation passes are only counted; yields their `startup` flags."""
    seen: list[bool] = []

    async def run_once(startup: bool = False) -> dict:
        seen.append(startup)
        return {}

    monkeypatch.setattr(consolidation, "run_consolidation_once", run_once)
    monkeypatch.setattr(consolidation, "_INTERVAL_SECONDS", 0.01)
    monkeypatch.setattr(service.settings, "LEADER_ELECTION_POLL_SECONDS", 0.01)
    monkeypatch.setattr(service.settings, "MEMORY_SECURITY_HARDENING", False)
    monkeypatch.setattr(service.episodes, "init_episodes", lambda p: None)
    monkeypatch.setattr(service.kg, "init_kg", lambda p: None)
    monkeypatch.setattr(service.preferences, "init_preferences", lambda p: None)
    yield seen
    leader.gate_singletons_on(None)


@pytest.mark.asyncio
async def test_a_standby_never_consolidates_and_starts_when_it_leads(passes):
    election = _Election()
    leader.gate_singletons_on(election)
    service._activate(_Pool())
    try:
        await asyncio.sleep(0.1)
        assert passes == [], "a standby replica ran consolidation"

        election.is_leader = True
        await asyncio.sleep(0.1)
        assert passes.count(True) == 1, "the startup backfill runs once, when this replica first leads"
        assert False in passes

        election.is_leader = False
        await asyncio.sleep(0.05)
        before = len(passes)
        await asyncio.sleep(0.1)
        assert len(passes) == before, "a replica that stood down kept consolidating"
    finally:
        await service.close_memory()


@pytest.mark.asyncio
async def test_without_an_election_the_one_process_consolidates(passes):
    leader.gate_singletons_on(None)
    service._activate(_Pool())
    try:
        await asyncio.sleep(0.1)
        assert passes.count(True) == 1 and False in passes
    finally:
        await service.close_memory()


@pytest.mark.parametrize("enabled", [True, False])
@pytest.mark.asyncio
async def test_the_server_closes_the_gate_before_memory_starts(monkeypatch, enabled):
    """`init_memory` runs before the election starts; an open gate there is a standby running the startup pass."""
    from app import main

    allowed_at_memory_start: list[bool] = []

    class _Stop(Exception):
        pass

    async def init_memory():
        allowed_at_memory_start.append(leader.may_run_singletons())
        raise _Stop

    monkeypatch.setattr(main.settings, "LEADER_ELECTION_ENABLED", enabled)
    monkeypatch.setattr(main.settings, "DATABASE_URL", "postgresql://fake/db")
    monkeypatch.setattr(main.settings, "USE_SQLITE", False)
    leader.gate_singletons_on(None)
    try:
        with (
            mock.patch("app.agent.workflow.init_graph", mock.AsyncMock()),
            mock.patch("app.db.audit.init_audit_pool", mock.AsyncMock()),
            mock.patch("app.db.flight_recorder.init_recorder", mock.AsyncMock()),
            mock.patch("app.memory.service.init_memory", init_memory),
        ):
            with pytest.raises(_Stop):
                async with main.lifespan(None):
                    pass
    finally:
        leader.gate_singletons_on(None)
    assert allowed_at_memory_start == [not enabled]
