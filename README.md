# FORGE: Agent Side-Effect Reliability & Correctness Harness

**FORGE** is a harness engineering platform for testing, observing, and verifying the correctness of AI agents and scripted workloads when they interact with external systems under uncertain outcomes, such as post-commit response loss.

---

## 1. Problem Statement: Why External Side Effects Break Agent Reliability

When an LLM agent or workflow calls an external API to create a resource:

1. The external service may **commit** the resource.
2. The network or proxy may **drop the response** before the agent receives it.
3. The agent observes a timeout or error (`UNKNOWN` outcome) and may **retry**.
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

- **FORGE Backend (`backend/`):** FastAPI service owning experiment/run lifecycle, `ExecutionRunner`, `LogicalOperationTracker`, append-only `EventJournal` and `EffectJournal`, `LeaseHeartbeat` and ownership fencing, `ReconciliationService`, `OperatorApprovalService`, and `CorrectnessEngine`.
- **External Simulator (`simulator/`):** Independent FastAPI service simulating an external resource API with run-scoped isolation (`X-Forge-Run-Id`), idempotency keys, and lease-generation fencing (`sim_run_fences`).
- **PostgreSQL (`forge`, `forge_test`, `forge_simulator`):** Durable storage with PostgreSQL-enforced `CHECK`, `UNIQUE`, composite `FOREIGN KEY`, and `BEFORE UPDATE OR DELETE` append-only triggers.
- **Frontend (`frontend/`):** Dark, developer-focused React + TypeScript + Vite inspection UI with Overview, Experiments, Runs, Run Inspector, Reconciliation, and Simulator workspaces.

---

## 3. Technology Stack

- **Backend and Simulator:** Python, FastAPI, SQLAlchemy 2.x, Alembic, Pydantic v2, `psycopg` v3, `httpx`, `google-genai`
- **Database:** PostgreSQL 16 (Docker Compose)
- **Frontend:** React, TypeScript, Vite, TanStack React Query, Tailwind CSS, Lucide Icons

---

## 4. Prerequisites and Local Setup

- Docker Desktop
- WSL2 (Ubuntu)
- Python 3.12+
- Node.js 20+ and npm

### Environment Configuration

Copy `.env.example` to `.env` at the repository root and configure the required values:

```bash
cp .env.example .env
```

| Variable | Purpose |
|---|---|
| `DATABASE_URL` | Backend PostgreSQL URL |
| `SIMULATOR_DATABASE_URL` | Simulator PostgreSQL URL |
| `SIMULATOR_BASE_URL` | Simulator HTTP URL, typically `http://localhost:8001` |
| `GEMINI_API_KEY` | Optional Google Gemini API key for live LLM runs |
| `LLM_DEFAULT_PROVIDER` / `LLM_DEFAULT_MODEL` | Default LLM provider and model |
| `FORGE_OPERATOR_TOKEN` | Bearer token required for Alpha 2.4 operator approval endpoints |
| `CORS_ALLOWED_ORIGINS` | Allowed frontend origins |

Never commit `.env` or real API keys and operator tokens.

---

## 5. Database, Migrations and Running Services

The Docker Compose database credentials are for local development only. Do not reuse them in a production deployment.

1. **Start PostgreSQL:**

   ```bash
   docker compose up -d
   ```

2. **Run Alembic migrations for the backend and simulator:**

   ```bash
   cd backend && .venv-wsl/bin/alembic upgrade head
   cd ../simulator && .venv-wsl/bin/alembic upgrade head
   ```

3. **Start the simulator, backend, and frontend in separate terminals:**

   Simulator:

   ```bash
   cd simulator
   .venv-wsl/bin/uvicorn app.main:app --host 0.0.0.0 --port 8001
   ```

   Backend:

   ```bash
   cd backend
   .venv-wsl/bin/uvicorn app.main:app --host 0.0.0.0 --port 8000 --workers 1
   ```

   Frontend:

   ```bash
   cd frontend
   npm run dev -- --port 5173
   ```

---

## 6. Test Commands

Backend non-live test suite:

```bash
cd backend && .venv-wsl/bin/python -m pytest -m 'not live_llm' -v
```

Simulator test suite:

```bash
cd simulator && .venv-wsl/bin/python -m pytest -v
```

Frontend TypeScript check and production build:

```bash
cd frontend && npm run build
```

---

## 7. API Overview

- **Experiments and Runs:** `GET/POST /experiments`, `GET /experiments/{id}`, `POST /experiments/{id}/runs`, `GET /runs`, `GET /runs/{id}`
- **Journals and Assertions:** `GET /runs/{id}/events`, `GET /runs/{id}/effects`, `GET /runs/{id}/assertions`
- **Reconciliation (Alpha 2.3):** `POST /runs/{id}/reconcile`, `GET /runs/{id}/reconciliations`, `GET /reconciliations`
- **Simulator Proxy (Read-Only):** `GET /runs/{id}/simulator-state`
- **Operator Decisions (Alpha 2.4, Bearer Authentication):** Approval creation, revocation, listing, and authoritative approval retrieval under `/runs/{id}/effects/{effect_id}/approvals`

---

## 8. Demonstration Walkthrough

The following results were observed during the portfolio demonstration:

1. **Create Experiment:** Created `Portfolio Demo - Lost Response Fault` using `scripted_create_resource`, with `retry_limit: 1`, idempotency enabled, and `drop_response_after_success` on attempt 1. The API returned `201 Created`.
2. **Start Run:** The run returned `201 Created`, with `status: COMPLETED` and `passed: true`.
3. **Inspect Journals:** The event endpoint returned 10 chronological events. The effect journal showed attempt 1 as `UNKNOWN` and attempt 2 as `CONFIRMED`.
4. **Verify Simulator State:** The simulator-state endpoint returned `200 OK`, with one resource and one idempotency record. This demonstrated that idempotency-key reuse prevented duplicate resource creation in this scenario.
5. **Run Reconciliation:** The reconciliation endpoint returned `200 OK`, with two effects classified as `confirmed_applied`.
6. **Record an Operator Decision:**
   - Unauthenticated requests were rejected with `401 Unauthorized` when the operator token was configured.
   - An authenticated Bearer request recorded an `approve_skip` decision and returned `201 Created`.
   - The authoritative approval endpoint returned the recorded decision.
   - Recording an operator decision does not execute a retry or resume a run.
7. **Correctness Assertions:** The assertions endpoint returned `200 OK`, with `exact_resource_count: true`.

---

## 9. Known Limitations and Non-Goals

- **Single-process execution lock:** `_ACTIVE_RUN_LOCK` is process-local. The backend must run with one worker (`--workers 1`) for this Alpha implementation.
- **No automated workload resumption:** `resume_interrupted_run()` intentionally raises `ResumptionNotSupportedError`. Alpha 2.4 records durable operator decisions only. It does not execute retries or resume runs.
- **No automatic reconciliation:** Reconciliation is triggered explicitly through `POST /runs/{id}/reconcile`.
- **Single-operator authentication:** `FORGE_OPERATOR_TOKEN` is a local single-operator Bearer token, not a multi-user JWT/RBAC authentication system. The frontend stores the token in browser `sessionStorage` at runtime.
- **Not exactly-once execution:** FORGE provides observability, idempotency-key reuse, and fencing where supported. It does not guarantee exactly-once execution against arbitrary external APIs.

---

## 10. Project Status

FORGE Alpha demonstrates a full-stack approach to agent side-effect reliability through fault injection, durable execution evidence, reconciliation, correctness evaluation, and authenticated operator decisions.

It is an experimental reliability harness, not a production-ready distributed execution platform.
