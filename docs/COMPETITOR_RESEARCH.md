# FORGE — Competitor & Ecosystem Research (`COMPETITOR_RESEARCH.md`)

**Purpose:** Evaluate existing tools and academic projects across durable execution, LLM observability/evals, agent chaos testing, and transactional agent runtimes. Clearly separate **Verified Facts** (observed in documentation/papers/repositories) from **Hypotheses** (unproven gaps FORGE might fill).

---

## 1. Durable Execution Engines

### Temporal, Restate, and DBOS
* **Verified Facts:**
  * **Temporal** separates deterministic *Workflows* from side-effecting *Activities*. Activities run with **at-least-once** semantics by default; if a worker crashes before recording completion, Temporal retries the activity. Temporal explicitly documents that developers must make activities **idempotent** (e.g., passing idempotency keys to external APIs).
  * **Restate** intercepts handlers and external calls via a distributed journal (`ctx.sideEffect()`, Awakeables). If a crash occurs mid-side-effect before persistence, the block may re-run; developers are still responsible for external idempotency.
  * **DBOS** checkpoints workflow steps in PostgreSQL. It provides **exactly-once** semantics for *internal Postgres database operations* inside the same transaction, but explicitly relies on developer-supplied idempotency keys for *external* third-party APIs.
* **What They Do NOT Do:**
  * They are **production execution runtimes**, not adversarial fault-injection laboratories that deliberately drop responses after external commits to test whether your *LLM agent* + *tool wrappers* violate external-state invariants.
  * They do not automatically inspect arbitrary external systems after a run to assert business-level invariants (e.g., "count == 1").

---

## 2. LLM Observability & Evaluation Platforms

### Langfuse, Braintrust, and Inspect AI
* **Verified Facts:**
  * **Langfuse** is an open-source, OpenTelemetry-native LLM observability platform for tracing prompts, latencies, costs, and tool-call inputs/outputs.
  * **Braintrust** is a commercial eval-first platform for dataset tracking, prompt playgrounds, and regression testing.
  * **Inspect AI** (UK AI Security Institute) is an open-source Python evaluation framework for LLMs and agents. It supports sandboxed environments and tool wrappers that can raise `ToolError` or simulate failures during evals.
* **What They Do NOT Do (or Only Partially Cover):**
  * Observability tools record *execution traces* (what the agent saw), not independent *external-state verification* after network faults.
  * Standard evals focus on task completion or response quality on happy paths, though Inspect AI can be extended with custom tool-error injection.

---

## 3. Agent Chaos Engineering & Fuzzing

### `agent-chaos`, BalaganAgent, and AgentFuzz
* **Verified Facts:**
  * **`agent-chaos`** (`deepankarm/agent-chaos` on GitHub) is an open-source chaos engineering library for LLM agents. It injects faults into LLM calls (rate limits, timeouts, server errors) and tool calls (errors, timeouts, mutated outputs via `tool_mutate`).
  * **BalaganAgent** applies chaos engineering to agent stacks: latency spikes, HTTP 429/503s, malformed JSON ("the 200 OK problem"), and RAG poisoning, grading whether the agent halts safely or hallucinates success.
  * **AgentFuzz** (Fudan University / USENIX) uses directed greybox fuzzing to uncover security vulnerabilities (prompt injection, unauthorized tool execution, taint-style bugs) in LLM agents.
* **What They Do NOT Do (Verified Gap / Overlap):**
  * `agent-chaos` and BalaganAgent focus on **tool-error injection and behavioral grading** (did the agent hallucinate or trip a circuit breaker?).
  * They do **not** center on the **dual-write / lost-response external-state problem**—where the external system *succeeded* (`200 OK` committed) while the agent received a timeout, followed by independent external-state inspection and invariant checking.

---

## 4. Transactional Agent Runtimes & Recovery

### Rubrik Agent Rewind, Atomix, and Cordon
* **Verified Facts:**
  * **Rubrik Agent Rewind** is an enterprise data-protection capability that pairs agent action visibility with Rubrik Security Cloud snapshots to selectively roll back destructive file/database/config changes after an agent mistake.
  * **Atomix** (arXiv research) introduces progress-aware transactional semantics for tool-using agents using logical timestamps (`epochs`), resource frontiers, and compensation handlers to prevent speculative/parallel branches from leaking side effects.
  * **Cordon** (*"Cordon: Semantic Transactions for Tool-Using LLM Agents"*) executes local mutations in a shadow state and holds irreversible external actions in an *effect outbox* until multi-step lineage validation passes.
* **What They Do NOT Do:**
  * These are **runtime protection / rollback mechanisms**, not lightweight testing harnesses for reproducing and verifying failure modes during development.

---

## 5. Traditional Fault Injection Proxies

### Toxiproxy and WireMock
* **Verified Facts:**
  * **Toxiproxy** (Shopify) and **WireMock** are battle-tested tools for simulating network timeouts, connection resets, and stubbed HTTP responses in integration tests.
* **Overlap Risk:**
  * Milestone 1 of FORGE (scripted workload + HTTP fault proxy + Pytest assertions) overlaps heavily with `Pytest + Toxiproxy`.

---

## 6. Summary Matrix (Verified Facts)

| Tool / Project | Category | Injects Tool Faults? | Inspects External State Independently? | Tests AI Agent Reasoning Under Faults? | Production Runtime vs. Test Lab |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **Temporal / Restate / DBOS** | Durable Execution | No (handles retries) | No | No | Production Runtime |
| **Langfuse / Braintrust** | Observability / Evals | No | No | Partial (evals) | Observability / Eval |
| **Inspect AI** | Agent Eval Framework | Via custom tool wrappers | Custom scorer possible | Yes | Evaluation Lab |
| **`agent-chaos` / BalaganAgent** | Agent Chaos Testing | Yes (errors, latency, mutations) | Focuses on agent behavior | Yes | Chaos Testing Lab |
| **Atomix / Cordon** | Transactional Agent Runtime | No | Tracks internal frontiers/outbox | N/A (constrains runtime) | Research Runtime |
| **Rubrik Agent Rewind** | Enterprise Rollback | No | Snapshots / audit | No | Enterprise Backup/Recovery |
| **Toxiproxy / WireMock** | Network / HTTP Proxy | Yes | No | No | Generic Test Infra |

---

## 7. FORGE's Potential Differentiation (Hypothesis — Must Be Validated)

> **Hypothesis:** Existing tools either (a) provide durable execution in production without testing whether your agent's tool-use logic is safe under lost responses, or (b) inject tool errors into agents without independently verifying external-system invariants. FORGE aims to combine **controlled HTTP-boundary fault injection**, **separate event vs. external-effect tracking**, and **independent external-state invariant verification** specifically for **AI agent tool-calling loops**.

**Risks to this hypothesis:**
1. Inspect AI + a custom `ToolError` + a custom scorer could potentially replicate much of FORGE's workflow.
2. Teams already using Temporal/DBOS + strict idempotent tool wrappers may feel the problem is already solved at the infrastructure layer—unless LLM non-determinism (e.g., generating new parameters on retry) bypasses those wrappers.
3. Milestone 2 (testing a real LLM agent) is essential to prove whether AI agents fail in ways that traditional `Pytest + Toxiproxy` tests do not catch.
