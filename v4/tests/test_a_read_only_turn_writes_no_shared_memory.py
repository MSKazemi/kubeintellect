"""Memory is read back into other people's prompts, so a read-only turn must not write it.

Episodes are recalled for anyone on the cluster, and a root-cause report is stored under the `user`
name the caller chose. Both were written whatever the caller's role, so a `readonly` key could put
text in front of the model on an operator's next turn.
"""
from __future__ import annotations

import asyncio
import json
import socket
import subprocess
import time
import uuid
from pathlib import Path
from unittest import mock

import asyncpg
import pytest
from langchain_core.messages import AIMessage, HumanMessage

from app.agent.nodes import coordinator
from app.agent.state import AgentFinding
from app.core.config import settings
from app.cortex import graph as cortex
from app.db import memory_store
from app.memory import episodes, preferences, promotion, summaries

REPORT = {"root_cause": "x", "confidence": 0.95, "supporting_evidence": [], "reasoning": "r",
          "recommended_fix": "f"}

# (role, trigger_source, does the turn write memory)
CALLERS = [
    ("superadmin", None, True),
    ("admin", None, True),
    ("operator", None, True),
    ("readonly", None, False),
    ("a-role-nobody-has-heard-of", None, False),
    (None, None, False),
    ("readonly", "detector", True),  # the watchtower, whatever role it is configured with
]


def _state(role, trigger, **over):
    state = {"session_id": "s", "user_id": "u", "user_role": role, "trigger_source": trigger,
             "cluster_id": "c1", "messages": [HumanMessage(content="why is shop broken?")]}
    state.update(over)
    return state


@pytest.fixture
def writers(monkeypatch):
    monkeypatch.setattr(settings, "USE_SQLITE", False)
    monkeypatch.setattr(settings, "REFLEXION_ENABLED", True)
    with mock.patch.object(memory_store, "record_rca_outcome", mock.AsyncMock()) as outcome, \
            mock.patch.object(episodes, "write_episode", mock.AsyncMock()) as episode:
        yield outcome, episode


@pytest.mark.parametrize("role,trigger,writes", CALLERS)
def test_a_root_cause_report(writers, role, trigger, writes):
    outcome, episode = writers
    llm = mock.Mock()
    llm.ainvoke = mock.AsyncMock(return_value=AIMessage(content=json.dumps(REPORT)))
    finding = AgentFinding(domain="pod", signals=[], hypothesis="h", confidence=0.9, evidence=[])

    async def run():
        with mock.patch.object(coordinator, "get_coordinator_llm", lambda: llm):
            return await coordinator._synthesize(_state(role, trigger, findings=[finding]))

    result = asyncio.run(run())

    assert "**Root Cause**: x" in result["messages"][-1].content  # the caller still gets the report
    assert (outcome.call_count, episode.call_count) == ((1, 1) if writes else (0, 0))
    if writes:
        assert outcome.call_args.kwargs["created_by_role"] == role


@pytest.mark.parametrize("role,trigger,writes", CALLERS)
def test_a_cortex_investigation(writers, role, trigger, writes):
    _, episode = writers
    state = _state(role, trigger, triage_mode="investigate", turn_start_index=0)
    state["messages"].append(AIMessage(content="the image tag is wrong"))

    async def run():
        await cortex.remember(state, {"configurable": {}})

    asyncio.run(run())

    assert episode.call_count == (1 if writes else 0)


@pytest.mark.parametrize("role,trigger,writes", CALLERS)
def test_a_fix_outcome(writers, role, trigger, writes):
    with mock.patch.object(coordinator, "_ran_mutation", return_value=(True, ["kubectl scale"])), \
            mock.patch.object(coordinator, "_verify_resolution", return_value=(True, "resolved")) as verify:

        async def run():
            coordinator._maybe_record_direct_outcome(_state(role, trigger), [])

        asyncio.run(run())

    assert verify.called is writes


