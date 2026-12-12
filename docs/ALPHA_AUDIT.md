# FORGE Alpha Architecture & Reliability Audit

**Date:** 2026-12-11  
**Scope:** Full-stack read-only technical audit of FORGE Alpha (`backend/`, `simulator/`, `frontend/`, `docs/`, and test suites).  
**Verified Test Baseline:** Backend non-live `101 passed, 2 deselected`; Simulator `12 passed`; Live Gemini `2 passed` (previously verified); Frontend `npm run build` `0 errors`; 10-step E2E CDP browser verification `SUCCESS` (`0` console errors).

---

## 1. Executive Summary

FORGE Alpha successfully demonstrates its core thesis: **an agent or workload can observe a failure/timeout while an external system has actually committed a side effect**, and FORGE independently inspects external state to detect the resulting correctness violation.

However, FORGE Alpha is **not production-ready** for multi-user, multi-worker, or distributed workloads. Its durability, concurrency, and reproducibility guarantees are intentionally scoped to a **single-process, single-worker (`--workers 1`) local research harness**.

---

## 2. Actual Architecture and Execution Flow

```text
Frontend (React/Vite :5173)
   │  HTTP (CORS allowlisted)
   ▼
FORGE Backend (FastAPI :8000, --workers 1)
   ├── POST /experiments ──► PostgreSQL (forge.experiments)
   └── POST /experiments/{id}/runs
         │  acquires in-process _ACTIVE_RUN_LOCK (409 if held)
         ├── ExecutionRunner.run_experiment()
         │     ├── Creates Run (RUNNING) + EventJournal + EffectJournal
         │     ├── SimulatorAdapter.reset_simulator() ──► POST /admin/reset
         │     ├── Workload:
         │     │     ├── ScriptedCreateResourceWorkload (deterministic retries)
         │     │     └── LLMAgentWorkload (GeminiProvider, AFC disabled, ToolDispatcher)
         │     ├── LogicalOperationTracker (resolves logical_operation_id & attempt)
         │     ├── SimulatorAdapter.create_resource() ──► POST /resources (retries=0)
         │     └── CorrectnessEngine.evaluate_exact_resource_count() ──► GET /admin/state
         └── Persists Run (COMPLETED | ERROR, passed: bool | None)
```

---

## 3. Component-by-Component Audit

| Component | Implementation | Key Strength | Key Limitation |
|---|---|---|---|
| **API (`backend/app/api/`)** | `experiments.py`, `runs.py`, `health.py` | Batched SQL aggregations (no N+1); `409` on lock contention | Synchronous `POST /runs` blocks HTTP worker |
| **Runner (`runner.py`)** | `ExecutionRunner` + `_ACTIVE_RUN_LOCK` | Incremental commits; `_persist_run_error` fresh-session fallback | Process-local `threading.Lock` only |
| **Operation Tracker (`operations.py`)** | `LogicalOperationTracker` | Deterministic `UNKNOWN` recovery by canonical args | Ambiguous multiple `UNKNOWN`s cannot auto-associate |
| **Adapter (`simulator_adapter.py`)** | `SimulatorAdapter` (`retries=0`) | Conservative `UNKNOWN` on timeout, 5xx, 3xx, bad JSON/ID | Only `drop_response_after_success` fault implemented |
| **LLM (`gemini_provider.py`, `llm_workload.py`)** | `GeminiProvider` + `LLMAgentWorkload` | AFC disabled; `FinishReason.STOP` enforced; `UNKNOWN` blocks further creates | Single provider (`gemini`) |
| **Verification (`engine.py`)** | `CorrectnessEngine` | Inspects `/admin/state` directly, never trusts Event Journal | Only `exact_resource_count` assertion implemented |
| **Simulator (`simulator/app/`)** | Independent FastAPI + `forge_simulator` DB | Real HTTP boundary; `Idempotency-Key` + `request_hash` `409` | Global shared state (no per-run namespaces) |
| **Frontend (`frontend/src/`)** | React + TS + Vite + TanStack Query | 100% real API data; `UNKNOWN` clearly distinguished from `FAILED` | No auto-polling while a run is executing |

