# FORGE — Development Roadmap (`ROADMAP.md`)

**Approach:** Incremental **Build → Break → Understand → Improve**. Every milestone produces real, PostgreSQL-persisted, test-verified behavior—no fake data or placeholder UIs.

---

## Milestone 0: Planning & Environment Setup (Current)
* **Goal:** Align on scope, architecture, data model, and competitor landscape.
* **Deliverables:** `docs/` planning suite (7 documents), approved Milestone 1 plan, Git repo + Docker Compose (PostgreSQL) + Python `pyproject.toml` skeleton.

---

## Milestone 1: Deterministic Walking Skeleton (Backend + Simulator + Proof)
* **Goal:** Prove the core technical hypothesis deterministically without an LLM.
* **What we build:**
  1. PostgreSQL + SQLAlchemy + Alembic with the **5 core tables** (`experiments`, `runs`, `events`, `effects`, `assertion_results`).
  2. Standalone **Simulated External Service** (FastAPI app) behind a real HTTP boundary (`POST /resources`, `GET /admin/state`, `POST /admin/reset`).
  3. **Fault-Injecting Tool Adapter** supporting `drop_response_after_success` and `fail_before_send`.
  4. **Experiment Runner & Journals** recording `events` and `effects` separately.
  5. **Correctness Engine** querying `GET /admin/state` and persisting pass/fail + evidence.
  6. **FastAPI Control Plane** (`POST /experiments`, `POST /experiments/{id}/runs`, `GET /runs/{id}`).
* **Verification (Pytest):**
  * No fault → 1 resource, `PASS`.
  * `drop_response_after_success` + naive retry → 2 resources, `FAIL` (duplicate effect detected).
  * `drop_response_after_success` + idempotency key → 1 resource, `PASS`.

---

## Milestone 2: Real LLM Tool-Calling Agent Integration
* **Goal:** Prove FORGE tests *AI agent* reliability—not just generic scripted API retries.
* **What we build:**
  1. An LLM agent workload runner (e.g., calling an LLM API with `create_resource` tool schema).
  2. Run the *same* `drop_response_after_success` fault against the LLM agent.
  3. Observe and record how the LLM reacts (does it retry with identical args, change args and bypass idempotency, or halt?).
  4. **Parallel Validation:** Conduct 15–20 engineer interviews (Section 18 of context doc) using Milestone 1 & 2 demos to test product demand.

---

## Milestone 3: Expanded Faults & Reporting (Not Yet Implemented)
* **Goal:** Make FORGE easy to run from the terminal and compare runs before/after fixes.
* **Planned (Not Yet Built):**
  1. Additional fault types (latency spike before timeout, `503` after partial commit, corrupted response payload).
  2. CLI commands (`forge run`, `forge report <run_id>`, `forge compare <run_a> <run_b>`).
  3. Reproducible JSON report export derived 100% from PostgreSQL records.

---

## Post-Alpha (Explicitly Postponed)
* **React + TypeScript + Recharts Developer UI** (only after backend API and CLI reports are rock solid).
* **Reconciliation Engine** (investigating and resolving `UNKNOWN` effects in production-like flows).
* **LLM Record/Replay** for deterministic regression testing of non-deterministic model outputs.
* **Hypothesis property-based testing** for systematically exploring fault combinations.

## Alpha 2.3 Status
- Reconciliation inspection (`POST /runs/{run_id}/reconcile`) and append-only `effect_reconciliations` are implemented.
- Interrupted run resumption (`ERROR -> RUNNING`) and durable, effect-specific operator approvals are explicitly deferred (`ResumptionNotSupportedError`).
