# FORGE Alpha 2.3: Interrupted Effect Classification and Reconciliation Design

**Status:** Proposed Design (Pending Architectural Review)  
**Scope:** Documentation only. No application code, models, migrations, tests, or configuration are modified.

---

## 1. Idempotency Key Enforcement
- **[VERIFIED CURRENT BEHAVIOR]** `simulator/app/routes.py:68-76` accepts `POST /resources` *without* `Idempotency-Key` (`idempotency_key: str | None`), committing `SimResource` without a `SimIdempotencyRecord`. `SimulatorAdapter.create_resource()` (`backend/app/adapters/simulator_adapter.py:185-188`) omits `Idempotency-Key` when `use_idempotency_key=False`.
- **[PROPOSED DESIGN]** Alpha 2.3 **continues to allow** unkeyed requests (needed to test naive-retry duplicate bugs), and does **not** add a `NOT NULL` DB constraint on `effects.idempotency_key`.
- **Unkeyed Effects Rule:** Any `SUBMITTED` or `UNKNOWN` effect with `idempotency_key IS NULL` is **always** classified `ambiguous` (never `confirmed_not_applied`).

---

## 2. Run Status Transition, Resumption & Exclusion
- **[VERIFIED CURRENT BEHAVIOR]** `acquire_run_lease()` (`backend/app/execution/runner.py:38-63`) requires `Run.status == 'RUNNING'`.
- **[PROPOSED DESIGN]**
  - **Eligible for resumption:** Only `Run.status == 'ERROR'` (interrupted runs) where reconciliation has completed (`reconciling_worker_id IS NULL`) and **no** unresolved `SUBMITTED`/`UNKNOWN` effects block continuation. `COMPLETED` runs **never** resume.
  - **Resumption (`ERROR -> RUNNING`):** An explicit resumption transaction locks `runs` (`FOR UPDATE`), verifies `Run.status == 'ERROR'`, `(reconciling_worker_id IS NULL OR reconciling_expires_at < func.now())`, and no unresolved blocking effects, then transitions `ERROR -> RUNNING`, increments `runs.lease_generation = runs.lease_generation + 1`, assigns `worker_id` + `lease_expires_at`, and commits.
  - **Before resumed workload executes:** The worker calls `POST /admin/fence` with the new `lease_generation` (fencing any expired reconciler or prior worker) before any new `POST /resources`.

---

## 3. Reconciliation Lease Lifecycle (TX 1)
- **New `runs` columns:** `reconciling_worker_id (UUID | None)`, `reconciling_token (UUID | None)`, `reconciling_expires_at (DateTime(tz) | None, indexed)`.
- **TX 1:** Lock `runs` (`FOR UPDATE`) -> verify `Run.status IN ('ERROR', 'COMPLETED')`, `(reconciling_worker_id IS NULL OR reconciling_expires_at < func.now())`, `(worker_id IS NULL OR lease_expires_at < func.now())` -> increment `runs.lease_generation = runs.lease_generation + 1` -> set `reconciling_worker_id`, `reconciling_token = uuid4()`, `reconciling_expires_at = func.now() + 30s` -> commit & release lock.
- **Heartbeat & Deadline:** `30s` lease, `10s` heartbeat, `25s` hard deadline.
- **Conditional Heartbeat Renewal:**
  ```sql
  UPDATE runs
  SET reconciling_expires_at = func.now() + interval '30 seconds'
  WHERE id = :run_id
    AND reconciling_worker_id = :wid
    AND reconciling_token = :tok
    AND lease_generation = :gen
    AND reconciling_expires_at >= func.now()
    AND status IN ('ERROR', 'COMPLETED');
  ```
  If `rowcount != 1`, abort HTTP inspection and do not execute TX 2.

---