---

## 4. Critical Correctness Risks

1. **[High] Process Crash Between External Commit and Effect Transition (`backend/app/adapters/simulator_adapter.py`)**
   - **Why it matters:** If the backend process crashes after `POST /resources` commits on the simulator but before FORGE transitions the `Effect` from `SUBMITTED` to `CONFIRMED`/`UNKNOWN`, the `Effect` remains `SUBMITTED`.
   - **Concrete scenario:** Power loss or `SIGKILL` during `create_resource()`. On restart, `Run` is stuck `RUNNING` and `Effect` is `SUBMITTED`; FORGE refuses to resume it, requiring manual inspection.
   - **Remediation (P1):** Add a startup/inspection check that surfaces stale `RUNNING` runs and `SUBMITTED` effects explicitly.

2. **[Medium] Global Simulator State Prevents Concurrent Runs (`backend/app/execution/runner.py:23`, `simulator/app/`)**
   - **Why it matters:** `_ACTIVE_RUN_LOCK` only protects a single Uvicorn worker (`--workers 1`).
   - **Concrete scenario:** Running `uvicorn --workers 2` allows two concurrent runs to call `/admin/reset` and overwrite each other's simulator state.
   - **Remediation (P1/P3):** Add per-run simulator namespaces/tenants (`X-Forge-Run-Id`) when moving beyond Alpha.

3. **[Medium] Event Immutability Enforced at ORM Level Only (`backend/app/database/models.py`)**
   - **Why it matters:** `before_update` and `before_delete` listeners raise `ImmutableEventError` for ORM operations, but raw SQL `UPDATE`/`DELETE` against PostgreSQL is not blocked.
   - **Remediation (P2):** Add PostgreSQL `BEFORE UPDATE OR DELETE` trigger on `events` if tamper-evident auditability is required.

---

## 5. Reliability Limitations

- **No Automatic Reconciliation:** `UNKNOWN` effects stay `UNKNOWN` forever; FORGE detects and reports them but does not reconcile them against the simulator.
- **No Interrupted Run Recovery:** Runs left `RUNNING` with `SUBMITTED` effects cannot be resumed.
- **Synchronous Execution:** `POST /experiments/{id}/runs` holds the HTTP connection open for the entire run duration (up to `llm_timeout_seconds * max_steps`).

---

## 6. Database and Concurrency Findings

- **Foreign Keys:** All foreign keys (`runs.experiment_id`, `events.run_id`, `effects.run_id`, `assertion_results.run_id`) use `ON DELETE RESTRICT`, protecting historical evidence.
- **Constraints:** `ck_effects_attempt_positive` (`attempt >= 1`) and `uq_effects_run_op_attempt` (`(run_id, logical_operation_id, attempt)`) are enforced in PostgreSQL.
- **Pagination & Aggregations:** `GET /experiments` uses batched `GROUP BY` and `DISTINCT ON` (no N+1). `GET /runs` computes global `total`, `passed_count`, and `failed_count` via SQL `func.count`.

---

## 7. Frontend Findings

- **Real Data Only:** All 5 pages (`OverviewPage`, `ExperimentsPage`, `CreateExperimentPage`, `ExperimentDetailPage`, `RunInspectionPage`) fetch exclusively from the FastAPI backend.
- **Clear Separation of Statuses:** `Run.status` (`COMPLETED`/`ERROR`) and `Run.passed` (`PASSED`/`FAILED`) are displayed independently.
- **Honest `UNKNOWN` UX:** `RunInspectionPage` renders an explicit amber warning banner explaining that `UNKNOWN` means the external outcome is uncertain, not failed.

---

## 8. Test Coverage Gaps

