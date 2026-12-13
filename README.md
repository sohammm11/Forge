<<<<<<< HEAD
# FORGE — Agent Side-Effect Reliability & Correctness Harness

**FORGE** is a harness engineering platform for testing, observing, and verifying the correctness of AI agents and scripted workloads when they interact with external systems under uncertain outcomes (such as post-commit response loss).

---

## 1. Problem Statement: Why External Side Effects Break Agent Reliability

When an LLM agent or workflow calls an external API to create a resource:
1. The external service may **commit** the resource,
2. The network or proxy may **drop the response** before the agent receives it,
3. The agent observes a timeout or error (`UNKNOWN` outcome) and may **retry**,
4. Without idempotency keys, logical operation tracking, and external state verification, retries can silently create **duplicate side effects** while the agent believes it is recovering from a failure.

FORGE separates **what the workload observed** (`UNKNOWN`, `FAILED`, `CONFIRMED`) from **what actually happened in the external system**, persists append-only execution and reconciliation evidence, and evaluates correctness assertions independently.

---

## 2. Architecture

```mermaid
flowchart LR
    UI["Frontend (React + Vite :5173)"] -->|"REST API"| API["FORGE Backend (FastAPI :8000)"]
    API -->|"SQLAlchemy + Alembic"| DB[("PostgreSQL (forge)")]
    API -->|"X-Forge-Run-Id / Lease Gen"| SIM["External Simulator (FastAPI :8001)"]
    SIM -->|"SQLAlchemy + Alembic"| SIMDB[("PostgreSQL (forge_simulator)")]
```

### Component Responsibilities
- **FORGE Backend (`backend/`):** FastAPI service owning experiment/run lifecycle, `ExecutionRunner`, `LogicalOperationTracker`, append-only `EventJournal` and `EffectJournal`, `LeaseHeartbeat` & ownership fencing, `ReconciliationService`, `OperatorApprovalService`, and `CorrectnessEngine`.
- **External Simulator (`simulator/`):** Independent FastAPI service simulating an external resource API with run-scoped isolation (`X-Forge-Run-Id`), idempotency keys, and lease-generation fencing (`sim_run_fences`).
- **PostgreSQL (`forge`, `forge_test`, `forge_simulator`):** Durable storage with PostgreSQL-enforced `CHECK`, `UNIQUE`, composite `FOREIGN KEY`, and `BEFORE UPDATE OR DELETE` append-only triggers.
- **Frontend (`frontend/`):** Dark, developer-focused React + TypeScript + Vite inspection UI (`Overview`, `Experiments`, `Runs`, `Run Inspector`, `Reconciliation`, `Simulator`).

---

## 3. Technology Stack
- **Backend & Simulator:** Python 3.14 (WSL), FastAPI, SQLAlchemy 2.x, Alembic, Pydantic v2, `psycopg` v3, `httpx`, `google-genai`
- **Database:** PostgreSQL 16 (Docker Compose)
- **Frontend:** React, TypeScript, Vite, TanStack React Query, Tailwind CSS, Lucide Icons

---

## 4. Prerequisites & Local Setup (Windows + WSL)

- **Docker Desktop** (for PostgreSQL)
- **WSL2 (Ubuntu)** with Python 3.12+ virtual environments (`.venv-wsl` in `backend/` and `simulator/`)
- **Node.js 20+** and `npm` (for `frontend/`)

### Environment Configuration
Copy `.env.example` to `.env` at the repository root and set values as needed:
```bash
cp .env.example .env
```

| Variable | Purpose |
|---|---|
| `DATABASE_URL` | Backend PostgreSQL URL (`postgresql+psycopg://...`) |
| `SIMULATOR_DATABASE_URL` | Simulator PostgreSQL URL |
| `SIMULATOR_BASE_URL` | Simulator HTTP URL (`http://localhost:8001`) |
| `GEMINI_API_KEY` | Optional Google Gemini API key for live LLM runs |
| `LLM_DEFAULT_PROVIDER` / `LLM_DEFAULT_MODEL` | Default LLM provider (`gemini`) and model (`gemini-3.8-flash`) |
| `FORGE_OPERATOR_TOKEN` | Bearer token required for Alpha 2.4 operator approval endpoints |
| `CORS_ALLOWED_ORIGINS` | Allowed frontend origins (default `http://localhost:5173`) |

---

## 5. Database, Migrations & Running Services

1. **Start PostgreSQL:**
   ```bash
   docker compose up -d
   ```
2. **Run Alembic migrations (Backend & Simulator):**
   ```bash
   cd backend && .venv-wsl/bin/alembic upgrade head
   cd ../simulator && .venv-wsl/bin/alembic upgrade head
   ```
