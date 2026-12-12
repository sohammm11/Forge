# FORGE — Architecture Decision Records (`DECISIONS.md`)

A log of key decisions made before implementation, why they were chosen, and what trade-offs they accept.

---

## ADR-001: Modular Monolith in Python + FastAPI + PostgreSQL
* **Decision:** Build FORGE as a modular monolith using Python 3.12+, FastAPI, SQLAlchemy/Alembic, and PostgreSQL. Avoid Redis, Kafka, Celery, and Kubernetes in Alpha.
* **Why:** One developer learning distributed-systems concepts needs minimal operational overhead. PostgreSQL gives real ACID transactions and JSONB flexibility without extra infrastructure.
* **Trade-off:** Runs execute sequentially or via simple async tasks in a single backend process. If horizontal scaling is needed later, a worker queue can be added without changing the core data model.

## ADR-002: Separate FastAPI Simulated External Service Over Real HTTP
* **Decision:** Run the Simulated External Service as a separate FastAPI app over HTTP, with a Fault-Injecting Adapter between the runner and simulator.
* **Why:** Injecting faults inside the same Python function as the simulator is unrealistic. An HTTP boundary ensures requests are genuinely serialized, committed by the simulator, and then dropped on the wire before the caller sees `200 OK`.
* **Trade-off:** Slightly more setup (two processes or Docker services) than an in-memory mock, but essential for honest testing.

## ADR-003: Postpone React Frontend and Reconciliation Engine
* **Decision:** Exclude both the React UI and the Reconciliation Engine from Alpha.
* **Why:**
  1. Under the **No Hardcoded Data** rule, a UI built before the backend engine forces premature API work and risks cosmetic progress. CLI + JSON + FastAPI endpoints give 100% real data immediately.
  2. Reconciliation is a complex *production runtime* problem. Alpha must first prove *detection, evidence, and reproduction* in a testing lab.
* **Trade-off:** Less visual at first, but far higher engineering signal per hour spent.

## ADR-004: Five-Table Minimal Data Model
* **Decision:** Start with exactly five tables: `experiments`, `runs`, `events`, `effects`, and `assertion_results`.
* **Why:** Keeps schema migrations simple and directly models the three core concepts: execution history (`events`), external side-effect claims (`effects`), and ground-truth verification (`assertion_results`).
* **Trade-off:** `Scenario` and `Step` are folded into `experiments` and `events`/`effects` JSONB fields initially; they can be normalized into separate tables later if needed.

## ADR-005: Bring Real LLM Agent Integration into Milestone 2
* **Decision:** Connect a real LLM tool-calling loop immediately after Milestone 1's deterministic scripted experiment passes.
* **Why:** A purely scripted workload with a retry loop is indistinguishable from standard `Pytest + Toxiproxy` testing. Testing a real LLM early validates whether AI agents exhibit unique failure modes (e.g., mutating arguments on retry) that justify FORGE's existence.
* **Trade-off:** Introduces external LLM API dependency and non-determinism in Milestone 2, which will later require record/replay for strict regression determinism.


## Alpha 2.1 Decision: Header-Based Run-Scoped Simulator Isolation
- **Decision:** Require `X-Forge-Run-Id` header on all simulator endpoints and scope `sim_resources` and `sim_idempotency_records` by `run_id`, backfilling legacy rows with `00000000-0000-0000-0000-000000000000`.
- **Rationale:** Prevents a new run's `/admin/reset` from destroying evidence of an earlier interrupted run, while keeping the single-worker `_ACTIVE_RUN_LOCK` until A2.2 lease recovery is added.

## Alpha 2.2 Decision: Database-Backed Run Leases
- **Decision:** Store `worker_id`, `heartbeat_at`, and `lease_expires_at` on `runs` and use conditional `UPDATE ... RETURNING` for atomic stale-run recovery.
- **Rationale:** Avoids false-positive stale classification on restart and prevents multi-worker recovery races without introducing Redis or Temporal.

## Alpha 2.2.1 Decision: Monotonic `lease_generation` Fencing
- **Decision:** Add `lease_generation` on `runs` and `sim_run_fences` on `forge_simulator`, plus a `LeaseHeartbeat` thread using independent DB sessions.
- **Rationale:** Prevents zombie workers from overwriting newer runs or creating duplicate simulator resources after lease expiration, without introducing Redis or Temporal.

## Alpha 2.2.2 Decision: Pre-Workload Simulator Fence Registration
- **Decision:** Register `lease_generation` via `POST /admin/fence` before workload execution and fence `POST /admin/reset` and `AssertionResult` persistence.
- **Rationale:** Closes the window where a delayed gen-1 request could hit `POST /resources` before gen-2's first resource creation.

## Alpha 2.3 Decision (Option B): Disable Incomplete Run Resumption
- **Decision:** Keep reconciliation inspection and append-only `effect_reconciliations` persistence active, while disabling `ERROR -> RUNNING` resumption (`ResumptionNotSupportedError`).
- **Rationale:** Durable, auditable, effect-specific operator approvals and full workload continuation are not yet implemented; allowing `ERROR -> RUNNING` without them would risk un-audited or incomplete execution.
