"""
Logging setup — human-readable locally, JSON in non-local envs for log-based alerts.

Spring Boot analog:
  - SLF4J loggers per module        → logging.getLogger(__name__)
  - MDC request_id                  → logging_context + ContextInjectingFilter
  - logging.level.* overrides       → LOG_LEVEL_OVERRIDES
  - JSON logstash encoder (prod)      → JsonFormatter
"""

from __future__ import annotations

import json
import logging
import sys
from datetime import datetime, timezone
from logging import LogRecord
from typing import Any

from app.logging_context import context_as_dict
from app.logging_sanitize import sanitize_mapping, sanitize_text

_STANDARD_LOG_RECORD_KEYS = frozenset(LogRecord("", 0, "", 0, "", (), None).__dict__.keys())

_DEFAULT_NOISY_LOGGERS = (
    "uvicorn.access",
    "google.auth",
    "google.cloud",
    "google.api_core",
    "urllib3",
    "aiokafka",
    "httpx",
    "httpcore",
)


class ContextInjectingFilter(logging.Filter):
    """Inject MDC-style correlation fields onto every log record."""

    def filter(self, record: LogRecord) -> bool:
        for key, value in context_as_dict().items():
            setattr(record, key, value)
        if not hasattr(record, "request_id"):
            record.request_id = "-"
        return True


class JsonFormatter(logging.Formatter):
    """Emit one JSON object per log line — easy to parse in Grafana/Loki/Datadog."""

    def __init__(
        self,
        service_name: str,
        environment: str,
        *,
        include_caller: bool = False,
    ) -> None:
        super().__init__()
        self._service_name = service_name
        self._environment = environment
        self._include_caller = include_caller

    def format(self, record: LogRecord) -> str:
        message = sanitize_text(record.getMessage())
        payload: dict[str, Any] = {
            "timestamp": datetime.fromtimestamp(record.created, tz=timezone.utc).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": message,
            "service": self._service_name,
            "environment": self._environment,
            "request_id": getattr(record, "request_id", "-"),
        }

        correlation_source = getattr(record, "correlation_source", None)
        if correlation_source:
            payload["correlation_source"] = correlation_source

        if self._include_caller:
            payload["source"] = {
                "file": record.filename,
                "line": record.lineno,
                "function": record.funcName,
            }

        if record.exc_info:
            payload["exception"] = sanitize_text(self.formatException(record.exc_info))

        extras: dict[str, Any] = {}
        for key, value in record.__dict__.items():
            if key not in _STANDARD_LOG_RECORD_KEYS and key not in payload:
                extras[key] = value

        if extras:
            payload.update(sanitize_mapping(extras))

        return json.dumps(payload, default=str)


class LocalFormatter(logging.Formatter):
    """Developer-friendly single-line logs with logger origin and request id."""

    def __init__(self) -> None:
        super().__init__(
            fmt="%(asctime)s %(levelname)s [%(name)s] [req=%(request_id)s] %(message)s",
            datefmt="%Y-%m-%d %H:%M:%S",
        )

    def format(self, record: LogRecord) -> str:
        record.message = sanitize_text(record.getMessage())
        if not hasattr(record, "request_id"):
            record.request_id = "-"
        return super().format(record)


def apply_logger_level_overrides(overrides: dict[str, str]) -> None:
    for logger_name, level_name in overrides.items():
        level = getattr(logging, level_name.upper(), None)
        if level is None:
            continue
        logging.getLogger(logger_name).setLevel(level)


def configure_noisy_loggers(overrides: dict[str, str]) -> None:
    for logger_name in _DEFAULT_NOISY_LOGGERS:
        if logger_name not in overrides:
            logging.getLogger(logger_name).setLevel(logging.WARNING)


def setup_logging(
    level: str = "INFO",
    *,
    service_name: str = "loan-scout",
    environment: str = "local",
    level_overrides: dict[str, str] | None = None,
    include_caller: bool = False,
    json_logs: bool | None = None,
) -> None:
    root = logging.getLogger()
    root.handlers.clear()
    root.setLevel(getattr(logging, level.upper(), logging.INFO))

    context_filter = ContextInjectingFilter()

    handler = logging.StreamHandler(sys.stdout)
    handler.addFilter(context_filter)

    # JSON in every deployed env so Loki/Grafana can parse + filter by `service`.
    # json_logs overrides the environment heuristic (set LOG_JSON=true to force it on
    # even when ENVIRONMENT is unset — otherwise a missing ENVIRONMENT silently falls
    # back to plain text and Grafana JSON queries match nothing).
    use_json = json_logs if json_logs is not None else (environment != "local")

    if use_json:
        handler.setFormatter(
            JsonFormatter(
                service_name=service_name,
                environment=environment,
                include_caller=include_caller,
            )
        )
    else:
        handler.setFormatter(LocalFormatter())

    root.addHandler(handler)

    overrides = level_overrides or {}
    apply_logger_level_overrides(overrides)
    configure_noisy_loggers(overrides)


def log_startup_banner(logger: logging.Logger, settings: Any) -> None:
    """One structured boot line — safe config summary without secrets."""
    logger.info(
        "Service startup configuration",
        extra={
            "event": "service.startup",
            "log_level": settings.log_level,
            "db_host": settings.db_host,
            "db_name": settings.db_name,
            "db_pool_min_size": settings.db_pool_min_size,
            "db_pool_max_size": settings.db_pool_max_size,
            "kafka_enabled": settings.kafka_enabled,
            "bq_enabled": bool(settings.gcp_project_id),
            "log_slow_request_ms": settings.log_slow_request_ms,
            "log_slow_query_ms": settings.log_slow_query_ms,
        },
    )
