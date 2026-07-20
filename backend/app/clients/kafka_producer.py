"""Kafka producer wrapper."""

from __future__ import annotations

import json
import logging
from typing import Any

from aiokafka import AIOKafkaProducer

from app.config import get_settings

logger = logging.getLogger(__name__)

_producer: AIOKafkaProducer | None = None


async def init_kafka_producer() -> None:
    global _producer
    settings = get_settings()
    if not settings.kafka_enabled:
        logger.info("Kafka producer skipped — KAFKA_BOOTSTRAP_SERVERS not set")
        return

    _producer = AIOKafkaProducer(
        bootstrap_servers=settings.kafka_bootstrap_servers,
        client_id=settings.kafka_producer_client_id,
        value_serializer=lambda v: json.dumps(v).encode("utf-8"),
    )
    await _producer.start()
    logger.info("Kafka producer started")


async def close_kafka_producer() -> None:
    global _producer
    if _producer is not None:
        await _producer.stop()
        _producer = None
        logger.info("Kafka producer stopped")


def check_health() -> dict[str, object]:
    """Return ok / error / skipped for readiness probes."""
    settings = get_settings()
    if not settings.kafka_enabled:
        return {
            "status": "skipped",
            "healthy": True,
            "reason": "KAFKA_BOOTSTRAP_SERVERS not set",
        }
    if _producer is None:
        return {
            "status": "error",
            "healthy": False,
            "reason": "producer_not_initialised",
        }
    return {
        "status": "ok",
        "healthy": True,
        "client_id": settings.kafka_producer_client_id,
    }


async def publish(topic: str, payload: dict[str, Any], key: str | None = None) -> None:
    if _producer is None:
        raise RuntimeError("Kafka producer not initialised")
    await _producer.send_and_wait(
        topic,
        value=payload,
        key=key.encode("utf-8") if key else None,
    )
    logger.info("Kafka message published", extra={"topic": topic, "key": key})