# Rows written before this change are kept and never read back. That lives in SQL, so it is run on a
# real Postgres with the shipped schema; the tests skip without docker.
MINE = "shop is broken because of"
# (root_cause, trigger_kind, created_by_role, is it read back)
ROWS = [
    (f"{MINE} an operator", "user_query", "operator", True),
    (f"{MINE} nobody on record", "user_query", None, True),
    (f"{MINE} the detector", "detector", "readonly", True),
    (f"{MINE} an old backfill", "backfill", None, True),
    (f"{MINE} a read-only key", "user_query", "readonly", False),
    (f"{MINE} a read-only key", "backfill", None, False),  # the copy of that report carries no role
]
EXPECTED = sorted((root, kind) for root, kind, _, read in ROWS if read)


@pytest.fixture(scope="module")
def dsn():
    if subprocess.run(["docker", "info"], capture_output=True).returncode != 0:
        pytest.skip("docker is not available")
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = int(s.getsockname()[1])
    name = f"ki-ro-memory-{uuid.uuid4().hex[:8]}"
    subprocess.run(
        ["docker", "run", "-d", "--rm", "--name", name, "-e", "POSTGRES_PASSWORD=t", "-e", "POSTGRES_USER=t",
         "-e", "POSTGRES_DB=t", "-p", f"127.0.0.1:{port}:5432", "postgres:16-alpine"],
        check=True, capture_output=True)
    url = f"postgresql://t:t@127.0.0.1:{port}/t"
    try:
        asyncio.run(_load(url))
        yield url
    finally:
        subprocess.run(["docker", "stop", name], capture_output=True)


async def _load(url):
    deadline = time.time() + 90
    while True:  # the image starts a temporary server first, so wait for a connection that works
        try:
            conn = await asyncpg.connect(url)
            break
        except (OSError, asyncpg.PostgresError):
            if time.time() > deadline:
                raise
            await asyncio.sleep(0.5)
    schema = Path(memory_store.__file__).with_name("schema.sql")
    await conn.execute(schema.read_text(encoding="utf-8"))
    for root, kind, role, _ in ROWS:
        await conn.execute(
            "INSERT INTO episodes (cluster_id, namespace, summary, root_cause, trigger_kind, created_by_role) "
            "VALUES ('c', 'shop', $1, $1, $2, $3)", root, kind, role)
        if kind != "backfill":
            await conn.execute(
                "INSERT INTO rca_outcomes (session_id, user_id, root_cause, confidence, recommended_fix, "
                "cluster_id, created_by_role) VALUES ('s', 'u', $1, 0.9, 'f', 'unknown', NULL)", root)
    await conn.close()


def _query(dsn, sql, *args):
    async def run():
        conn = await asyncpg.connect(dsn)
        try:
            return await conn.fetch(sql, *args)
        finally:
            await conn.close()

    return asyncio.run(run())


@pytest.mark.parametrize("name,args", [
    ("_SQL_RECALL_TRGM", (MINE, "c", 20)),
    ("_SQL_RECALL_TRGM_IMP", (MINE, "c", 20)),
    ("_SQL_RECALL_HYBRID", (MINE, "c", 20, 60, 0.02)),
    ("_SQL_RECALL_HYBRID_IMP", (MINE, "c", 20, 60, 0.02)),
])
def test_recall_leaves_out_read_only_rows(dsn, name, args):
    rows = _query(dsn, getattr(episodes, name), *args)
    ids = [r["id"] for r in rows]
    found = _query(dsn, "SELECT root_cause, trigger_kind FROM episodes WHERE id = ANY($1::uuid[])", ids)

    assert sorted((r["root_cause"], r["trigger_kind"]) for r in found) == EXPECTED


def test_theme_summaries_leave_out_read_only_rows(dsn):
    rows = _query(dsn, summaries._SQL_THEME_GROUPS, 1)

    assert sum(r["n"] for r in rows) == len(EXPECTED)


def test_past_reports_leave_out_a_read_only_one(dsn):
    async def run():
        conn = await asyncpg.connect(dsn)
        try:
            return await memory_store._load_past_rca(conn, "u")
        finally:
            await conn.close()

    block = "".join(asyncio.run(run()))

    assert f"{MINE} an operator" in block
    assert f"{MINE} a read-only key" not in block