3. **Start Simulator (port 8001), Backend (port 8000), and Frontend (port 5173):**
   ```bash
   # Terminal 1 (WSL - Simulator)
   cd simulator && .venv-wsl/bin/uvicorn app.main:app --host 0.0.0.0 --port 8001

   # Terminal 2 (WSL - Backend)
   cd backend && .venv-wsl/bin/uvicorn app.main:app --host 0.0.0.0 --port 8000 --workers 1

   # Terminal 3 (Windows/WSL - Frontend)
   cd frontend && npm run dev -- --port 5173
   ```

---

## 6. Test Commands

```bash
# Backend non-live suite (WSL)
cd backend && .venv-wsl/bin/python -m pytest -m 'not live_llm' -v

# Simulator suite (WSL)
cd simulator && .venv-wsl/bin/python -m pytest -v

# Frontend TypeScript check & production build
cd frontend && npm run build
```

---

## 7. API Overview
- **Experiments & Runs:** `GET/POST /experiments`, `GET /experiments/{id}`, `POST /experiments/{id}/runs`, `GET /runs`, `GET /runs/{id}`
- **Journals & Assertions:** `GET /runs/{id}/events`, `GET /runs/{id}/effects`, `GET /runs/{id}/assertions`
- **Reconciliation (Alpha 2.3):** `POST /runs/{id}/reconcile`, `GET /runs/{id}/reconciliations`, `GET /reconciliations`
- **Simulator Proxy (Read-Only):** `GET /runs/{id}/simulator-state`
- **Operator Decisions (Alpha 2.4, Bearer Auth):** `POST /runs/{id}/effects/{effect_id}/approvals`, `POST .../revoke`, `GET .../approvals`, `GET .../authoritative`

---

## 8. Demonstration Walkthrough (Observed Results)

1. **Create Experiment (`POST /experiments`):** Created `"Portfolio Demo - Lost Response Fault"` with `scripted_create_resource`, `retry_limit: 1`, `use_idempotency_key: true`, and `drop_response_after_success` on attempt 1 -> `201 Created`.
2. **Start Run (`POST /experiments/{id}/runs`):** -> `201 Created`, `status: COMPLETED`, `passed: True`.
3. **Inspect Journals:** `GET /runs/{id}/events` returned `10` chronological events; `GET /runs/{id}/effects` returned attempt 1 (`UNKNOWN`) and attempt 2 (`CONFIRMED`).
4. **Verify Simulator State (`GET /runs/{id}/simulator-state`):** -> `200 OK`, `1` resource and `1` idempotency record (confirming idempotency prevented duplicate creation).
5. **Run Reconciliation (`POST /runs/{id}/reconcile`):** -> `200 OK`, `reconciled_count: 2`, both classified as `confirmed_applied`.
6. **Operator Decision (`POST /runs/{id}/effects/{id}/approvals`):**
   - Unauthenticated requests fail closed with `401 Unauthorized` (or `503 Service Unavailable` when `FORGE_OPERATOR_TOKEN` is unset).
   - On an `UNKNOWN` effect (`ab011fbc-1f2c-4749-92f8-726e527bc94c`, run `5212416e-aed8-4652-960f-f0fca1e1d820`) classified `confirmed_applied`, an authenticated `Bearer` request recorded `approve_skip` (`201 Created`, `actor_id: local-operator`) and was retrieved via `GET .../approvals/authoritative` (`200 OK`). Recording the decision does not execute retries or resume the run.
7. **Correctness Assertions (`GET /runs/{id}/assertions`):** -> `200 OK`, `exact_resource_count: True`.

---

## 9. Known Limitations & Non-Goals
- **Single-process execution lock:** `_ACTIVE_RUN_LOCK` is process-local (`--workers 1`).
- **No automated workload resumption:** `resume_interrupted_run()` intentionally raises `ResumptionNotSupportedError`; Alpha 2.4 records durable operator decisions only and does not execute retries or resume runs.
- **No automatic reconciliation:** Reconciliation is operator/API-triggered via `POST /runs/{id}/reconcile`.
- **Single-operator auth:** `FORGE_OPERATOR_TOKEN` is a local single-operator Bearer token (stored in browser `sessionStorage` at runtime), not multi-user JWT/RBAC.
- **Not exactly-once:** FORGE provides observability, idempotency-key reuse, and fencing where supported—not exactly-once execution against arbitrary external APIs.
=======
"# Forge" 
>>>>>>> 82594cfcfb972af9ce34adccd3a80a787b54c09d
