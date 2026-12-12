# FORGE — Data Model (`DATA_MODEL.md`)

**Database:** PostgreSQL (managed via SQLAlchemy + Alembic migrations).  
**Scope:** Strictly limited to **five core tables** for Alpha. Expand only when a concrete feature requires it.

---

## 1. Entity Relationship Overview

```text
experiments (1) ────< (N) runs
                           │
                           ├───< (N) events
                           ├───< (N) effects
                           └───< (N) assertion_results
```

---

## 2. Table Definitions

### 1. `experiments`
Stores reusable test configurations.

| Column | Type | Constraints | Purpose |
| :--- | :--- | :--- | :--- |
| `id` | `UUID` | PK | Unique experiment identifier |
| `name` | `VARCHAR(255)` | NOT NULL | Human-readable experiment name |
| `workload_type` | `VARCHAR(64)` | NOT NULL | e.g., `scripted_create_resource`, `llm_agent_refund` |
| `workload_config` | `JSONB` | NOT NULL, default `{}` | Parameters (e.g., `retry_limit`, `use_idempotency_key`, model name) |
| `fault_config` | `JSONB` | NOT NULL, default `{}` | Fault rule (e.g., `{"type": "drop_response_after_success", "on_attempt": 1}`) |
| `assertions_config` | `JSONB` | NOT NULL, default `{}` | Expected invariants (e.g., `{"expected_resource_count": 1}`) |
| `created_at` | `TIMESTAMPTZ` | NOT NULL, default `now()` | Creation timestamp |

---

### 2. `runs`
Represents one execution of an `Experiment`.

| Column | Type | Constraints | Purpose |
| :--- | :--- | :--- | :--- |
| `id` | `UUID` | PK | Unique run identifier |
| `experiment_id` | `UUID` | FK → `experiments.id`, NOT NULL | Parent experiment |
| `status` | `VARCHAR(32)` | NOT NULL | `PENDING`, `RUNNING`, `COMPLETED`, `ERROR` |
| `passed` | `BOOLEAN` | NULLABLE | `NULL` while running; `true`/`false` after verification |
| `error_message` | `TEXT` | NULLABLE | Populated only if the runner itself crashed |
| `started_at` | `TIMESTAMPTZ` | NOT NULL, default `now()` | Run start time |
| `finished_at` | `TIMESTAMPTZ` | NULLABLE | Run completion time |

---

### 3. `events`
Append-only execution history (what FORGE *observed*).

