# Architecture — Python Base Repo

Organizational template for new FastAPI microservices.

This document describes the directory structure, request/event flow, layer rules, and **production hardening** conventions. It supersedes ad-hoc patterns from `partner-recommender` while keeping org-compatible deploy practices (Jenkins, New Relic, `X-Api-Key` auth).

---

## 1. Goals

| Goal | How this template addresses it |
|------|--------------------------------|
| Familiar layering for Java devs | Controller → Service → Repository, same as Spring MVC |
| Multiple integrations | PostgreSQL, BigQuery, Kafka consumer + producer, REST |
| Safe to grow | One repo/service module per domain — not a 1900-line god file |
| Ops-ready | Lifespan hooks, liveness/readiness probes, pool observability, Dockerfile, Jenkins templates, `.env.example` |

---

## 2. Directory structure

```
python-base-repo/                 # Rename to loan-scout when forked
│
├── app/                          # Single Python package
│   ├── main.py                   # Entrypoint + lifespan (SpringApplication.run)
│   ├── config.py                 # Pydantic Settings (application.yml)
│   ├── dependencies.py           # FastAPI DI wiring (@Autowired equivalent)
│   ├── logging_config.py         # JSON/local formatters, level overrides, startup banner
│   ├── logging_context.py        # MDC-style request_id (contextvars)
│   ├── logging_sanitize.py       # Redact secrets from log fields
│   ├── exceptions.py             # Domain errors (NotFoundError, etc.) — no HTTP in services
│   ├── http_errors.py              # Global exception handlers + error JSON builder
│   ├── middleware/
│   │   ├── request_logging.py    # HTTP access logs, slow requests, probe suppression
│   │   └── request_timeout.py    # asyncio.wait_for per-request timeout (504)
│   │
│   ├── routers/v1/               # @RestController — HTTP only, no business logic
│   │   ├── health.py
│   │   └── items.py
│   │
│   ├── services/                 # @Service — business rules & orchestration
│   │   ├── health_service.py
│   │   ├── item_event_service.py
│   │   └── item_service.py
│   │
│   ├── repositories/             # @Repository — SQL/data access only
│   │   ├── base.py
│   │   └── item_repository.py
│   │
│   ├── models/                   # Domain / DB records (@Entity equivalent)
│   │   └── item.py
│   │
│   ├── schemas/                  # Pydantic DTOs (request/response validation)
│   │   ├── errors.py
│   │   ├── health.py
│   │   ├── item_event.py
│   │   └── item.py
│   │
│   ├── clients/                  # External system connections
│   │   ├── database.py           # asyncpg pool + observability
│   │   ├── bigquery.py
│   │   └── kafka_producer.py
│   │
│   └── workers/                  # @KafkaListener — background consumers
│       └── example_consumer.py
│
├── scripts/                      # Hand-written SQL migrations
│   └── init_schema.sql
├── migrations/                   # Alembic placeholder (optional upgrade path)
├── tests/
├── Dockerfile
├── requirements.txt
├── .env.example
├── Jenkinsfile                   # Prod deploy template (customize loan-scout)
├── jenkinsfile.qa
├── Jenkinsfile.uat
├── newrelic.ini
├── README.md
├── ARCHITECTURE.md
```

The `items` module is an **example domain** — delete and replace with your service's real domain.

---

## 3. Spring Boot → Python mapping

```mermaid
flowchart TB
    subgraph HTTP["REST request flow"]
        R[routers/v1] --> S[services]
        S --> REPO[repositories]
        REPO --> PG[(PostgreSQL)]
        S --> BQ[clients/bigquery]
        S --> KP[clients/kafka_producer]
        KP --> KT{{Kafka topic}}
    end

    subgraph Events["Event flow"]
        KT --> W[workers/example_consumer]
        W --> IES[services/item_event_service]
        IES --> REPO2[repositories]
        REPO2 --> PG
    end

    subgraph Boot["Startup / Shutdown"]
        M[main.py lifespan] --> PG
        M --> BQ
        M --> KP
        M --> W
    end
```

