"""`/healthz` needs no key, so a failed connection must not quote what it was configured with."""
from __future__ import annotations

import pytest
from app.core.config import settings
from app.db import audit, flight_recorder
from app.memory import service
from app.utils.public_reason import log_reason, public_reason

PARSE_ERROR = "invalid literal for int() with base 10: 'synthetic-pw'"


def test_a_parse_error_keeps_only_its_class() -> None:
    exc = ValueError(PARSE_ERROR)
    for text in (public_reason(exc), log_reason(exc)):
        assert "synthetic-pw" not in text
        assert "ValueError" in text


def test_a_network_error_keeps_its_message() -> None:
    exc = OSError("Connect call failed ('10.0.0.5', 5432)")
    assert "10.0.0.5" in public_reason(exc)


def test_a_silent_os_error_is_still_named() -> None:
    assert "TimeoutError" in public_reason(TimeoutError())


def test_other_errors_stay_readable_in_the_log() -> None:
    assert log_reason(RuntimeError("relation does not exist")) == "relation does not exist"


@pytest.fixture
def dsn_that_does_not_parse(mocker):
    mocker.patch.object(settings, "USE_SQLITE", False)
    return mocker.AsyncMock(side_effect=ValueError(PARSE_ERROR))


async def test_the_audit_reason(mocker, dsn_that_does_not_parse) -> None:
    mocker.patch.object(audit.asyncpg, "create_pool", dsn_that_does_not_parse)
    saved = (audit._pool, audit._state, audit._reason, audit._last_attempt)
    try:
        await audit._open_pool()
        assert audit.audit_status()["state"] == "unavailable"
        assert "synthetic-pw" not in audit.audit_status()["reason"]
    finally:
        audit._pool, audit._state, audit._reason, audit._last_attempt = saved


async def test_the_memory_reason(mocker, dsn_that_does_not_parse) -> None:
    mocker.patch.object(service.asyncpg, "create_pool", dsn_that_does_not_parse)
    saved = (service._pool, service._state, service._reason)
    try:
        assert await service.init_memory_readonly() is False
        assert service.memory_status()["state"] == "unavailable"
        assert "synthetic-pw" not in service.memory_status()["reason"]
    finally:
        service._pool, service._state, service._reason = saved


async def test_the_recorder_reason(mocker, dsn_that_does_not_parse) -> None:
    mocker.patch.object(flight_recorder.asyncpg, "create_pool", dsn_that_does_not_parse)
    saved = (flight_recorder._pool, flight_recorder._state, flight_recorder._reason)
    try:
        assert await flight_recorder._try_connect() is False
        assert "synthetic-pw" not in flight_recorder.recorder_status()["reason"]
    finally:
        flight_recorder._pool, flight_recorder._state, flight_recorder._reason = saved
