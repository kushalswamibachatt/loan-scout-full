# Loan Scout (Hades Platform) — Full Repository

Complete end-to-end codebase containing the **Loan Scout Microservice (FastAPI Backend)** and the **Hades Console (Next.js 16/19 Frontend)**.

---

## Directory Structure

```
loan-scout-full/
├── backend/            # FastAPI Python 3.12 microservice (Port 8000)
├── frontend/           # Next.js 16/19 TypeScript Hades Console (Port 3000)
├── docker-compose.yml  # Unified 1-command startup for DB + Backend + Frontend
└── README.md
```

---

## Architecture Overview

1. **`backend/` (Loan Scout API)**:
   - FastAPI 0.115 + Python 3.12 + `asyncpg` + PostgreSQL 16.
   - Handles recommendation rules engine, deterministic SHA-256 cohort bucketing, partner eligibility ingestion, kill-switches, and atomic configuration persistence.
   - Endpoints:
     - `GET /loan-scout/api/v1/admin/config` (Config snapshot & distinct user volume)
     - `POST /loan-scout/api/v1/admin/config/apply` (Atomic PostgreSQL config updates)
     - `GET / POST /loan-scout/api/v1/admin/switches` (Universal kill-switches)
     - `GET /loan-scout/api/v1/admin/audit` (Audit release version history)
     - `GET /health` & `/readinessProbe` (Health probes)

2. **`frontend/` (Hades Console)**:
   - Next.js 16.2 (Turbopack) + React 19 + TypeScript.
   - Single-page isomorphic control center featuring:
     - **§01 Cohort Breakdown**: MECE coverage guardrails, custom cohort names, interactive *Add New Cohort* modal dialog, and automatic weight rebalancing to 100%.
     - **§02 Cascade Editor**: Multi-cascade spine, level basis split selector (`Fixed`, `Weighted`, `Random`, `Propensity`), editable level names (`L1`, `L2`...), editable constituent names, constituent add / drag-and-drop / delete tools, applicant pool selector, real-time waterfall simulation, and baseline delta impact tracking.
     - **§03 Cohort Comparison**: Side-by-side population waterfall comparisons across cohorts.
     - **§04 Universal Kill-Switches**: Partner, lender, and product kill-switches.
     - **§05 Audit Log**: Production release history + uncommitted session log tracker.

---

## Quick Start (1-Command Docker Startup)

To run the entire system locally (Database + Backend + Frontend):

```bash
docker compose up --build
```

- **Hades Console (Frontend)**: [http://localhost:3000](http://localhost:3000)
- **Loan Scout API (Backend)**: [http://localhost:8000/health](http://localhost:8000/health)
- **PostgreSQL Database**: `localhost:5544` (`loan_scout` database)

---

## Local Development (Without Docker)

### 1. Run Backend (`backend/`)
```bash
cd backend
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
uvicorn app.main:app --port 8000
```

### 2. Run Frontend (`frontend/`)
```bash
cd frontend
npm install
npm run dev
```

---

## Environment Variables

### Frontend (`frontend/.env.local`)
```env
LOAN_SCOUT_BASE_URL=http://localhost:8000/loan-scout/api/v1
LOAN_SCOUT_API_KEY=dev-key-change-me
```

### Backend (`backend/.env`)
```env
SERVICE_NAME=loan-scout
ENVIRONMENT=local
LOG_LEVEL=INFO
API_KEY=dev-key-change-me
DB_HOST=localhost
DB_PORT=5544
DB_NAME=loan_scout
DB_USER=postgres
DB_PASSWORD=postgrespassword
```
