# Loan Scout
The service is newer version of partner-recommender which gives the lender recommendations after performing some business logic. It encodes layered architecture, production hardening, and org deploy conventions so teams start from a proven template instead of copying `partner-recommender` ad hoc.

## What's included

| Area | What you get |
|------|----------------|
| **Architecture** | `routers` → `services` → `repositories` + `workers` / `clients` |
| **Config** | Pydantic Settings, typed env vars, `SecretStr` for secrets |
| **Health** | K8s liveness / readiness probe endpoints |
| **Logging** | JSON prod logs, MDC `request_id`, sanitization, slow request/query |
| **DB** | asyncpg pool with observability (stats, saturation, acquire tracking) |
| **Kafka** | Consumer + producer templates, retries, graceful shutdown |
| **HTTP** | Global error JSON, domain exceptions, request timeout middleware |
| **Deploy** | Dockerfile (New Relic + gunicorn), Jenkinsfile templates (QA/UAT/prod) |
| **Tests** | 27 unit tests (mocked infra) |

See [ARCHITECTURE.md](./ARCHITECTURE.md) for full guidelines.

### HTML documentation (browser-friendly)

Pre-built HTML with live Mermaid diagrams (requires network for diagram rendering):

| File | Source |
|------|--------|
| [README.html](./README.html) | README.md |
| [ARCHITECTURE.html](./ARCHITECTURE.html) | ARCHITECTURE.md (includes flowchart) |

Regenerate after editing Markdown:

```bash
pip install markdown   # or: pip install -r requirements-dev.txt
python scripts/md_to_html.py
```

## Quick start (local)

**Requires Python 3.11+**

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt -r requirements-dev.txt
cp .env.example .env

# Apply your domain schema (edit scripts/init_schema.sql first)
psql -h localhost -U postgres -d bre_db -f scripts/init_schema.sql

# Dev server
uvicorn app.main:app --reload --port 8000

# Production-like (same image Jenkins builds)
docker build -t loan-scout .
docker run --env-file .env -p 8000:8000 loan-scout
```

## API

| Method | Path | Notes |
|--------|------|-------|
| GET | `/livenessProbe` | Liveness — always 200 |
| GET | `/readinessProbe` | Readiness — **503** if deps unhealthy |

Domain endpoints go under `/api/v1/` — add a router in `app/routers/v1/` and protect it with the `verify_api_key` dependency (`X-Api-Key`).

## Deploy (org standard)

Build and deploy are handled by **Jenkins** (infra team):

1. Customize `Jenkinsfile`, `jenkinsfile.qa`, `Jenkinsfile.uat` — replace `loan-scout`
2. Add Helm values in `infra-deployment`: `infra/<loan-scout>/{qa,uat,prod}/`
3. Create ECR repository(s) for your service
4. Configure K8s probes: `/livenessProbe` and `/readinessProbe`

Run `pytest` locally before pushing. Jenkins builds the Docker image; there is no in-repo GitHub Actions CI.

## Tests

```bash
pytest
```


## Related repos

| Repo | Role |
|------|------|
| `base-repo` | Java Spring Boot base template |
| `partner-recommender` | Production Python reference (domain-specific) |
| `infra-deployment` | Helm values and K8s manifests |