| Spring Boot | This template | Responsibility |
|-------------|---------------|----------------|
| `@RestController` | `routers/v1/` | Routing, status codes, delegate to service |
| `@Service` | `services/` | Business logic, multi-system orchestration |
| `@Repository` | `repositories/` | SQL queries, no business rules |
| `@Entity` | `models/` | Internal domain/DB record types |
| DTO / `@Valid` | `schemas/` | Wire-format validation (Pydantic) |
| `@KafkaListener` | `workers/` | Long-running async message loops |
| KafkaTemplate | `clients/kafka_producer.py` | Outbound events |
| `application.yml` | `config.py` (Pydantic Settings) | Typed, validated configuration |
| `@PostConstruct` / `@PreDestroy` | `main.py` lifespan | Start/stop pools, clients, workers |
| `@Autowired` | `dependencies.py` + `Depends()` | Inject services into route handlers |

---

## 4. Request lifecycle (REST)

1. **Router** (`routers/v1/items.py`) receives HTTP request, validates body via Pydantic `schemas/`, checks `X-Api-Key`.
2. **Dependency injection** (`dependencies.py`) acquires a DB connection via `acquire_connection(purpose="http_request")` and constructs `ItemService(ItemRepository(conn))`.
3. **Service** (`services/item_service.py`) applies business rules, calls repository, optionally publishes to Kafka.
4. **Repository** (`repositories/item_repository.py`) runs parameterized SQL via asyncpg.
5. **Response** is serialized from `schemas/ItemResponse` back to JSON.

Routes stay thin — if a handler grows beyond ~15 lines of logic, move it to a service.

---

## 5. Event lifecycle (Kafka)

1. **Producer** — `ItemService.create_item()` publishes `item_created` via `clients/kafka_producer.py` after a successful DB write.
2. **Consumer** — `workers/example_consumer.py` runs N concurrent `aiokafka` loops (mirrors `@KafkaListener(concurrency=N)`).
3. **Service delegation** — consumer calls `ItemEventService.process_event()` via `acquire_connection()` — no business logic in the worker (layer rule).
4. **Retries** — transient failures (`ItemEventProcessingError`, unexpected errors) retry up to `KAFKA_CONSUMER_MAX_RETRIES` with linear backoff; poison messages commit-to-skip.
5. **Correlation** — `x-request-id` header propagated into MDC; same `request_id` on all service/DB logs for the message.
6. **Shutdown** — `consumer.stop()` unblocks the poll loop; workers awaited up to `KAFKA_CONSUMER_SHUTDOWN_TIMEOUT_SECS` before cancel.
7. **Startup** — consumers run in `main.py` lifespan (same pod). For high-throughput topics, split to a separate deployment with the same codebase and a different entrypoint.

### Consumer error policy

| Failure type | Example | Action |
|--------------|---------|--------|
| **Invalid JSON** | Malformed message bytes | Log `kafka.message.invalid_json`, commit skip |
| **Validation** | Unknown event, bad schema | Log `kafka.message.invalid_event`, commit skip |
| **Transient** | Item not found yet in DB | Retry with backoff, then `kafka.message.failed_permanent` |
| **Success** | Event verified | Log `kafka.message.processed`, commit offset |

### Kafka configuration

| Variable | Default | Purpose |
|----------|---------|---------|
| `KAFKA_CONSUMER_MAX_RETRIES` | 3 | Max processing attempts per message |
| `KAFKA_CONSUMER_RETRY_BACKOFF_MS` | 500 | Linear backoff multiplier per attempt |
| `KAFKA_CONSUMER_SHUTDOWN_TIMEOUT_SECS` | 30 | Graceful worker shutdown wait |

### Structured Kafka log events

