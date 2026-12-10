"""Rows a read-only turn saved before 2.10.3 must stay unread, also where their text was copied or reshaped.

Runs on a real Postgres with the shipped schema; skips without docker.
"""
from __future__ import annotations

import asyncio
from unittest import mock

import asyncpg

from app.core.config import settings
from app.db import memory_store
from app.memory import episodes, pass_health, service, summaries
from app.utils.redact import redact_secrets
from tests.test_a_read_only_turn_writes_no_shared_memory import dsn  # noqa: F401  (module fixture)


def _with_pool(dsn, monkeypatch, work):
    async def run():
        pool = await asyncpg.create_pool(dsn, min_size=1, max_size=2)
        monkeypatch.setattr(service, "_pool", pool)
        try:
            return await work(pool)
        finally:
            await pool.close()

    return asyncio.run(run())


def test_a_theme_that_no_longer_has_a_group_is_dropped(dsn, monkeypatch):  # noqa: F811
    monkeypatch.setattr(settings, "MEMORY_SUMMARY_TREE", True)
    monkeypatch.setattr(settings, "MEMORY_SUMMARY_MIN_CLUSTER", 2)

    async def work(pool):
        for theme, role in (("kept", "operator"), ("gone", "readonly")):
            for _ in range(2):
                await pool.execute(
                    "INSERT INTO episodes (cluster_id, summary, root_cause, trigger_kind, created_by_role, "
                    "playbooks) VALUES ('themes', 's', $2, 'user_query', $1, ARRAY[$2])", role, theme)
            # what the previous version built from them
            await pool.execute(
                "INSERT INTO memory_summaries (cluster_id, level, theme_key, summary) "
                "VALUES ('themes', 1, $1, $1)", theme)
        await summaries.build_summary_tree()
        return await pool.fetch("SELECT theme_key FROM memory_summaries WHERE cluster_id = 'themes'")

    assert [r["theme_key"] for r in _with_pool(dsn, monkeypatch, work)] == ["kept"]


def test_a_failed_drop_does_not_stop_the_rebuild(monkeypatch):
    monkeypatch.setattr(settings, "MEMORY_SUMMARY_TREE", True)
    group = {"cluster_id": "c", "theme_key": "t", "n": 3, "n_verified": 0, "last_ep": None,
             "outcomes": None, "recent_rcs": None}
    pool = mock.Mock()
    pool.fetch = mock.AsyncMock(side_effect=[[], [group], RuntimeError("no delete")])
    pool.fetchrow = mock.AsyncMock(return_value={"id": "s"})
    monkeypatch.setattr(service, "_pool", pool)
    pass_health.drain()

    assert asyncio.run(summaries.build_summary_tree()) == 1
    assert pool.fetch.await_args_list[-1].args == (summaries._SQL_DROP_ORPHANS, ["c"], ["t"])
    assert [name for name, _ in pass_health.drain()] == ["summaries_built"]


def _past_reports(pool, user):
    async def run():
        async with pool.acquire() as conn:
            return "".join(await memory_store._load_past_rca(conn, user))

    return run()


async def _report(pool, user, session, root, role):
    await pool.execute(
        "INSERT INTO rca_outcomes (session_id, user_id, root_cause, confidence, recommended_fix, cluster_id, "
        "created_by_role) VALUES ($1, $2, $3, 0.9, 'f', 'unknown', $4)", session, user, root, role)


def test_a_read_only_report_without_an_episode_is_not_read(dsn, monkeypatch):  # noqa: F811
    async def work(pool):
        await _report(pool, "no-episode", "chat-1", "written by a read-only key", "readonly")
        await _report(pool, "no-episode", "chat-2", "written by an operator", "operator")
        await _report(pool, "no-episode", "auto-1", "written by the watchtower", "readonly")
        await pool.execute(
            "INSERT INTO episodes (cluster_id, summary, root_cause, trigger_kind, created_by_role, request_id) "
            "VALUES ('c', 's', 'written by the watchtower', 'detector', 'readonly', 'auto-1')")
        return await _past_reports(pool, "no-episode")

    block = _with_pool(dsn, monkeypatch, work)

    assert "written by a read-only key" not in block
    assert "written by an operator" in block
    assert "written by the watchtower" in block


def test_a_report_whose_episode_text_was_redacted_is_not_read(dsn, monkeypatch):  # noqa: F811
    raw = "pod payments-gateway-service-7d9f8b6c5d-x2x4z cannot reach http://db.internal:5432"
    stored = redact_secrets(raw, max_chars=500)
    assert stored != raw  # otherwise the text match already covers it and this tests nothing

    async def work(pool):
        # as the previous version wrote a read-only report: no role on the report, redacted text on the episode
        await _report(pool, "redacted", "chat-ro", raw, None)
        await pool.execute(
            "INSERT INTO episodes (cluster_id, summary, root_cause, trigger_kind, created_by_role, request_id) "
            "VALUES ('redacted', $1, $1, 'user_query', 'readonly', 'chat-ro')", stored)
        await pool.execute(
            "INSERT INTO episodes (cluster_id, summary, root_cause, trigger_kind, started_at) "
            "SELECT 'redacted', root_cause, root_cause, 'backfill', created_at FROM rca_outcomes "
            "WHERE user_id = 'redacted'")
        await _report(pool, "redacted", "chat-op", "an operator's own report", None)
        recalled = await pool.fetch(episodes._SQL_RECALL_TRGM, raw, "redacted", 20)
        return recalled, await _past_reports(pool, "redacted")

    recalled, block = _with_pool(dsn, monkeypatch, work)

    assert recalled == []
    assert "payments-gateway" not in block
    assert "an operator's own report" in block


def test_a_read_only_row_does_not_make_a_new_write_look_redundant(dsn, monkeypatch):  # noqa: F811
    async def work(pool):
        await pool.execute(
            "INSERT INTO episodes (cluster_id, summary, trigger_kind, created_by_role) "
            "VALUES ('novelty', 'the image tag is wrong', 'user_query', 'readonly')")
        monkeypatch.setattr(episodes, "_pool", pool)
        return await episodes._surprise_novelty("novelty", "the image tag is wrong")

    assert _with_pool(dsn, monkeypatch, work) == 1.0