- **Covered:** Scripted retries, `UNKNOWN` classification (timeout, 5xx, 3xx, malformed JSON, missing ID), `409`/`422` client errors, lock contention (`409` + simulator state unchanged + error-path release), list pagination/aggregations/CORS, and deterministic LLM agent loops.
- **Gaps:**
  - No automated multi-process (`--workers 2`) failure test (by design, unsupported in Alpha).
  - No automated test for `SIGKILL`/process crash leaving a `SUBMITTED` effect (tested via manual DB setup in `test_interrupted_run_with_submitted_effect_rejected`).
  - No automated frontend unit/Playwright suite committed to `frontend/` (verified via standalone CDP script).

---

## 9. Production-Readiness Assessment

| Category | Status | Severity | Requirement to Improve |
|---|---|---|---|
| **Correctness** | Solid for Alpha | Medium | Per-run simulator isolation |
| **Durability** | Incremental commits | High | Crash-recovery / reconciliation worker |
| **Fault Tolerance** | Conservative `UNKNOWN` | Medium | Additional fault types (latency, partial writes) |
| **Reproducibility** | Strong for scripted; LLM is nondeterministic | Medium | Persist model response metadata / seed |
| **Observability** | Event + Effect + Assertion journals | Low | Structured JSON logging + trace IDs |
| **Security** | Env secrets, URL allowlist, CORS allowlist | Low | AuthN/AuthZ before multi-user deployment |
| **Scalability** | Single-worker only | High | Async job queue + run-scoped simulator |
| **Testability** | 101 backend + 12 simulator tests | Low | Commit frontend E2E tests |
| **Maintainability** | Clean modular separation | Low | Keep `runner.py` and `llm_workload.py` decoupled |

---

## 10. Prioritized Remediation Roadmap

- **P0 (Correctness / Data Integrity):** None currently open for single-worker Alpha.
- **P1 (Essential Reliability):** Surface stale `RUNNING` / `SUBMITTED` runs on startup; add run-scoped simulator isolation (`run_id` namespace) to remove the global reset bottleneck.
- **P2 (Reproducibility & Observability):** Add PostgreSQL `events` immutability trigger; record resolved LLM model version and token usage in `RUN_COMPLETED` / `LLM_RESPONSE_RECEIVED`.
- **P3 (Scale & Usability):** Background job execution for `POST /runs` with polling/SSE in the frontend; manual reconciliation UI action.

---

## 11. Features That Should NOT Be Built Yet

- User authentication / multi-tenancy / billing.
- Automatic reconciliation loops (build manual inspection/reconciliation first).
- Distributed workflow orchestration (Temporal/Kafka/Redis) — premature before single-node run-scoped isolation.

---

## 12. Five Key Engineering Lessons from This Audit

1. **At-Least-Once Execution vs. Exactly-Once Myth:** In distributed systems, you cannot guarantee "exactly-once" delivery across a network boundary. If a response is lost, the client must either retry (at-least-once) or stop and investigate.
2. **Idempotency Is a Server Contract, Not a Client Wish:** Sending an `Idempotency-Key` only prevents duplicates if the *external server* enforces it atomically (like `forge_simulator` does with PostgreSQL unique constraints + `request_hash`). Arbitrary third-party APIs may ignore it.
3. **Why `UNKNOWN` Is Not `FAILED`:** Treating a timeout as `FAILED` causes agents to blindly retry and create duplicate side effects (e.g. double refunds). `UNKNOWN` forces the harness to stop and inspect external state.
4. **Event Journaling vs. Event Sourcing:** FORGE uses an *Event Journal* (an append-only log of what happened for debugging) alongside a relational *Effect Journal* (current state of each side effect). It does not replay events to reconstruct state (Event Sourcing).
5. **Deterministic Replay vs. Reproducible Experiments:** Scripted workloads are deterministic, whereas LLM workloads are inherently nondeterministic. Recording the prompt, model, tool calls, and external state makes an LLM experiment *observable and comparable*, even when outputs vary.