| `event` | When |
|---------|------|
| `kafka.message.received` | Message parsed |
| `kafka.message.processed` | Service succeeded |
| `kafka.message.retry` | Transient failure, retrying |
| `kafka.message.invalid_json` | Poison — bad bytes |
| `kafka.message.invalid_event` | Poison — bad schema/type |
| `kafka.message.failed_permanent` | Retries exhausted — committed skip |
| `kafka.item_event.verified` | Business handler confirmed item |
| `kafka.consumer.shutdown_started` / `.shutdown_complete` | Lifespan shutdown |

---

## 6. Improvements over `partner-recommender`

| # | partner-recommender today | python-base-repo (this template) | Why |
|---|---------------------------|------------------------|-----|
| 1 | Split root packages: `api/` + `config/` | Single `app/` package | Simpler imports, one deployable unit, matches FastAPI conventions |
| 2 | `config/app_config.py` with raw `os.getenv` | `app/config.py` with **Pydantic Settings** | Types, defaults, and validation at startup; secrets via `SecretStr` |
| 3 | `api/routes/` | `app/routers/v1/` | Aligns with FastAPI docs; explicit API versioning folder |
| 4 | `api/models/` = Pydantic DTOs only | **`models/`** (domain) + **`schemas/`** (DTOs) | Clear separation: internal records vs wire format |
| 5 | Monolithic `api/db/repository.py` (~1900 lines) | **`repositories/`** per aggregate | Easier review, testing, and ownership as the service grows |
| 6 | Routes import `database`, `redis_cache` directly | **`dependencies.py`** + `Depends()` | Testable, explicit injection; routes don't reach into globals |
| 7 | Kafka consumer under `services/consumers/` | **`workers/`** top-level | Makes async/event-driven code visually distinct from business services |
| 8 | No Kafka producer in PR | **`clients/kafka_producer.py`** | Complete event in/out pattern out of the box |
| 9 | Business logic sometimes in routes (e.g. cache keys in `recommendations_v2.py`) | Routes delegate entirely to services | Controllers stay thin like Spring `@RestController` |
| 10 | SQL scripts in `scripts/` only | `scripts/` + **`migrations/`** Alembic stub | Documents the upgrade path to auto-migrations when needed |
| 11 | Pool init logs host/db only; no runtime stats | **Production pool observability** — stats, acquire tracking, readiness probes | Ops can see min/max/in-use, alert on saturation and acquire timeouts |

### What we kept from partner-recommender (proven patterns)

- **FastAPI + asyncpg** — async Postgres without ORM overhead; full SQL control.
- **Lifespan hooks** in `main.py` — same startup/shutdown ordering pattern.
- **aiokafka** consumers as background asyncio tasks in the same process.
- **BigQuery** via sync SDK wrapped in `asyncio.to_thread()`.
- **API key auth** header check (compatible with existing BRE services).
- **Gunicorn + Uvicorn workers** in Dockerfile.

---

## 7. Layer rules (enforce in code review)

| Layer | May call | Must not |
|-------|----------|----------|
| `routers/` | `services/`, `schemas/`, `dependencies/` | SQL, Kafka, BQ directly |
| `services/` | `repositories/`, `clients/`, `models/`, `schemas/` | HTTP concerns; raise `AppError` subclasses, not `HTTPException` |
| `repositories/` | `models/`, DB connection | Business rules, HTTP, Kafka |
| `clients/` | External APIs only | Business rules |
| `workers/` | `services/` | HTTP, raw SQL (go through service → repo) |

Workers must call services (e.g. `ItemEventService`), never repositories or SQL directly.

---

## 8. Adding a new feature (checklist)

Example: add a `orders` domain.

1. `scripts/` — add migration SQL (or Alembic revision).
2. `models/order.py` — domain record dataclass.
3. `schemas/order.py` — `OrderCreate`, `OrderResponse`.
4. `repositories/order_repository.py` — SQL only.
5. `services/order_service.py` — business logic.
6. `routers/v1/orders.py` — HTTP endpoints.
7. Register router in `main.py`.
8. Optional: `workers/order_consumer.py` if event-driven.
9. Tests: `tests/test_order_service.py`, integration test for router.

---

## 9. Local development tips