# A read-only turn's refused command still counted as a change that had been made, so it could be
# "verified" and become a failure pattern, a learned rule or an inferred preference. None of those
# tables records a role: the row is known by the read-only report it was made from.
FIXES = [
    # (pattern, fix text now stored, roles that reported it, is the pattern shown)
    ("playbook=A | ns=shop", "fix by an operator", [("operator", "fix by an operator")], True),
    ("playbook=B | ns=shop", "fix by a read-only key", [("readonly", "fix by a read-only key")], False),
    # a read-only report seeded it and an operator's newer text replaced it
    ("playbook=C | ns=shop", "newer operator fix",
     [("readonly", "older read-only fix"), ("operator", "newer operator fix")], True),
    # an operator seeded it and a read-only turn overwrote the text
    ("playbook=D | ns=shop", "read-only overwrite",
     [("operator", "original fix"), ("readonly", "read-only overwrite")], False),
    ("Unattended fix for E ended partial", "system text", [], True),
    # a pattern is named by the first 120 characters of the report's key
    ("playbook=F | ns=" + "f" * 150, "long read-only fix", [("readonly", "long read-only fix")], False),
]


@pytest.fixture(scope="module")
def planted(dsn):
    async def run():
        conn = await asyncpg.connect(dsn)
        try:
            for name, fix, reports, _ in FIXES:
                await conn.execute(
                    "INSERT INTO failure_patterns (pattern_name, description, recommended_fix, confidence, "
                    "occurrence_count, cluster_id) VALUES ($1, $1, $2, 0.9, 2, 'unknown')", name[:120], fix)
                for role, text in reports:
                    await conn.execute(
                        "INSERT INTO rca_outcomes (session_id, user_id, root_cause, confidence, recommended_fix, "
                        "cluster_id, namespace, created_by_role) VALUES ('s', 'reporter', $1, 0.9, $2, 'c', 'x', $3)",
                        name, text, role)
            for role, namespace in (("readonly", "planted"), ("operator", "genuine")):
                for _ in range(10):
                    await conn.execute(
                        "INSERT INTO rca_outcomes (session_id, user_id, root_cause, confidence, recommended_fix, "
                        "cluster_id, namespace, created_by_role) VALUES ('s', $1, 'r', 0.5, 'f', 'c', $2, $3)",
                        f"{role}-name", namespace, role)
                    await conn.execute(
                        "INSERT INTO episodes (cluster_id, summary, root_cause, trigger_kind, created_by_role, "
                        "verified, playbooks) VALUES ('p', 's', 'r', 'user_query', $1, TRUE, ARRAY[$2])",
                        role, namespace)
        finally:
            await conn.close()

    asyncio.run(run())
    return dsn


def test_failure_hints_leave_out_text_a_read_only_turn_wrote(planted):
    async def run():
        conn = await asyncpg.connect(planted)
        try:
            return await memory_store._load_failure_hints(conn)
        finally:
            await conn.close()

    block = "".join(asyncio.run(run()))

    assert [fix for _, fix, _, _ in FIXES if fix in block] == [fix for _, fix, _, shown in FIXES if shown]


def test_rules_are_not_learned_from_read_only_episodes(planted):
    rows = _query(planted, promotion._SQL_RECURRING_VERIFIED, 3)

    assert [r["ctx"] for r in rows if r["cluster_id"] == "p"] == ["genuine"]


def test_preferences_are_not_inferred_from_read_only_reports(planted, monkeypatch):
    stored = mock.AsyncMock(return_value=True)
    monkeypatch.setattr(preferences, "set_preference", stored)

    async def run():
        pool = await asyncpg.create_pool(planted, min_size=1, max_size=2)
        monkeypatch.setattr(preferences, "_pool", pool)
        try:
            await preferences.infer_from_behaviour()
        finally:
            await pool.close()

    asyncio.run(run())

    inferred = {call.args[0]: call.args[2] for call in stored.call_args_list}
    assert inferred["operator-name"] == "genuine"
    assert "readonly-name" not in inferred