## 4. Simulator Fencing & Inspection Contract
- **[VERIFIED CURRENT BEHAVIOR]** `_enforce_lease_fence()` (`simulator/app/routes.py:26-54`) locks `sim_run_fences(run_id)` first in the same transaction as `POST /resources` and `POST /admin/fence`, guaranteeing no lower-generation request can commit after a higher-generation fence commits.
- **[PROPOSED DESIGN]**
  - Add `GET /admin/idempotency/{idempotency_key}` (`REPEATABLE READ`) returning `{idempotency_key, request_hash, resource_id, resource_exists, resource_run_id, max_fence_generation}` (or `404` + `max_fence_generation`).
  - Extend `GET /admin/state` with `snapshot_id`, `max_fence_generation`, `total_records`, `has_more`, `next_offset`, and `idempotency_records`.

---

## 5. Canonical Request Hashing Contract
- **[REQUIRED FUTURE IMPLEMENTATION]** Both backend (`EffectJournal.transition(..., SUBMITTED)`) and simulator (`_hash_create_payload()`) compute:
  - `json.dumps({"resource_type": rt.strip(), "data": data or {}}, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False)` -> UTF-8 -> lowercase hex `SHA-256`.
- Persisted on `Effect.request_hash` (alongside `submitted_by_worker_id` and `submitted_lease_generation`) at `PROPOSED -> SUBMITTED` *before* HTTP dispatch.

---

## 6. `FAILED` and `CONFIRMED` Semantics (Tied to Simulator Paths)
- `ConnectError`: side effect **impossible** (pre-send).
- `HTTP 400` / `HTTP 422`: side effect **impossible** (FastAPI/Pydantic validation before `create_resource()`).
- `HTTP 409`: distinguish a **verified idempotency-key payload conflict** (where `GET /admin/idempotency/{key}` confirms `record.request_hash != effect.request_hash` -> `conflicting_evidence`) from other `409` responses (e.g. stale lease generation or non-idempotency conflict -> `ambiguous` until inspected, or `confirmed_not_applied` if absent post-fence).
- `HTTP 5xx` / `Timeout` / `Malformed 201`: classified `UNKNOWN`, side effect **possible/unknown**.
- `CONFIRMED`: historical 200/201 confirmation is **never** downgraded if a later audit inspection is `unable_to_inspect`; only `resource missing / hash mismatch / wrong run` records `conflicting_evidence`.

---

## 7. Retry Identity Contract
- Retrying the same intended operation preserves `logical_operation_id`, increments `attempt`, and reuses `idempotency_key` (if enabled) with the **same** `request_hash`.
- **Payload correction:** Changing `resource_type` or `data` produces a **different** `request_hash`; it must **never** reuse the old `idempotency_key` (which would trigger `409 Conflict`) and must instead be created as a **new** `logical_operation_id` (or explicitly operator-authorized).

---

## 8. Append-Only `effect_reconciliations` Schema & TX 2 (11 Steps)
- **Table:** `id (UUID PK)`, `effect_id (FK -> effects.id RESTRICT)`, `run_id (FK -> runs.id RESTRICT)`, `attempt_num (Int, CHECK >= 1, UNIQUE(effect_id, attempt_num))`, `reconciling_token (UUID)`, `reconciliation_generation (Int)`, `original_effect_status (String(32))`, `logical_operation_id (UUID)`, `submitted_lease_generation (Int | None)`, `idempotency_key (String(255) | None)`, `expected_request_hash (String(64) | None)`, `observed_request_hash (String(64) | None)`, `observed_resource_id (UUID | None)`, `resource_exists (Bool | None)`, `observed_fence_generation (Int | None)`, `snapshot_id (UUID | None)`, `snapshot_complete (Bool)`, `inspector_used (String(64))`, `inspector_version (String(32))`, `decision_rule_version (String(32))`, `classification (String(32) CHECK)`, `reason (Text)`, `evidence_observed (JSONB)`, `inspected_at (DateTime(tz))`, `created_at (DateTime(tz))`.
- **Immutability:** PostgreSQL `BEFORE UPDATE OR DELETE` trigger + SQLAlchemy ORM listeners.
- **TX 2 (11 Steps) & Concurrency-Safe Attempt Allocation:** (1) Lock `runs` `FOR UPDATE` -> (2) Verify `reconciling_worker_id`, `reconciling_token`, `lease_generation`, `reconciling_expires_at >= func.now()` -> (3) Verify `Run.status IN ('ERROR', 'COMPLETED')` -> (4) Lock target `effects` rows in deterministic `ORDER BY id FOR UPDATE` -> (5) Verify expected `Effect.status` -> (6) Allocate `attempt_num = COALESCE(MAX(attempt_num), 0) + 1` per `effect_id` (serialized by `runs` + `effects` `FOR UPDATE` locks and enforced by `UNIQUE(effect_id, attempt_num)`; any concurrent reconciler is blocked at step 1 or rejected at step 2) -> (7) Insert `effect_reconciliations` -> (8) Apply only permitted metadata updates (never mutate `Effect.status`) -> (9) Update run continuation/resumption eligibility -> (10) Clear `reconciling_* = NULL` -> (11) Commit.

