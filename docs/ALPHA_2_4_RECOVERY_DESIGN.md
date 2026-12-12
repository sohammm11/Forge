# FORGE Alpha 2.4: Durable Operator Decisions Design

**Status:** Proposed Design (Decisions-Only Scope)  
**Scope:** Documentation only. No application code, tests, migrations, models, schemas, or configuration are modified.

---

## 1. Alpha 2.4 Scope & Deferred Execution Behavior

Alpha 2.4 implements **only durable, authenticated operator decisions** (`operator_approvals`, `approval_supersessions`, `approval_revocations`).

### 1.1 Verified Alpha 2.3 Baseline
- **[VERIFIED ALPHA 2.3]** `resume_interrupted_run()` (`backend/app/execution/runner.py:70-89`) raises `ResumptionNotSupportedError` immediately.
- **[VERIFIED ALPHA 2.3]** `ReconciliationService` (`backend/app/execution/reconciliation.py:505-575`) persists append-only `effect_reconciliations` without mutating `Effect.status`.
- **[VERIFIED ALPHA 2.3]** FORGE has **no user authentication** (`backend/app/main.py`).

### 1.2 Explicitly Deferred to Future Milestone (Alpha 2.5+)
The following are **removed from Alpha 2.4 implementation scope** and preserved only as future design notes:
- `POST /runs/{id}/resume` and `ContinuationRunner`
- Worker takeover, execution lease acquisition, heartbeat, and finalization
- Simulator fence registration (`POST /admin/fence`) during resumption
- Approval consumption (`approval_consumptions`), retry dispatch, and execution-time `operator_skips` creation

---

## 2. Decisions-Only Data Model & Relational Invariants

`approval_consumptions` and `operator_skips` are **deferred entirely** to future execution/continuation work. Alpha 2.4 introduces three immutable lifecycle tables:

### 2.1 `operator_approvals`
- `id` (`UUID`, PK)
- `run_id` (`UUID`, NOT NULL)
- `effect_id` (`UUID`, NOT NULL)
- `logical_operation_id` (`UUID`, NOT NULL)
- `action` (`TEXT`, NOT NULL, `CHECK (action IN ('approve_retry', 'approve_skip', 'reject'))`)
- `expected_request_hash` (`TEXT`, NULLABLE, `CHECK ((action = 'approve_retry' AND expected_request_hash IS NOT NULL) OR (action IN ('approve_skip', 'reject')))`)
- `target_logical_operation_id` (`UUID`, NULLABLE — populated when `action = 'approve_retry'` for a corrected payload)
- `actor_id` (`TEXT`, NOT NULL)
- `actor_type` (`TEXT`, NOT NULL, `CHECK (actor_type = 'human_operator')`)
- `reason` (`TEXT`, NOT NULL)
- `expires_at` (`TIMESTAMPTZ`, NOT NULL, `CHECK (expires_at > created_at)`)
- `created_at` (`TIMESTAMPTZ`, NOT NULL, `DEFAULT now()`)

*Note on redundancy:* `supersedes_approval_id` is **removed** from `operator_approvals`; supersession is recorded exclusively in `approval_supersessions` to eliminate dual-source-of-truth inconsistencies.

### 2.2 `approval_supersessions`
- `id` (`UUID`, PK)
- `approval_id` (`UUID`, NOT NULL, `FK -> operator_approvals(id) ON DELETE RESTRICT`, **`UNIQUE(approval_id)`**)
- `superseded_by_approval_id` (`UUID`, NOT NULL, `FK -> operator_approvals(id) ON DELETE RESTRICT`, `CHECK (approval_id <> superseded_by_approval_id)`)
- `actor_id` (`TEXT`, NOT NULL)
- `created_at` (`TIMESTAMPTZ`, NOT NULL, `DEFAULT now()`)

### 2.3 `approval_revocations`
- `id` (`UUID`, PK)
- `approval_id` (`UUID`, NOT NULL, `FK -> operator_approvals(id) ON DELETE RESTRICT`, **`UNIQUE(approval_id)`**)
- `actor_id` (`TEXT`, NOT NULL)
- `reason` (`TEXT`, NOT NULL)
- `created_at` (`TIMESTAMPTZ`, NOT NULL, `DEFAULT now()`)

### 2.4 Cross-Run, Cross-Effect & Operation Binding Constraints
To guarantee an approval cannot reference an `Effect` from another run or an unrelated logical operation:
- Add `UNIQUE (id, run_id, logical_operation_id)` on `effects` (if not already present).
- `operator_approvals` enforces composite foreign key:
  `FOREIGN KEY (effect_id, run_id, logical_operation_id) REFERENCES effects(id, run_id, logical_operation_id) ON DELETE RESTRICT`.
- For `approve_retry` on the same logical operation, `expected_request_hash` must equal `effects.request_hash` (verified at creation time).

---

## 3. Append-Only Database Enforcement

Application-level or ORM-only protections are insufficient. Every table (`operator_approvals`, `approval_supersessions`, `approval_revocations`) is protected at the PostgreSQL level:
1. **Immutability Triggers:** A shared PostgreSQL `BEFORE UPDATE OR DELETE` trigger function (`prevent_append_only_mutation()`) raises an exception on any `UPDATE` or `DELETE` attempt on all three tables.
2. **Foreign-Key Deletion Protection:** All foreign keys use `ON DELETE RESTRICT` (never `CASCADE`), preventing parent `runs` or `effects` deletion from cascading into or erasing approval history.

---

## 4. Authoritative Decision Resolution

