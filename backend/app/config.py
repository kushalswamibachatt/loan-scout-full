"""
Typed runtime configuration — Pydantic Settings (application.yml equivalent).

Improvement over partner-recommender: env vars are validated at startup with
defaults, types, and field descriptions instead of scattered os.getenv calls.
"""

from functools import lru_cache
import json
from typing import Any

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # App
    service_name: str = "loan-scout"
    environment: str = "local"
    # Pod role. "api" serves HTTP; "jobs" additionally starts the APScheduler that fires
    # periodic maintenance (stale-offer expiry). Mirrors partner-recommender's SERVICE_TYPE.
    service_type: str = Field(
        default="api",
        description='"api" or "jobs"; only a "jobs" pod starts the cron scheduler',
    )
    # Cron for the periodic stale-offer expiry sweep (jobs pod, non-production only).
    stale_expiry_schedule: str = Field(
        default="0 2 * * *", description="Crontab for the stale-offer expiry sweep"
    )
    stale_expiry_batch_size: int = Field(
        default=1000, ge=1, description="Mobiles processed per stale-expiry page"
    )
    stale_expiry_ttl_days: int = Field(
        default=0,
        ge=0,
        description="Age-based fallback: SERVED rows older than this many days are EXPIRED "
        "even without an offer-expiry date in meta. 0 disables the age fallback (only rows "
        "whose meta.max_offer_expiry_date has passed are expired).",
    )
    # Path prefix the domain/admin routes are served under, so gateways / other services
    # reach loan-scout at e.g. /loan-scout/api/v1/... . Health probes stay at root (k8s
    # hits the pod directly). Set "" to serve at root. Leading slash added if missing.
    api_root_path: str = "/loan-scout"
    log_level: str = "INFO"
    log_level_overrides: dict[str, str] = Field(
        default_factory=dict,
        description='Per-logger levels, e.g. {"uvicorn.access":"WARNING"}',
    )
    log_include_caller: bool = Field(
        default=False,
        description="Include file/line/function in JSON logs (prod debugging)",
    )
    log_json: bool = Field(
        default=True,
        description="Emit JSON logs (Loki/Grafana) in every env by default, so nothing has "
        "to be set per-deployment for logs to be parseable. Set LOG_JSON=false for local "
        "human-readable text logs.",
    )
    log_slow_request_ms: int = Field(default=1000, ge=0)
    log_slow_query_ms: int = Field(default=500, ge=0)
    log_http_exclude_paths: str = Field(
        default="/livenessProbe,/readinessProbe,/health,/api/v1/health",
        description="Comma-separated paths skipped by HTTP access logging",
    )
    request_id_header: str = Field(default="X-Request-Id")
    http_request_timeout_secs: int = Field(
        default=60,
        ge=0,
        description="Max seconds for HTTP handler; 0 disables request timeout",
    )
    api_key: SecretStr = Field(default=SecretStr(""), description="Required in non-local envs")

    # PostgreSQL
    db_host: str = "localhost"
    db_port: int = 5432
    db_name: str = "bre_db"
    db_schema: str = Field(
        default="public",
        description="Postgres schema (search_path) the cascade tables live in. Set to a "
        "dedicated schema (e.g. 'cascade') to share a database with another service "
        "without table-name collisions.",
    )
    bureau_schema: str = Field(
        default="public",
        description="Schema holding shared SOURCE tables the bureau pipelines read "
        "unqualified (e.g. raw_report for soft_pull). Appended to search_path AFTER "
        "db_schema, so cascade tables still resolve to db_schema first while source "
        "tables resolve here. Set to the schema where raw_report actually lives.",
    )
    db_user: str = "postgres"
    db_password: SecretStr = SecretStr("")
    db_pool_min_size: int = Field(default=2, ge=0, description="Minimum connections kept open")
    db_pool_max_size: int = Field(default=10, ge=1, description="Maximum connections in the pool")
    db_pool_acquire_timeout_secs: float = Field(
        default=5.0,
        gt=0,
        description="Max seconds to wait for a free connection before timeout",
    )
    db_command_timeout_secs: float = Field(
        default=30.0,
        gt=0,
        description="Per-query timeout passed to asyncpg (seconds)",
    )
    db_pool_saturation_warn_pct: int = Field(
        default=80,
        ge=1,
        le=100,
        description="Log warning when in-use connections exceed this % of max",
    )
    db_pool_slow_acquire_ms: int = Field(
        default=250,
        ge=0,
        description="Log warning when waiting for a connection exceeds this threshold",
    )
    db_pool_stats_log_interval_secs: int = Field(
        default=60,
        ge=0,
        description="Periodic pool stats log interval; 0 disables background stats logging",
    )

    # Bureau DB — SECOND Postgres pool for soft_pull's ``raw_report`` reads. Postgres can't
    # query across databases on one connection, so when raw_report lives in a different DB
    # (e.g. bureau_db) than the cascade read model (partner_recommender), soft_pull reads it
    # through this dedicated pool. Optional: if BUREAU_DB_NAME is empty the pool is skipped and
    # soft_pull raises a clear error (serve path and every other job are unaffected).
    # Mirrors partner-recommender's bureau-pool pattern.
    bureau_db_host: str = "localhost"
    bureau_db_port: int = 5432
    bureau_db_name: str = Field(
        default="",
        description="Database holding raw_report (e.g. bureau_db). Empty → bureau pool skipped.",
    )
    bureau_db_schema: str = Field(
        default="",
        description="Schema of raw_report in the bureau DB. Empty → use the connection's default "
        "search_path (public). Set only if raw_report lives in a non-public schema.",
    )
    bureau_db_user: str = "postgres"
    bureau_db_password: SecretStr = SecretStr("")
    bureau_db_pool_min_size: int = Field(default=1, ge=0)
    bureau_db_pool_max_size: int = Field(default=5, ge=1)
    bureau_db_command_timeout_secs: float = Field(default=0.0, ge=0)

    # User DB — read-only pool for the authoritative ``user_id → mobile`` lookup during soft_pull.
    # raw_report is keyed by user_id, but the serve path and eligibility_input must be keyed by
    # MOBILE. This pool reads the users table (user-service DB slave) to resolve mobile. Optional:
    # if USER_DB_NAME is empty the pool is skipped and soft_pull falls back to XML-parsed mobile.
    # Mirrors partner-recommender's user-pool pattern.
    user_db_host: str = "localhost"
    user_db_port: int = 5432
    user_db_name: str = Field(
        default="",
        description="User-service DB holding the users(user_id, mobile) table. Empty → pool skipped, "
        "soft_pull falls back to XML-parsed mobile.",
    )
    user_db_user: str = "postgres"
    user_db_password: SecretStr = SecretStr("")
    user_db_pool_min_size: int = Field(default=1, ge=0)
    user_db_pool_max_size: int = Field(default=5, ge=1)
    user_db_command_timeout_secs: float = Field(default=30.0, ge=0)

    # PI DB — read-only pool for partner-integrations serve-time gating (mirrors partner-recommender).
    # Reads loan_details (rejection gate), loan_onboarding_details (PREFR stuck-application
    # suppression) and recommended_partner_mapping (mapping fallback). Optional: if PI_DB_NAME is
    # empty the pool is skipped and gating/fallback are no-ops (rows serve ungated).
    pi_db_host: str = "localhost"
    pi_db_port: int = 5432
    pi_db_name: str = Field(
        default="",
        description="Partner-integrations DB (loan_details, …). Empty → gating/fallback disabled.")
    pi_db_user: str = "postgres"
    pi_db_password: SecretStr = SecretStr("")
    pi_db_pool_min_size: int = Field(default=2, ge=0)
    pi_db_pool_max_size: int = Field(default=15, ge=1)
    pi_db_command_timeout_secs: float = Field(default=30.0, ge=0)

    # Redis — best-effort serve-response cache (mirrors partner-recommender). Caches the resolved
    # serve list per (mobile, user_id) so GET /recommendations and /current-best skip the DB +
    # gating on a hit. Fully optional: empty REDIS_HOST → cache off, serving unaffected. TLS + no
    # AUTH, same as partner-recommender's ElastiCache.
    redis_host: str = Field(default="", description="Redis host; empty disables the cache")
    redis_port: int = 6379
    redis_ssl_enabled: bool = True
    redis_connect_timeout_secs: float = Field(default=2.0, ge=0)
    redis_socket_timeout_secs: float = Field(default=2.0, ge=0)
    serve_response_cache_enabled: bool = Field(
        default=True, description="Gate the serve cache even when Redis is up (opt-out)")
    serve_response_cache_ttl_secs: int = Field(default=600, ge=1)

    # Soft_pull batch pipeline (mirrors partner-recommender's softpull_backfill). raw_report can be
    # huge, so the recommend run pages through it by user_id instead of loading every row at once.
    softpull_batch_size: int = Field(
        default=500, ge=1, description="user_ids fetched per soft_pull batch page")
    softpull_sleep_secs: float = Field(
        default=0.0, ge=0, description="pause between soft_pull batches to relieve DB pressure")
    # created_at window on raw_report. Empty = unbounded. TO_TS guards against processing a user
    # whose bureau data was partially updated after the cutoff (HAVING MAX(created_at) <= to_ts).
    softpull_report_from_ts: str = Field(
        default="", description="lower bound on raw_report.created_at (e.g. '2026-01-01 00:00:00')")
    softpull_report_to_ts: str = Field(
        default="", description="upper bound on raw_report.created_at; empty = no upper bound")

    # BigQuery
    gcp_project_id: str = ""
    gcp_credentials_json: SecretStr = SecretStr("")
    bq_dataset: str = "loan_scout"
    bq_timeout_secs: int = 60

    # MongoDB (scrub data source)
    mongodb_uri: str = Field(default="", description="Injected by infra from Secrets Manager")
    mongodb_db_name: str = "scrub"
    mongodb_tls_ca_file: str = Field(
        default="",
        description="Path to CA bundle (or dir) for TLS-enabled clusters / DocumentDB",
    )
    mongo_master_page_size: int = Field(default=5000, description="Customer-ids per page when building the scrub master from Mongo")
    prop_tl_page_size: int = Field(default=5000, description="Tradeline page size for propensity feature aggregation")

    # GCS / data source
    data_source: str = Field(default="gcs", description='"local" reads/writes under LOCAL_BASE_DIR; "gcs" uses the bucket')
    local_base_dir: str = Field(default="", description="Base dir for DATA_SOURCE=local")
    gcs_bucket_name: str = Field(default="", description="Experian scrub bucket")
    gcs_stream_timeout_secs: int = Field(default=300, description="Per-chunk upload timeout for slow uplinks")
    chunk_size: int = Field(default=100_000, description="Rows per chunk when streaming CSV/TXT")

    # Kafka
    kafka_bootstrap_servers: str = ""
    kafka_consumer_group: str = "loan-scout"
    kafka_onboard_topic: str = "onboard_user_events"
    kafka_recommendation_topic: str = "recommendation_generated"
    kafka_consumer_concurrency: int = 1
    kafka_producer_client_id: str = "loan-scout-producer"
    kafka_consumer_max_retries: int = Field(default=3, ge=1)
    kafka_consumer_retry_backoff_ms: int = Field(default=500, ge=0)
    kafka_consumer_shutdown_timeout_secs: int = Field(default=30, ge=1)
    # user-created consumer (no-source onboarding, Flow B — mirrors partner-recommender)
    kafka_user_created_topic: str = "bachatt_user_created"
    kafka_user_created_group: str = "loan-scout-no-source"
    kafka_user_created_concurrency: int = Field(default=1, ge=1)

    @field_validator("log_level_overrides", mode="before")
    @classmethod
    def parse_log_level_overrides(cls, value: Any) -> dict[str, str]:
        if value is None or value == "":
            return {}
        if isinstance(value, dict):
            return {str(k): str(v) for k, v in value.items()}
        if isinstance(value, str):
            parsed = json.loads(value)
            if not isinstance(parsed, dict):
                raise ValueError("LOG_LEVEL_OVERRIDES must be a JSON object")
            return {str(k): str(v) for k, v in parsed.items()}
        raise ValueError("LOG_LEVEL_OVERRIDES must be a JSON object")

    @model_validator(mode="after")
    def validate_db_pool_sizes(self) -> "Settings":
        if self.db_pool_min_size > self.db_pool_max_size:
            raise ValueError(
                f"DB_POOL_MIN_SIZE ({self.db_pool_min_size}) cannot exceed "
                f"DB_POOL_MAX_SIZE ({self.db_pool_max_size})"
            )
        return self

    @property
    def log_http_exclude_paths_set(self) -> frozenset[str]:
        paths = {part.strip() for part in self.log_http_exclude_paths.split(",") if part.strip()}
        return frozenset(paths)

    @property
    def db_dsn(self) -> str:
        return (
            f"postgresql://{self.db_user}:{self.db_password.get_secret_value()}"
            f"@{self.db_host}:{self.db_port}/{self.db_name}"
        )

    @property
    def bureau_db_enabled(self) -> bool:
        return bool(self.bureau_db_name.strip())

    @property
    def bureau_db_dsn(self) -> str:
        return (
            f"postgresql://{self.bureau_db_user}:{self.bureau_db_password.get_secret_value()}"
            f"@{self.bureau_db_host}:{self.bureau_db_port}/{self.bureau_db_name}"
        )

    @property
    def user_db_enabled(self) -> bool:
        return bool(self.user_db_name.strip())

    @property
    def user_db_dsn(self) -> str:
        return (
            f"postgresql://{self.user_db_user}:{self.user_db_password.get_secret_value()}"
            f"@{self.user_db_host}:{self.user_db_port}/{self.user_db_name}"
        )

    @property
    def pi_db_enabled(self) -> bool:
        return bool(self.pi_db_name.strip())

    @property
    def pi_db_dsn(self) -> str:
        return (
            f"postgresql://{self.pi_db_user}:{self.pi_db_password.get_secret_value()}"
            f"@{self.pi_db_host}:{self.pi_db_port}/{self.pi_db_name}"
        )

    @property
    def bq_enabled(self) -> bool:
        return bool(self.gcp_project_id.strip())

    @property
    def kafka_enabled(self) -> bool:
        return bool(self.kafka_bootstrap_servers.strip())


@lru_cache
def get_settings() -> Settings:
    return Settings()
