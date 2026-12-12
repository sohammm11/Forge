# FORGE — System Architecture (`ARCHITECTURE.md`)

**Style:** Modular Monolith (Python + FastAPI + PostgreSQL) + Separate Simulated External Service over a real HTTP boundary.  
**Postponed:** React Frontend, Reconciliation Engine, Redis, Kafka, Kubernetes.

---

## 1. High-Level Architecture

FORGE is split into **two separate HTTP processes** during local runs so that network failures and external state are realistic—not faked inside a single Python function:

```text
+-------------------------------------------------------------------+
|                      FORGE Control & Engine                       |
|                  (FastAPI + CLI + PostgreSQL)                     |
|                                                                   |
|  +-----------------+      +------------------------------------+  |
|  |  API / CLI      | ---> |  Experiment Runner                 |  |
|  |  (Control Plane)|      |  - Runs scripted workload (M1)     |  |
|  +-----------------+      |  - Runs LLM agent loop (M2)        |  |
|                           +-----------------+------------------+  |
|                                             |                     |
|                                             v                     |
|                           +------------------------------------+  |
|                           |  Fault-Injecting Tool Adapter      |  |
|                           |  - Intercepts outbound HTTP calls  |  |
|                           |  - Applies fault rules (e.g. drop) |  |
|                           |  - Logs Events & Effect claims    |  |
|                           +-----------------+------------------+  |
|                                             |                     |
|  +-----------------+      +-----------------v------------------+  |
|  |  Correctness    | <--- |  PostgreSQL                        |  |
|  |  Engine         |      |  (experiments, runs, events,       |  |
|  |  - Queries sim  |      |   effects, assertion_results)      |  |
|  |    state        |      +------------------------------------+  |
|  |  - Evaluates    |                                              |
|  |    invariants   |                                              |
|  +--------+--------+                                              |
+-----------|-------------------------------------------------------+
            |                     ^
            |  Real HTTP Boundary | (1) Tool call / fault
            v                     | (2) Independent state inspection
+-------------------------------------------------------------------+
|              Simulated External Service (Test Fixture)            |
|                 (Separate FastAPI App + Own Storage)              |
|                                                                   |
|  - POST /resources          (creates resource, optional idemp key)|
|  - GET  /admin/state        (returns true external state)         |
|  - POST /admin/reset        (clears state between runs)           |
+-------------------------------------------------------------------+
```

---

## 2. Why This Boundary Matters (Beginner Explanation)