For a given `effect_id`, the **authoritative decision** is derived by:
1. Selecting `operator_approvals` for `effect_id` where:
   - `NOT EXISTS (SELECT 1 FROM approval_supersessions s WHERE s.approval_id = operator_approvals.id)`
   - `NOT EXISTS (SELECT 1 FROM approval_revocations r WHERE r.approval_id = operator_approvals.id)`
   - `expires_at >= now()` (PostgreSQL database time).
2. Ordering by `created_at DESC, id DESC LIMIT 1`.

### 4.1 Lifecycle & Concurrency Rules
- **Creation & Supersession:** Creating a new decision locks `runs` `FOR UPDATE` -> `effects` `FOR UPDATE`. Any existing non-superseded, non-revoked decision for `effect_id` is recorded in `approval_supersessions` in the same transaction before inserting the new `operator_approvals` row.
- **Superseding a Rejection or Approval:** A new `operator_approvals` row (`approve_retry`, `approve_skip`, or `reject`) can supersede any prior `reject` or `approve_*` by inserting into `approval_supersessions`.
- **Irreversibility:** Once an `approval_id` appears in `approval_supersessions` or `approval_revocations`, it can **never** become authoritative again.
- **Concurrent Creation/Supersession & Revocation/Supersession:** Both lock `runs` `FOR UPDATE` -> `effects` `FOR UPDATE` -> target `operator_approvals` `FOR UPDATE`. `UNIQUE(approval_id)` on `approval_supersessions` and `approval_revocations` guarantees that if two transactions race, only one can supersede or revoke a given `approval_id`.

---

## 5. Retry vs. Corrected-Payload Identity

- **Same-Operation Retry:** Targets the existing `logical_operation_id` and `expected_request_hash == effects.request_hash`.
- **Corrected Payload:** When a `FAILED` effect (`400`/`422`) requires a modified payload, Alpha 2.4 **does not** create or dispatch a new `Effect`. Instead, the operator creates an `operator_approvals` record with:
  - `effect_id`, `run_id`, `logical_operation_id` bound to the original `FAILED` `Effect` (via the composite FK),
  - `target_logical_operation_id` = newly generated UUID for the corrected operation, and
  - `expected_request_hash` = canonical SHA-256 hash of the corrected payload.
- Future continuation work must validate `target_logical_operation_id` and `expected_request_hash` before creating the new `Effect`.

---

## 6. Authentication & Authorization

- **Local Single-Operator Auth:** Server-side middleware validates a configured local operator bearer token (`FORGE_OPERATOR_TOKEN`) and resolves `Principal(actor_id, role)` server-side.
- **No Caller-Supplied Identity:** Any `actor_id` field in request bodies is rejected or ignored; `actor_id` is always populated from `Principal.actor_id`.
- **Permissions:**
  - `operator` & `admin`: create, supersede, revoke, and reject decisions.
  - **Automated workers:** Prohibited (`actor_type == 'human_operator'` enforced by `CHECK` constraint and server-side principal check).

---

## 7. Strict Non-Interference Guarantees

Alpha 2.4 decision endpoints **must not**:
1. Change `Run.status`.
2. Change `Effect.status`.
3. Change `Effect.attempt` or `Effect.request_hash`.
4. Acquire execution leases or reconciliation leases.
5. Contact the simulator (`/resources`, `/admin/fence`, `/admin/state`).
6. Dispatch external requests.
7. Claim external success.
8. Resume interrupted workloads.

---

## 8. Alpha 2.4 Decisions-Only Test Plan

All concurrency tests must use real PostgreSQL transaction barriers (e.g., two connections with `FOR UPDATE` / `threading.Event` synchronization), not `time.sleep` assertions.

1. **Auth & Role Enforcement:** Unauthenticated or unauthorized requests return `401`/`403`.
2. **Caller-Supplied `actor_id` Rejection:** Request body `actor_id` is rejected/ignored in favor of server-resolved `Principal`.
3. **Approval on `ERROR` Run Without Lease:** Succeeds without acquiring an execution lease.
4. **Cross-Run & Cross-Effect Rejection:** Composite FK rejects mismatched `(effect_id, run_id, logical_operation_id)`.
5. **Logical Operation & Hash Matching:** Same-op retry requires matching `effects.request_hash`; corrected payload binds `target_logical_operation_id` + new `expected_request_hash`.
6. **Concurrent Supersession:** Two transactions racing to supersede the same approval serialize on `runs`/`effects` `FOR UPDATE`; `UNIQUE(approval_id)` prevents double supersession.
7. **Concurrent Revocation & Supersession:** Two transactions racing to revoke vs. supersede serialize on `FOR UPDATE`; only one succeeds.
8. **Database-Time Expiration:** `expires_at < now()` excludes expired approvals from authoritative resolution.
9. **Rejection & Subsequent Supersession:** `reject` becomes authoritative, then a newer `approve_retry` supersedes it cleanly.
10. **Append-Only Database Enforcement:** Raw SQL `UPDATE` and `DELETE` on `operator_approvals`, `approval_supersessions`, and `approval_revocations` fail at the PostgreSQL trigger level.
11. **Strict Non-Interference:** `Run.status`, `Effect.status`, `Effect.attempt`, and simulator state remain identical before and after all decision operations.

---

## 9. Final Architectural Decision

**Alpha 2.4 Scope Statement:**  
Alpha 2.4 records durable, authenticated operator decisions. It does not resume interrupted workloads or consume approvals during execution. Future continuation work must independently validate and consume these decisions under a separately reviewed fencing and crash-consistency protocol.
