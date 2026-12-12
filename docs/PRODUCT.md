# FORGE — Product Specification (`PRODUCT.md`)

**Status:** Pre-implementation Planning (Alpha Scope Approved)  
**Working Name:** FORGE  
**Core Focus:** Testing and verifying the correctness of AI agent external side effects under controlled failures.

---

## 1. Problem Statement

When an AI agent calls an external tool or API (creating a record, issuing a refund, sending a notification), network and infrastructure failures create **uncertainty**:

1. The agent sends a request to an external system.
2. The external system executes the operation and commits the change.
3. The response is lost or delayed (network drop, timeout, proxy reset).
4. The agent sees a timeout and assumes the operation failed.
5. Either the harness or the LLM itself decides to retry—potentially creating a **duplicate external side effect**.

**Why existing logs are not enough:**  
A local execution log (`REQUEST_SENT` → `TIMEOUT` → `RETRY` → `200 OK`) only records what the application *attempted and observed*. It does **not** prove what actually happened in the external system.

FORGE separates three distinct concepts:
* **Execution History:** What the agent/runner attempted and observed.
* **External State:** What actually exists in the outside system after the run.
* **Correctness:** Whether required invariants (e.g., "exactly one resource exists") hold true.

---

## 2. Target Users (Hypothesis — Unvalidated)

FORGE is aimed at:
* **AI Infrastructure & Backend Engineers** building tool-calling agents that mutate external state (payments, CRMs, ticketing, cloud resources).
* **Reliability / Platform Engineers** who need deterministic ways to reproduce and regression-test agent tool-call failures before shipping to production.

> [!NOTE]
> Customer demand and willingness to adopt a standalone tool are **hypotheses**, not validated facts. User interviews (15–20 engineers) are scheduled alongside early milestones to test whether this problem is painful enough in practice.

---

## 3. Core Use Cases (Alpha)

1. **Deterministic Failure Reproduction (Milestone 1):**
   * Run a scripted workload against a simulated external FastAPI service.
   * Inject a controlled fault (e.g., `drop_response_after_success`).
   * Inspect the simulator's actual state after the run.
   * Detect and persist the invariant violation (e.g., 2 resources created when 1 was expected) with full evidence.
   * Apply a fix (e.g., idempotency key) and re-run the exact experiment to verify the violation is resolved.

2. **Real LLM Agent Failure Testing (Milestone 2):**
   * Connect a real LLM tool-calling agent loop to the same fault-injecting adapter and simulated external service.
   * Observe how an actual LLM responds to timeouts, dropped responses, and partial errors (e.g., whether it retries with modified arguments, bypasses idempotency, or halts safely).
   * Verify external-state invariants after the LLM finishes.

3. **CLI / JSON Regression Reporting:**
   * Trigger experiments via API or CLI, persist all runs/events/effects/assertions in PostgreSQL, and export reproducible JSON/CLI reports.

---

## 4. Explicit Non-Goals (What FORGE Is NOT)

* **Not an AI agent builder or orchestration framework** (not a LangGraph or CrewAI clone).
* **Not a generic LLM observability dashboard** (not a Langfuse/Braintrust clone).
* **Not a production durable execution runtime** (not a Temporal/Restate/DBOS replacement).
* **Not a generic API chaos-testing tool** (scripted chaos in Milestone 1 is only the scaffolding for testing AI agent behavior in Milestone 2+).
* **Not a frontend-first or e-commerce project.**

### Postponed Beyond Alpha
* **React + TypeScript Frontend:** Postponed until the backend engine, PostgreSQL persistence, and CLI/JSON reporting are proven end-to-end.
* **Reconciliation Engine:** Automatic runtime recovery/compensation is postponed. Alpha focuses strictly on *detection, evidence, and reproduction*.
* **Real Third-Party Payment/Production Integrations:** Alpha uses an explicitly marked simulated external service.
* **Multi-agent orchestration, Kubernetes, Redis, Kafka, RBAC, and billing.**

---

## 5. Non-Negotiable Data Integrity Rule

FORGE must be built as a real, functional, data-driven application:
* **No hardcoded application data** (experiments, runs, events, effects, assertion results, or metrics).
* **All FORGE state is persisted in PostgreSQL** and retrieved via real backend queries.
* **Simulated external services** are allowed **only** as explicitly identified test fixtures behind a real HTTP boundary.
* **Empty states must be honest**—no fabricated records or placeholder outputs.

---

## 6. Alpha Success Criteria

FORGE Alpha is successful when:
1. A developer can configure and run an experiment via API/CLI, persisted in PostgreSQL.
2. FORGE injects a `drop_response_after_success` fault across a real HTTP boundary.
3. FORGE records execution events separately from external effect claims and actual simulator state.
4. FORGE detects a duplicate side-effect violation (2 resources vs. expected 1) and stores verifiable evidence.
5. Applying an idempotency fix and re-running the same experiment produces a verified `PASS`.
6. A real LLM tool-calling agent (Milestone 2) is tested under the same fault conditions, demonstrating how non-deterministic agent reasoning interacts with uncertain external side effects.
