# FORGE Alpha 2: Durable Execution and Recovery Architecture Design

**Status:** Proposed Design (Pending Approval)  
**Scope:** Architectural design for run-scoped simulator isolation, interrupted-run detection, and `SUBMITTED` effect recovery classification. No code or schema changes are included in this document.

---

## Legend: Fact vs. Proposal vs. Open Question
- **[FACT]** Verified directly in the current codebase.
- **[PROPOSAL]** Recommended Alpha 2 design decision.
- **[OPEN]** Unresolved question to confirm before implementation.

---

## 1. Run-Scoped Simulator Isolation

### Current State [FACT]
- `simulator/app/` stores `resources` and `idempotency_records` globally without a `run_id` column.
- `SimulatorAdapter.reset_simulator()` (`backend/app/adapters/simulator_adapter.py`) calls `POST /admin/reset`, wiping all simulator state before every run.
- `SimulatorAdapter.inspect_external_state()` calls `GET /admin/state`, returning all resources globally.

### Proposed Design [PROPOSAL]
1. **Header-based Run Identity:** `SimulatorAdapter` sends `X-Forge-Run-Id: <uuid>` on every `/resources`, `/admin/reset`, and `/admin/state` request.
2. **Simulator Schema:** Add `run_id: UUID` (nullable during migration backfill, non-null for new records) to `resources` and `idempotency_records` in `forge_simulator`.
   - Replace global unique constraint on `idempotency_records.idempotency_key` with composite unique constraint `uq_sim_run_idempotency_key` on `(run_id, idempotency_key)`.
3. **Scoped Endpoints:**
   - `POST /resources`, `GET /resources`, `GET /resources/{id}`: require `X-Forge-Run-Id` (400/422 if missing/invalid UUID) and filter by `run_id`.
   - `POST /admin/reset`: if `X-Forge-Run-Id` is provided, delete only records for that `run_id`. Retain global reset only when `X-Forge-Admin: true` AND `X-Forge-Allow-Global-Reset: true` (for test fixtures).
   - `GET /admin/state`: require `X-Forge-Run-Id` and return `resource_count`, `resources`, and `idempotency_record_count` scoped to that `run_id`.
4. **Migration Backfill:** Assign a sentinel UUID (e.g. `00000000-0000-0000-0000-000000000000`) to pre-existing simulator rows so historical data is preserved.

---

## 2. Interrupted-Run Detection

### Current State [FACT]
- `ExecutionRunner.run_experiment()` (`backend/app/execution/runner.py`) creates `Run(status="RUNNING")` and executes synchronously.
- If the process crashes, the `Run` remains `RUNNING` indefinitely.

### Proposed Design [PROPOSAL]
Do **not** blindly mark all `RUNNING` runs as `ERROR` on startup (that would race with other active workers). Instead:
1. **Worker Ownership & Lease:** Add `worker_id: str | None`, `lease_expires_at: datetime | None`, and `heartbeat_at: datetime | None` to `runs`.
2. **Lease Renewal:** During `ExecutionRunner.run_experiment()`, set `worker_id = <uuid>` and `lease_expires_at = now + 30s`, refreshing `heartbeat_at` / `lease_expires_at` between agent steps / retries.
3. **Stale-Run Detection:** A `RUNNING` run is genuinely stale **only when** `lease_expires_at < now()` (and `worker_id` is not the current active worker).
4. **Recovery Endpoint & Startup Check:**
   - On startup (and via `POST /runs/recover-stale`), a worker atomically claims stale runs using `UPDATE runs SET status = 'ERROR', ... WHERE status = 'RUNNING' AND lease_expires_at < now() RETURNING id`.
   - **[OPEN]** Should `POST /runs/{run_id}/recover` also be exposed for manual operator-triggered recovery of a specific run?

---

## 3. Effect Recovery Classification

### Current State [FACT]
- `Effect` transitions: `PROPOSED -> SUBMITTED -> CONFIRMED | FAILED | UNKNOWN`.
- `LogicalOperationTracker` (`backend/app/execution/operations.py`) refuses to resume runs with `SUBMITTED` effects.

### Proposed Design [PROPOSAL]
When recovering an interrupted run that has `Effect(status="SUBMITTED")`:
1. **Query Scoped Simulator State:** Call `GET /admin/state` with `X-Forge-Run-Id: <run_id>`.
2. **Classification Rules:**
   - **Confirmed externally (`CONFIRMED`):** If `effect.idempotency_key` is non-null and matches an `idempotency_record` in `forge_simulator` for that `run_id` (which stores the created `resource_id`), transition `SUBMITTED -> CONFIRMED` and set `external_resource_id`.
   - **Outcome unknown (`UNKNOWN`):** If `idempotency_key` is null, or no idempotency record exists, transition `SUBMITTED -> UNKNOWN` and record recovery evidence (`"reason": "interrupted_run_recovery"`).
   - **Never auto-mark `FAILED`:** Absence of a resource when `idempotency_key` is null does not prove the request wasn't in flight or rejected; mark `UNKNOWN` and let `CorrectnessEngine` evaluate actual external state.
   - **Duplicate identical operations:** Because `idempotency_key` is unique per `(run_id, logical_operation_id)`, matching by `idempotency_key` is unambiguous. Matching by `canonical_args` alone is **not** used for auto-confirmation because two distinct logical operations can share identical arguments.

---

## 4. Crash-Point Recovery Matrix (Points A–G)