| Column | Type | Constraints | Purpose |
| :--- | :--- | :--- | :--- |
| `id` | `UUID` | PK | Unique event identifier |
| `run_id` | `UUID` | FK → `runs.id`, NOT NULL, indexed | Parent run |
| `sequence_num` | `INTEGER` | NOT NULL | Strict ordering within a run (`1, 2, 3...`) |
| `event_type` | `VARCHAR(64)` | NOT NULL | `RUN_STARTED`, `TOOL_CALL_STARTED`, `REQUEST_SENT`, `RESPONSE_DROPPED`, `TOOL_RETRY_STARTED`, `TOOL_CALL_COMPLETED`, `RUN_FINISHED` |
| `payload` | `JSONB` | NOT NULL, default `{}` | Event details (tool name, attempt #, error, latency) |
| `created_at` | `TIMESTAMPTZ` | NOT NULL, default `now()` | Timestamp |

*Unique constraint:* `(run_id, sequence_num)` to guarantee deterministic timeline ordering.

---

### 4. `effects`
Tracks operations that *may* have mutated the external system (kept separate from `events`).

| Column | Type | Constraints | Purpose |
| :--- | :--- | :--- | :--- |
| `id` | `UUID` | PK | Unique effect identifier |
| `run_id` | `UUID` | FK → `runs.id` (`ON DELETE RESTRICT`), NOT NULL, indexed | Parent run |
| `logical_operation_id` | `UUID` | NOT NULL, indexed with `run_id` | Logical operation identity across retries |
| `attempt` | `INTEGER` | NOT NULL, default `1`, `CHECK (attempt >= 1)` | Physical attempt number within logical operation |
| `tool_call_id` | `VARCHAR(128)` | NOT NULL | Correlates tool-call invocation |
| `operation` | `VARCHAR(128)` | NOT NULL | e.g., `create_resource` |
| `idempotency_key` | `VARCHAR(255)` | NULLABLE | Key sent to external service, if any |
| `external_resource_id` | `VARCHAR(255)` | NULLABLE | Known external ID once confirmed/inspected |
| `status` | `VARCHAR(32)` | NOT NULL | `PROPOSED`, `SUBMITTED`, `UNKNOWN`, `CONFIRMED`, `FAILED` |
| `evidence` | `JSONB` | NOT NULL, default `{}` | Response body, timeout details, or inspection notes |
| `created_at` | `TIMESTAMPTZ` | NOT NULL, default `now()` | Creation timestamp |
| `updated_at` | `TIMESTAMPTZ` | NOT NULL, default `now()` | Last status transition timestamp |

*Constraints & Indexes on `effects`:*
* `ck_effects_status`: `status IN ('PROPOSED', 'SUBMITTED', 'UNKNOWN', 'CONFIRMED', 'FAILED')`
* `ck_effects_attempt_positive`: `attempt >= 1`
* `uq_effects_run_op_attempt`: `UNIQUE (run_id, logical_operation_id, attempt)`
* `ix_effects_run_id_logical_op`: `(run_id, logical_operation_id)`
* `ix_effects_run_id_idempotency_key`: `(run_id, idempotency_key)` (non-unique)
* All foreign keys (`runs.experiment_id`, `events.run_id`, `effects.run_id`, `assertion_results.run_id`) use `ON DELETE RESTRICT` to preserve historical evidence.

---

### 5. `assertion_results`
Stores correctness evaluations after inspecting external state.

| Column | Type | Constraints | Purpose |
| :--- | :--- | :--- | :--- |
| `id` | `UUID` | PK | Unique assertion result ID |
| `run_id` | `UUID` | FK → `runs.id`, NOT NULL, indexed | Parent run |
| `assertion_name` | `VARCHAR(128)` | NOT NULL | e.g., `exact_resource_count` |
| `passed` | `BOOLEAN` | NOT NULL | `true` or `false` |
| `expected` | `JSONB` | NOT NULL | Expected condition (e.g., `{"count": 1}`) |
| `actual` | `JSONB` | NOT NULL | Ground truth from simulator `GET /admin/state` |
| `evidence` | `JSONB` | NOT NULL, default `{}` | Summary linking violated effects/events |
| `created_at` | `TIMESTAMPTZ` | NOT NULL, default `now()` | Evaluation timestamp |

---

## 3. Effect State Transitions (Alpha)

```text
PROPOSED ──> SUBMITTED ──> CONFIRMED   (200 OK received by caller)
                 │
                 ├──> FAILED           (fault_before_send: never reached simulator)
                 │
                 └──> UNKNOWN          (drop_response_after_success / timeout:
                                        external state is uncertain)
```

> [!IMPORTANT]
> An effect in `UNKNOWN` status is **never** automatically marked `FAILED` or `CONFIRMED` without inspecting external state. In Alpha, the Correctness Engine queries `GET /admin/state` to report the ground truth in `assertion_results`.


## Alpha 2.1: Run-Scoped Simulator Isolation
- `sim_resources` and `sim_idempotency_records` in `forge_simulator` include `run_id (UUID, NOT NULL, indexed)`.
- `sim_idempotency_records` enforces composite uniqueness `uq_sim_run_idempotency_key` on `(run_id, idempotency_key)`.
- Pre-existing simulator rows are backfilled with sentinel UUID `00000000-0000-0000-0000-000000000000`.

## Alpha 2.2: Lease-Based Interrupted-Run Detection
- `runs` includes `worker_id (UUID, nullable)`, `heartbeat_at (DateTime(tz), nullable)`, and `lease_expires_at (DateTime(tz), nullable, indexed)`.

## Alpha 2.2.1: Lease Enforcement & Fencing
- `runs` includes `lease_generation (Integer, NOT NULL, default 0, ck_runs_lease_generation_non_negative)`.
- `forge_simulator.sim_run_fences` tracks `max_generation` per `run_id` to reject stale `X-Forge-Lease-Generation` requests with HTTP `409`.
