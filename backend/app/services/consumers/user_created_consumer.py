"""Kafka consumer for user-service's ``bachatt_user_created`` topic (no-source onboarding).

Ported from partner-recommender's ``user_created_consumer`` and adapted to loan-scout's
config/DB. user-service publishes one event per newly-created user (``userId``, ``mobile``,
…); each event onboards that user onto the no-source stack via ``no_source_service.onboard``
— idempotent, and it skips anyone who already has a cascade, so it never clobbers a bureau
build. A non-onboarded user therefore has recommendations ready the moment they land (Flow B,
write-time); the GET-time response-only fallback remains the safety net for stragglers.

Robustness mirrors the source: ``KAFKA_USER_CREATED_CONCURRENCY`` independent workers per pod
(each its own AIOKafkaConsumer in one group), manual offset commit, and ack-to-skip on failure
(a bad event is logged and committed, not redelivered). Runs as background asyncio tasks from
the FastAPI lifespan; requires ``KAFKA_BOOTSTRAP_SERVERS``.
"""

from __future__ import annotations

import asyncio
import json
import logging

from aiokafka import AIOKafkaConsumer

from app.clients.database import acquire_connection
from app.config import get_settings
from app.repositories.recommendation_repository import RecommendationRepository
from app.services import no_source_service

logger = logging.getLogger(__name__)

_tasks: list[asyncio.Task] = []


def _request_id(msg) -> str:
    """x-request-id header if present, else a fallback derived from the offset."""
    for key, value in (msg.headers or ()):
        if key == "x-request-id" and value:
            return value.decode("utf-8") if isinstance(value, (bytes, bytearray)) else str(value)
    return f"W-{msg.offset}"


def _parse_event(raw) -> dict | None:
    if raw is None:
        return None
    text = raw.decode("utf-8") if isinstance(raw, (bytes, bytearray)) else raw
    return json.loads(text)


async def _onboard(mobile: str, user_id: str) -> str:
    async with acquire_connection(purpose="user_created_consumer") as conn:
        return await no_source_service.onboard(
            RecommendationRepository(conn), mobile, user_id=user_id)


async def _process_record(consumer: AIOKafkaConsumer, msg) -> None:
    """Parse one event and onboard the user. Always commits at the end — on failure it
    logs and skips (ack-to-skip) rather than redelivering a poison message."""
    request_id = _request_id(msg)
    logger.info("Kafka consumed user-created event",
                extra={"request_id": request_id, "topic": msg.topic,
                       "partition": msg.partition, "offset": msg.offset})
    try:
        event = _parse_event(msg.value) or {}
        user_id, mobile = event.get("userId"), event.get("mobile")
        if user_id is None or not mobile:
            logger.warning("user-created: missing userId/mobile — skipping",
                           extra={"request_id": request_id, "event": event})
        else:
            status = await _onboard(str(mobile), str(user_id))
            logger.info("user-created: onboarded",
                        extra={"request_id": request_id, "user_id": user_id,
                               "mobile": mobile, "status": status})
        await consumer.commit()
    except Exception as exc:  # noqa: BLE001 — ack-to-skip, never redeliver a poison message
        logger.error("FATAL: failed to process user-created event, acknowledging to skip",
                     extra={"request_id": request_id, "error": str(exc),
                            "partition": msg.partition, "offset": msg.offset}, exc_info=True)
        await consumer.commit()


async def _run(worker_id: int) -> None:
    """One consumer worker: its own AIOKafkaConsumer, serial per-partition processing."""
    settings = get_settings()
    consumer = AIOKafkaConsumer(
        settings.kafka_user_created_topic,
        bootstrap_servers=settings.kafka_bootstrap_servers,
        group_id=settings.kafka_user_created_group,
        enable_auto_commit=False,
        auto_offset_reset="earliest",
    )
    await consumer.start()
    logger.info("user-created consumer worker started",
                extra={"worker": worker_id, "topic": settings.kafka_user_created_topic,
                       "group": settings.kafka_user_created_group})
    try:
        async for msg in consumer:
            await _process_record(consumer, msg)
    finally:
        await consumer.stop()
        logger.info("user-created consumer worker stopped", extra={"worker": worker_id})


async def start_user_created_consumer() -> None:
    """Start ``KAFKA_USER_CREATED_CONCURRENCY`` workers. No-op without KAFKA_BOOTSTRAP_SERVERS."""
    settings = get_settings()
    if not settings.kafka_bootstrap_servers:
        logger.warning("user-created consumer: not started — KAFKA_BOOTSTRAP_SERVERS not set")
        return
    for i in range(max(1, settings.kafka_user_created_concurrency)):
        _tasks.append(asyncio.create_task(_run(i), name=f"user-created-consumer-{i}"))
    logger.info("user-created consumers started", extra={"workers": len(_tasks)})


async def stop_user_created_consumer() -> None:
    """Cancel all consumer workers and wait for clean shutdown."""
    if not _tasks:
        return
    for task in _tasks:
        task.cancel()
    for task in _tasks:
        try:
            await task
        except asyncio.CancelledError:
            pass
    _tasks.clear()