---

## 9. Complete Deterministic Decision Matrix

| Effect Status | Case / Evidence | Classification | Retry Current? | Proceed Next? | Resume Run? | Manual? |
|---|---|---|---|---|---|---|
| `PROPOSED` | Pre-`SUBMITTED` invariant holds (`submitted_lease_generation IS NULL`, `request_hash IS NULL`, no `HTTP_REQUEST_SUBMITTED` event) | `confirmed_not_applied` | Yes (same op) | **No** | Yes | No |
| `PROPOSED` | Pre-`SUBMITTED` invariant cannot be established | `ambiguous` | No | No | No | Yes |
| `SUBMITTED` | Key + hash match + resource exists | `confirmed_applied` | No | Yes | Yes | No |
| `SUBMITTED` | Key + hash mismatch / orphaned / wrong run | `conflicting_evidence` | No | No | No | Yes |
| `SUBMITTED` | Key + absent + fence > submitted_gen + complete | `confirmed_not_applied` | Operator-approved | No | Operator-approved | Yes |
| `SUBMITTED` | No key / unavailable hash / fence <= gen | `ambiguous` | No | No | No | Yes |
| `SUBMITTED` | Simulator unavailable / incomplete snapshot | `unable_to_inspect` | No | No | No | Retry inspect |
| `UNKNOWN` | Key + hash match + resource exists | `confirmed_applied` | No (`UNKNOWN` kept) | Yes | Yes | No |
| `UNKNOWN` | Key + hash mismatch / orphaned / wrong run | `conflicting_evidence` | No | No | No | Yes |
| `UNKNOWN` | Absent / no key / fence <= gen | `ambiguous` | No | No | No | Yes |
| `UNKNOWN` | Simulator unavailable / incomplete snapshot | `unable_to_inspect` | No | No | No | Retry inspect |
| `CONFIRMED` | Original 200/201 confirmed (or inspected match) | `confirmed_applied` | No | Yes | Yes | No |
| `CONFIRMED` | Later inspection unavailable | `unable_to_inspect` | No | Yes (not downgraded) | Yes | No |
| `CONFIRMED` | Resource missing / hash mismatch / wrong run | `conflicting_evidence` | No | No | No | Yes |
| `FAILED` | Local `connect_error` (pre-send) | `confirmed_not_applied` | Yes (same op) | No | Yes | No |
| `FAILED` | `400`/`422` rejection + absent + fence > gen | `confirmed_not_applied` | Yes (after fix) | No | Yes | No |
| `FAILED` | `409` verified idempotency-key payload conflict (`hash mismatch`) | `conflicting_evidence` | No | No | No | Yes |
| `FAILED` | `409` other (e.g. stale generation, unverified) | `ambiguous` | No | No | No | Yes |
| `FAILED` | Incomplete inspection / simulator unavailable | `unable_to_inspect` | No | No | No | Retry inspect |

---

## 10. Alpha 2.3 Implementation Boundary (Option B)
- **Reconciliation Supported:** `POST /runs/{run_id}/reconcile` inspects simulator state, enforces lease/generation fencing, and persists append-only `effect_reconciliations` records.
- **Resumption Deferred:** `resume_interrupted_run()` raises `ResumptionNotSupportedError` and performs no DB mutations or lease acquisitions. Durable, effect-specific operator approvals and full workload continuation (execution ownership, heartbeat, simulator fencing, and workload continuation) are deferred to a future milestone.
