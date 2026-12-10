"""A leader must prove it still holds the lock, not merely that its connection answers.

`_still_held()` used to run `SELECT 1`. A session-level advisory lock can be gone while the client
connection still answers (a pooler replacing the server backend behind it, `pg_advisory_unlock_all`
from `DISCARD ALL`), and a peer then acquires the lock: two leaders, both running the watchtower.
A server that stops answering at all was worse — the check simply never returned.

No Postgres required: the fake keeps the one piece of server state that matters, whether this
session holds the lock.
"""
from __future__ import annotations

import asyncio

import pytest

from app.core.leader import LeaderElection


class LockConn:
    """asyncpg-connection stand-in that tracks whether this session holds the lock."""

    def __init__(self) -> None:
        self.free = True  # can the lock be taken?
        self.held = False  # does this session hold it?
        self.hang: set[str] = set()  # "acquire", "check", "unlock", "close"
        self.check_answer: object = ...  # override what the held-check returns
        self.events: list[str] = []

    async def _maybe_hang(self, what: str) -> None:
        if what in self.hang:
            await asyncio.Event().wait()

    async def fetchval(self, sql: str, *args):
        if "pg_try_advisory_lock" in sql:
            await self._maybe_hang("acquire")
            self.held = self.free
            return self.held
        await self._maybe_hang("check")
        if "pg_locks" in sql:
            assert "pg_backend_pid()" in sql, "the check must be about THIS session's lock"
            return self.held if self.check_answer is ... else self.check_answer
        return 1  # the connection itself is perfectly healthy

    async def execute(self, sql: str, *args):
        await self._maybe_hang("unlock")

    async def close(self):
        await self._maybe_hang("close")
        self.events.append("close")

    def terminate(self):
        self.events.append("terminate")


def _election(conn: LockConn) -> LeaderElection:
    async def on_acquire():
        conn.events.append("start")

    async def on_lose():
        conn.events.append("stop")

    el = LeaderElection(
        "postgresql://fake/db", poll_seconds=0.01, on_acquire=on_acquire, on_lose=on_lose
    )

    async def connect():
        return conn

    el._connect = connect  # type: ignore[method-assign]
    el._check_timeout = 0.05
    return el


async def _until(predicate, seconds: float = 2.0) -> bool:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + seconds
    while not predicate() and loop.time() < deadline:
        await asyncio.sleep(0.01)
    return bool(predicate())


async def _stop(el: LeaderElection) -> None:
    await asyncio.wait_for(el.stop(), timeout=2.0)


@pytest.mark.asyncio
async def test_a_lock_lost_on_a_live_connection_stops_the_workers():
    conn = LockConn()
    el = _election(conn)
    await el.start()
    try:
        assert el.is_leader is True
        conn.held, conn.free = False, False  # a peer has it now
        assert await _until(lambda: "stop" in conn.events), "still acting on a lock it lost"
        assert el.is_leader is False
    finally:
        await _stop(el)


@pytest.mark.asyncio
async def test_a_leader_that_still_holds_the_lock_stays_leader():
    conn = LockConn()
    el = _election(conn)
    await el.start()
    try:
        await asyncio.sleep(0.1)  # several polls
        assert el.is_leader is True
        assert conn.events == ["start"]
    finally:
        await _stop(el)


@pytest.mark.asyncio
@pytest.mark.parametrize("answer", [None, False, 1])
async def test_anything_but_a_confirmed_yes_means_not_leader(answer):
    conn = LockConn()
    el = _election(conn)
    await el.start()
    try:
        conn.check_answer, conn.free = answer, False
        assert await _until(lambda: not el.is_leader)
    finally:
        await _stop(el)


@pytest.mark.asyncio
async def test_a_check_that_never_answers_stands_the_leader_down():
    conn = LockConn()
    el = _election(conn)
    await el.start()
    try:
        conn.hang, conn.free = {"check", "close"}, False
        assert await _until(lambda: "stop" in conn.events), "a silent server left us leading"
        assert el.is_leader is False
    finally:
        await _stop(el)


@pytest.mark.asyncio
async def test_workers_stop_before_the_connection_is_given_up():
    """The check can fail while the lock is still held (a slow server). Closing first would let a
    peer take the lock while this replica's workers are still running."""
    conn = LockConn()
    el = _election(conn)
    await el.start()
    try:
        conn.check_answer, conn.free = False, False
        assert await _until(lambda: "close" in conn.events)
        assert conn.events[:3] == ["start", "stop", "close"]
    finally:
        await _stop(el)


@pytest.mark.asyncio
async def test_a_hung_acquisition_does_not_freeze_the_standby_forever():
    conn = LockConn()
    conn.hang = {"acquire", "close"}
    el = _election(conn)
    await asyncio.wait_for(el.start(), timeout=2.0)
    try:
        assert el.is_leader is False
        assert "terminate" in conn.events, "a close that hangs must not be waited on forever"
        conn.hang = set()
        assert await _until(lambda: el.is_leader), "the standby never tried again"
    finally:
        await _stop(el)


@pytest.mark.asyncio
async def test_shutdown_does_not_hang_on_a_silent_server():
    conn = LockConn()
    el = _election(conn)
    await el.start()
    conn.hang = {"check", "unlock", "close"}
    await _stop(el)
    assert el.is_leader is False
    assert "terminate" in conn.events