- Leave `KAFKA_BOOTSTRAP_SERVERS` empty to skip Kafka consumer/producer locally.
- Leave `GCP_PROJECT_ID` empty to skip BigQuery (readiness shows `bq: skipped` — expected).
- Use `uvicorn app.main:app --reload` for hot reload; use Docker/gunicorn to mirror production.

---

## 10. Health endpoints — liveness / readiness split

Orchestrated by `app/services/health_service.py` with typed responses in `app/schemas/health.py`. Routers stay thin.

### Endpoints

| Endpoint | K8s probe | HTTP when unhealthy | Purpose |
|----------|-----------|---------------------|---------|
| `GET /livenessProbe` | **livenessProbe** | always 200 | Process is alive — no external deps |
| `GET /readinessProbe` | **readinessProbe** | **503** | Can accept traffic — checks all deps |

### Dependency rules

| Check | Required? | `ok` | `skipped` | `error` |
|-------|-----------|------|-----------|---------|
| **db** | Always | Pool reachable, `SELECT 1` works | — | Not ready |
| **bq** | Only if `GCP_PROJECT_ID` set | BQ query works | BQ not configured | Not ready (when configured) |
| **kafka_producer** | Only if `KAFKA_BOOTSTRAP_SERVERS` set | Producer started | Kafka not configured | Not ready (when configured) |

Each check returns: `status`, `required`, `healthy`, `details` (pool stats, project id, etc.).

### Example readiness response

```json
{
  "status": "ok",
  "ready": true,
  "service": "loan-scout",
  "environment": "prod",
  "checks": {
    "db": {
      "status": "ok",
      "required": true,
      "healthy": true,
      "details": {"host": "postgres.internal", "db": "loan_scout_db", "pool": {"min_size": 2, "max_size": 10, "in_use": 2}}
    },
    "bq": {
      "status": "skipped",
      "required": false,
      "healthy": true,
      "details": {"reason": "GCP_PROJECT_ID not set"}
    }
  }
}
```

### Kubernetes probes

```yaml
livenessProbe:
  httpGet:
    path: /livenessProbe
    port: 8000
  initialDelaySeconds: 10
  periodSeconds: 10

readinessProbe:
  httpGet:
    path: /readinessProbe
    port: 8000
  initialDelaySeconds: 5
  periodSeconds: 5
  failureThreshold: 3
```

Liveness and readiness paths are excluded from HTTP access logging (`LOG_HTTP_EXCLUDE_PATHS`).

---

## 11. Database pool — production observability

Implemented in `app/clients/database.py`. All DB access goes through `acquire_connection(purpose=...)` — never raw `pool.acquire()` in routes or services.

### Lifecycle

| Phase | What happens |
|-------|----------------|
| **Startup** | `init_pool()` creates asyncpg pool; logs `db_pool.initialized` with min/max/size/idle/in_use; starts periodic stats monitor |
| **Running** | Each acquire tracked; slow acquires, saturation, and timeouts logged with structured `event` field |
| **Shutdown** | `close_pool()` stops monitor, logs final stats via `db_pool.closed`, closes pool |

### Configuration (`app/config.py` / `.env.example`)

| Variable | Default | Purpose |
|----------|---------|---------|
| `DB_POOL_MIN_SIZE` | 2 | Minimum connections kept open |
| `DB_POOL_MAX_SIZE` | 10 | Maximum connections |
| `DB_POOL_ACQUIRE_TIMEOUT_SECS` | 5 | Max wait for a free connection |
| `DB_COMMAND_TIMEOUT_SECS` | 30 | Per-query timeout |
| `DB_POOL_SATURATION_WARN_PCT` | 80 | Warn when in-use exceeds this % of max |
| `DB_POOL_SLOW_ACQUIRE_MS` | 250 | Warn when acquire wait exceeds this |
| `DB_POOL_STATS_LOG_INTERVAL_SECS` | 60 | Periodic stats log interval (0 = disabled) |

Startup validates `DB_POOL_MIN_SIZE <= DB_POOL_MAX_SIZE`.