| Crash Point | PostgreSQL (`forge`) | Simulator (`forge_simulator`) | What FORGE Knows | Auto-Recovery Safe? |
|---|---|---|---|---|
| **A. Before Effect persisted** | `Run=RUNNING`, no `Effect` | Empty for `run_id` | Run started, no effect recorded | Mark `Run=ERROR` |
| **B. After `PROPOSED`, before `SUBMITTED`** | `Effect=PROPOSED` | Empty for `run_id` | Request never sent | Mark `Effect=FAILED`, `Run=ERROR` |
| **C. After `SUBMITTED`, before HTTP sent** | `Effect=SUBMITTED` | Empty for `run_id` | Request may have been sent | **No** -> `Effect=UNKNOWN` (unless `idempotency_key` proves absent/present) |
| **D. After HTTP sent, before simulator commits** | `Effect=SUBMITTED` | Empty for `run_id` | Uncertain | **No** -> `Effect=UNKNOWN` |
| **E. After simulator commits, before response received** | `Effect=SUBMITTED` | Resource exists | Uncertain without inspection | **Only with `idempotency_key`** (`CONFIRMED`), else `UNKNOWN` |
| **F. After response received, before `CONFIRMED` committed** | `Effect=SUBMITTED` | Resource exists | Uncertain without inspection | **Only with `idempotency_key`** (`CONFIRMED`), else `UNKNOWN` |
| **G. After all effects resolved, before `Run=COMPLETED`** | `Effects` resolved, `Run=RUNNING` | Final state exists | All effects known | Safe to run `CorrectnessEngine` and finalize `Run` |

---

## 5. Concurrency Architecture

- **Current (`_ACTIVE_RUN_LOCK` in `runner.py:23`):** Protects a single Uvicorn process from overlapping runs. Does **not** protect across multiple processes (`--workers > 1`).
- **With Run-Scoped Simulator Isolation:** Multiple runs no longer clobber each other's simulator state.
- **Alpha 2 Recommendation:** Keep `_ACTIVE_RUN_LOCK` (or replace with a PostgreSQL advisory lock `pg_try_advisory_lock(hashtext(run_id))` per run) so two workers cannot execute the *same* `run_id` simultaneously, while allowing *different* `run_id`s to run concurrently once simulator isolation is live.

---

## 6. Database and Migration Design

- **FORGE (`forge` DB) — Necessary:**
  - `runs`: add `worker_id (String, nullable)`, `lease_expires_at (DateTime(tz), nullable)`, `heartbeat_at (DateTime(tz), nullable)`.
  - `effects`: no status enum change needed (`PROPOSED`, `SUBMITTED`, `UNKNOWN`, `CONFIRMED`, `FAILED` already exist).
- **Simulator (`forge_simulator` DB) — Necessary:**
  - `resources`: add `run_id (UUID, non-null after backfill)` + index on `run_id`.
  - `idempotency_records`: add `run_id (UUID, non-null after backfill)` + unique constraint on `(run_id, idempotency_key)`.
  - `GET /admin/state`: include `idempotency_records` summary (`idempotency_key`, `resource_id`) so FORGE recovery can correlate `SUBMITTED` effects.

---

## 7. Testing Strategy

- **Ordinary Integration Tests (`pytest`):**
  - Run isolation: two `run_id`s create/reset/inspect resources independently.
  - Duplicate & conflicting `idempotency_key` scoped per `run_id`.
  - Stale-run detection: `Run(status="RUNNING", lease_expires_at=past)` is recovered; active lease is untouched.
  - Effect recovery classification (`SUBMITTED -> CONFIRMED` with `idempotency_key`, `SUBMITTED -> UNKNOWN` without).
- **Subprocess / Crash-Injection Tests:**
  - Spawn a child Python/Uvicorn process executing `run_experiment()` with a `threading.Event` / fault hook that calls `os._exit(1)` at crash points C, E, and G, then run recovery from the parent process and assert final DB + simulator state.

---

## 8. Guarantees and Limitations

| Guarantee | Controlled Simulator | Arbitrary External API |
|---|---|---|
| Run-scoped state isolation | **Yes** (via `X-Forge-Run-Id`) | **No** |
| Post-crash `CONFIRMED` recovery | **Yes**, when `idempotency_key` is enabled | **Only** if API supports idempotency + lookup |
| Conservative `UNKNOWN` classification | **Yes** | **Yes** |
| Exactly-once execution | **No** (impossible across HTTP boundary) | **No** |

---

## 9. Implementation Roadmap (Incremental, No New Infrastructure)

1. **Milestone A2.1 — Run-Scoped Simulator Isolation:** `forge_simulator` migration, `X-Forge-Run-Id` header in `SimulatorAdapter`, scoped `/resources` and `/admin/*`.
2. **Milestone A2.2 — Lease & Stale-Run Detection:** `runs` lease columns, heartbeat updates, atomic stale-run recovery.
3. **Milestone A2.3 — `SUBMITTED` Effect Recovery Classification:** Correlate `idempotency_key` against scoped `/admin/state`, transition `SUBMITTED -> CONFIRMED | UNKNOWN`.
4. **Milestone A2.4 — Crash-Injection Subprocess Tests & UI Surfacing:** `os._exit(1)` crash tests + recovery badge in `RunInspectionPage`.

---

## 10. Learning Report (Key Concepts)

1. **Why a database transaction cannot make an HTTP request atomic:** PostgreSQL can roll back your local tables, but it cannot "un-send" an HTTP request that already reached another server.
2. **Why `SUBMITTED` is ambiguous after a crash:** You know you *tried* to send the request, but you don't know if it arrived, failed, or succeeded before your process died.
3. **Why idempotency is not exactly-once:** Idempotency means *retrying* produces the same result on the server; it does not prevent the network from dropping the response.
4. **Why run isolation matters:** Without `run_id` namespaces, a new run calling `/admin/reset` erases the evidence of an earlier crashed run.
5. **Why recovery requires evidence, not blind retries:** Retrying without checking external state can turn an uncertain outcome into a guaranteed duplicate side effect.