If the simulator lived inside the same Python class as the runner, "dropping a response" would just be an `if` statement faking an error. By putting the **Simulated External Service** in its own FastAPI app over HTTP:
1. The **Fault-Injecting Adapter** sends a real HTTP `POST /resources` request.
2. The simulator actually receives it, commits resource `101` to its storage, and sends back `200 OK`.
3. The adapter receives that `200 OK`, **deliberately discards it** (according to the experiment's fault config), and raises a `TimeoutError` to the caller.
4. Neither the runner nor the LLM knows the request succeeded. If it retries, the simulator receives a second HTTP request and creates resource `102`.
5. Afterward, the **Correctness Engine** calls `GET /admin/state` on the simulator—bypassing the fault adapter—to see what *actually* happened in the outside world.

---

## 3. Core Modules (Inside `forge/backend/app/`)

Keep modules small and explicit. Do not create empty placeholder directories.

1. **`api/` (Control Plane):**
   * Exposes REST endpoints (`GET /health`, `POST /experiments`, `GET /experiments/{id}`, `POST /experiments/{id}/runs`, `GET /runs/{id}`, `GET /runs/{id}/events`, `GET /runs/{id}/effects`, `GET /runs/{id}/assertions`).
   * Reads and writes exclusively to PostgreSQL. Zero hardcoded responses. (CLI is postponed.)

> [!IMPORTANT]
> **Alpha Deployment Constraint:** Alpha requires **one backend process, one Uvicorn worker (`--workers 1`), and sequential experiment execution**. Because the simulator uses shared global state (`/admin/reset`, `/admin/state`), FORGE uses an in-process `threading.Lock` (`409 Conflict` on contention) and provides no distributed concurrency guarantees.

2. **`execution/` (Experiment Runner):**
   * Orchestrates a single `Run`: resets simulator state (`POST /admin/reset`), runs the workload (scripted in Milestone 1, LLM tool-calling loop in Milestone 2), and triggers the Correctness Engine when the workload finishes.

3. **`faults/` & `adapters/` (Fault-Injecting Tool Adapter):**
   * Wraps `httpx` calls to the simulator.
   * Evaluates fault rules per tool call:
     * `none`: pass through normally.
     * `drop_response_after_success`: forward request to simulator, wait for `200 OK`, discard response, raise `TimeoutError`.
     * `fail_before_send`: raise `ConnectionError` without contacting simulator.
   * Records every observation in the **Event Journal** and every external-mutation attempt in the **Effect Journal**.

4. **`journals/` (Event & Effect Persistence):**
   * **Event Journal:** Append-only log of what FORGE observed (`RUN_STARTED`, `REQUEST_SENT`, `RESPONSE_DROPPED`, `RETRY_STARTED`, `RUN_FINISHED`).
   * **Effect Journal:** Tracks each intended external side effect (`PROPOSED` → `SUBMITTED` → `UNKNOWN` / `CONFIRMED`).

5. **`verification/` (Correctness Engine):**
   * Runs after execution completes.
   * Queries the simulator's `GET /admin/state` endpoint to get ground truth.
   * Evaluates invariants (e.g., `resource_count == 1`).
   * Writes pass/fail and evidence JSON (expected vs. actual state, event IDs, effect IDs) into `assertion_results`.

---

## 4. Data Flow: Milestone 1 ("Lost Response + Retry")

1. **Setup:** User creates an `Experiment` (`fault: drop_response_after_success`, `retry_limit: 1`, `expected_count: 1`). Saved to `experiments` table.
2. **Start Run:** Runner creates a `Run` (`status: RUNNING`) in `runs`, resets simulator via `POST /admin/reset`, and logs `RUN_STARTED`.
3. **Attempt 1:** Workload calls `create_resource()`.
   * Effect `eff_1` created as `PROPOSED` → `SUBMITTED`.
   * Adapter sends `POST /resources` → Simulator creates `id=101` and returns `200 OK`.
   * Adapter drops the response, logs `RESPONSE_DROPPED`, updates `eff_1` to `UNKNOWN`, and raises `TimeoutError`.
4. **Attempt 2 (Naive Retry):** Workload catches `TimeoutError` and retries `create_resource()`.
   * Effect `eff_2` created as `PROPOSED` → `SUBMITTED`.
   * Adapter sends `POST /resources` (no fault on attempt 2) → Simulator creates `id=102` and returns `200 OK`.
   * Adapter logs `TOOL_CALL_COMPLETED`, updates `eff_2` to `CONFIRMED`.
5. **Verification:** Correctness Engine calls `GET /admin/state` → sees `[101, 102]` (count = `2`).
   * Invariant `count == 1` fails.
   * Writes `FAIL` + evidence to `assertion_results`.
   * Marks `Run` as `COMPLETED` (with `passed = false`).
6. **Fix & Re-run:** When the workload passes an `Idempotency-Key` header (and simulator honors it), Attempt 2 returns the cached `101` instead of creating `102`. Verification sees count = `1` → `PASS`.


## Alpha 2.1: Run-Scoped Simulator Isolation
- `SimulatorAdapter` sends `X-Forge-Run-Id: <run_id>` on all `/resources`, `/admin/reset`, and `/admin/state` requests.
- Simulator endpoints require `X-Forge-Run-Id` and scope all queries, creations, and resets to that run's namespace.
- **Remaining limitation:** `_ACTIVE_RUN_LOCK` and single-worker (`--workers 1`) execution remain in place until lease-based interrupted-run detection (A2.2) is implemented.

## Alpha 2.2: Lease-Based Interrupted-Run Detection
- `ExecutionRunner` assigns a `worker_id` and 30s `lease_expires_at` (`DEFAULT_LEASE_DURATION_SECONDS = 30.0`, `DEFAULT_HEARTBEAT_INTERVAL_SECONDS = 10.0`), renewing via `renew_run_lease()`.
- `recover_stale_runs()` (`POST /runs/recover-stale`) atomically claims expired `RUNNING` runs (`lease_expires_at < now()`), marks them `ERROR`, and appends `RUN_INTERRUPTED` without touching `effects` or resetting the simulator.
- **What leases guarantee:** Two recovery workers cannot claim the same stale run; active runs with valid leases are not falsely marked stale.
- **What leases do not guarantee:** A lease cannot prevent an in-flight HTTP request from completing on the simulator after a process crash, nor does it automatically reconcile `SUBMITTED` effects (A2.3).

## Alpha 2.2.1: Heartbeat Lifecycle & Write Fencing
- `acquire_run_lease()` atomically increments `lease_generation` using PostgreSQL `func.now()`.
- `renew_run_lease()` requires `(worker_id, lease_generation)` and `lease_expires_at >= func.now()`.
- `LeaseHeartbeat` runs a daemon thread with independent `SessionLocal` sessions, setting `lease_lost_event` on failure and joining in `finally`.
- `EventJournal`, `EffectJournal`, `_persist_run_error()`, and `SimulatorAdapter` fence all writes/dispatches on `(worker_id, lease_generation)`.

## Alpha 2.2.2: Complete Ownership Fencing
- `ExecutionRunner` calls `SimulatorAdapter.register_fence()` (`POST /admin/fence`) immediately after `acquire_run_lease()` and before `reset_simulator()` or workload execution.
- `POST /admin/reset` is fenced by `X-Forge-Lease-Generation`.
- `CorrectnessEngine.evaluate_exact_resource_count()` validates `(worker_id, lease_generation, status='RUNNING', lease_expires_at >= now())` at the PostgreSQL write boundary before committing `AssertionResult`.
- **Cross-database boundary:** Backend lease acquisition (`forge` DB) and simulator fence registration (`forge_simulator` DB) are two separate operations; if registration fails, the workload never starts and the run is marked `ERROR`.