Pool stats are exposed via readiness at `checks.db.details.pool`. See **§10** for probe routing.

### Structured log events (for alerting)

In non-local environments (`ENVIRONMENT != local`), logs are JSON via `app/logging_config.py`.

| `event` | Level | Alert when |
|---------|-------|------------|
| `db_pool.initialized` | INFO | Startup confirmation |
| `db_pool.stats` | INFO | Periodic heartbeat (default every 60s) |
| `db_pool.saturated` | WARN | All connections in use |
| `db_pool.high_utilization` | WARN | In-use ≥ saturation warn % |
| `db_pool.slow_acquire` | WARN | Acquire wait exceeded threshold |
| `db_pool.acquire_timeout` | ERROR | Pool exhausted — requests timing out |
| `db_pool.acquire_error` | ERROR | Unexpected acquire failure |
| `db_pool.ping_failed` | ERROR | DB unreachable |
| `db_pool.closed` | INFO | Shutdown with final stats |

Example log-based alerts:

- `event:db_pool.acquire_timeout` count > 0 in 5 min → page on-call
- `event:db_pool.saturated` count > 0 in 5 min → warn
- Readiness probe HTTP 503 or `checks.db.details.pool.utilization_pct > 80`

Example Kubernetes probes — see **§10**.

---

## 12. Logging — production observability

Spring Boot analog: SLF4J per-class loggers + MDC + JSON appenders in prod.

### Formats

| Environment | Output |
|-------------|--------|
| `local` | Human-readable: `2026-07-02 12:00:00 INFO [app.services.item_service] [req=abc-123] Item created` |
| non-local | JSON to stdout (one object per line) for Grafana/Loki/Datadog |

### Correlation (MDC)

`app/logging_context.py` uses **contextvars** — once set at HTTP/Kafka entry, every log line in that context gets:

| Field | HTTP | Kafka |
|-------|------|-------|
| `request_id` | `X-Request-Id` header, or generated UUID | `x-request-id` header, or `kafka-{topic}-{partition}-{offset}` |
| `correlation_source` | `http` | `kafka` |

Response echoes `X-Request-Id` so clients can correlate.

### Structured `event` field

| Event | Level | When |
|-------|-------|------|
| `service.startup` | INFO | Boot banner with safe config summary |
| `service.started` / `service.stopped` | INFO | Lifespan |
| `http.request.started` | INFO | Request enters (skipped for probe paths) |
| `http.request.completed` | INFO | Request finished |
| `http.request.slow` | WARN | Handler exceeded `LOG_SLOW_REQUEST_MS` |
| `http.request.unhandled_exception` | ERROR | Unhandled 500 — includes `request_id` |
| `db.query.slow` | WARN | SQL exceeded `LOG_SLOW_QUERY_MS` |
| `db_pool.*` | varies | Pool lifecycle (see §11) |
| `kafka.message.received` / `.processed` / `.failed` | INFO/ERROR | Consumer journey |

### Configuration

| Variable | Default | Purpose |
|----------|---------|---------|
| `LOG_LEVEL` | `INFO` | Root log level |
| `LOG_LEVEL_OVERRIDES` | `{}` | JSON map, e.g. `{"uvicorn.access":"WARNING"}` |
| `LOG_INCLUDE_CALLER` | `false` | Add `source.file/line/function` to JSON |
| `LOG_SLOW_REQUEST_MS` | `1000` | Slow HTTP handler threshold |
| `LOG_SLOW_QUERY_MS` | `500` | Slow SQL threshold |
| `LOG_HTTP_EXCLUDE_PATHS` | `/livenessProbe,...` | Skip access logs for K8s probes |
| `REQUEST_ID_HEADER` | `X-Request-Id` | Incoming/outgoing correlation header |

Noisy libraries (`uvicorn.access`, `google.*`, `urllib3`, `aiokafka`) default to WARNING unless overridden.

### Security

