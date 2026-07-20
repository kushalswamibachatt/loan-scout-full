"""user-created Kafka consumer — record processing + ack-to-skip semantics."""

import types
from unittest.mock import AsyncMock

import pytest

from app.services.consumers import user_created_consumer as uc


def _msg(value: bytes | None, offset=0):
    return types.SimpleNamespace(
        value=value, headers=(), topic="bachatt_user_created",
        partition=0, offset=offset, key=None,
    )


@pytest.mark.asyncio
async def test_valid_event_onboards_and_commits(monkeypatch):
    onboard = AsyncMock(return_value="onboarded")
    monkeypatch.setattr(uc, "_onboard", onboard)
    consumer = AsyncMock()

    await uc._process_record(consumer, _msg(b'{"userId": 1002, "mobile": "9990001002"}'))

    onboard.assert_awaited_once_with("9990001002", "1002")
    consumer.commit.assert_awaited_once()


@pytest.mark.asyncio
async def test_missing_fields_skips_but_commits(monkeypatch):
    onboard = AsyncMock()
    monkeypatch.setattr(uc, "_onboard", onboard)
    consumer = AsyncMock()

    await uc._process_record(consumer, _msg(b'{"userId": 1002}'))     # no mobile

    onboard.assert_not_awaited()
    consumer.commit.assert_awaited_once()                            # skipped, still acked


@pytest.mark.asyncio
async def test_onboard_failure_is_acked_to_skip(monkeypatch):
    # a poison event must be committed (skipped), never redelivered forever
    monkeypatch.setattr(uc, "_onboard", AsyncMock(side_effect=RuntimeError("boom")))
    consumer = AsyncMock()

    await uc._process_record(consumer, _msg(b'{"userId": 1, "mobile": "m"}'))

    consumer.commit.assert_awaited_once()


@pytest.mark.asyncio
async def test_start_is_noop_without_bootstrap_servers(monkeypatch):
    from app import config
    monkeypatch.setattr(config, "get_settings",
                        lambda: types.SimpleNamespace(kafka_bootstrap_servers=""))
    monkeypatch.setattr(uc, "get_settings",
                        lambda: types.SimpleNamespace(kafka_bootstrap_servers=""))
    uc._tasks.clear()
    await uc.start_user_created_consumer()
    assert uc._tasks == []