`logging_sanitize.py` redacts `Authorization`, `X-Api-Key`, passwords, tokens from headers and `extra` fields before output.

### Example alert queries

```
event:http.request.slow count > 10 in 5 min
event:db.query.slow count > 0 in 5 min
event:http.request.unhandled_exception count > 0 in 1 min
request_id:"abc-123"  → full HTTP journey in Grafana
```

---

## 13. HTTP resilience — errors, timeouts, consistent responses

Spring Boot analog: `@ControllerAdvice` + `@ExceptionHandler` + servlet timeout filters.

### Error response shape

All HTTP errors return the same JSON envelope (including validation, auth, and 500s):

```json
{
  "error": {
    "code": "NOT_FOUND",
    "message": "Item not found",
    "status": 404,
    "details": null
  },
  "request_id": "abc-123"
}
```

Validation errors include `details` as a list of `{loc, msg, type}` objects. The `request_id` is echoed in the response header (`X-Request-Id` by default).

### Layer rule: services raise domain errors, not HTTPException

| Layer | Raises | Example |
|-------|--------|---------|
| `services/` | `AppError` subclasses | `NotFoundError("Item not found")` |
| `dependencies.py` | `UnauthorizedError`, `ServiceUnavailableError` | Missing/invalid API key |
| `routers/` | Nothing — delegates to services | — |
| `http_errors.py` | Maps exceptions → JSON | Global handlers |

Available error types in `app/exceptions.py`: `NotFoundError` (404), `UnauthorizedError` (401), `ServiceUnavailableError` (503), `RequestTimeoutError` (504), `AppError` base (500).

### Global exception handlers

Registered in `register_exception_handlers(app)` (`app/http_errors.py`):

| Exception | HTTP | `error.code` |
|-----------|------|--------------|
| `AppError` | `exc.status_code` | `exc.code` |
| `RequestValidationError` | 422 | `VALIDATION_ERROR` |
| `StarletteHTTPException` | `exc.status_code` | Mapped (e.g. `NOT_FOUND`) |
| Unhandled `Exception` | 500 | `INTERNAL_ERROR` |

Expected client errors (4xx) log at INFO; only true internal errors (`INTERNAL_ERROR` 5xx) get stack traces.

### Request timeout middleware

`RequestTimeoutMiddleware` wraps each handler with `asyncio.wait_for`. When exceeded:

- Returns **504** with `error.code = REQUEST_TIMEOUT`
- Logs `event:http.request.timeout` at WARN
- Skipped when `HTTP_REQUEST_TIMEOUT_SECS=0` (disabled) or path is in `LOG_HTTP_EXCLUDE_PATHS` (K8s probes)

### Middleware order

In `main.py`, timeout is **inner** (closer to routes), logging is **outer** — so access logs capture timeout responses and handler duration accurately.

```
Request → RequestLoggingMiddleware → RequestTimeoutMiddleware → route
```

### Configuration

| Variable | Default | Purpose |
|----------|---------|---------|
| `HTTP_REQUEST_TIMEOUT_SECS` | `60` | Max handler time; `0` disables |

### Structured `event` field (HTTP errors)

| Event | Level | When |
|-------|-------|------|
| `http.error.application` | INFO / ERROR | `AppError` mapped to response |
| `http.error.validation` | INFO | Pydantic / FastAPI validation failed |
| `http.error.unhandled` | ERROR | Unexpected 500 |
| `http.request.timeout` | WARN | Handler exceeded timeout |

---

## 14. Base repo checklist (template maintenance)

When updating this **base repo** (not a forked service):

- [x] Production DB pool observability
- [x] Structured logging with correlation IDs
- [x] Health endpoint split (liveness / readiness probes)
- [x] Kafka worker hardening
- [x] HTTP resilience (domain errors, timeout, global handlers)
- [x] Jenkins + New Relic + Dockerfile templates
- [x] ARCHITECTURE.md guidelines
- [ ] Confirm with infra: ECR/Helm path conventions stay current
- [ ] Optional: architecture-risk-review GitHub workflow (org standard)
