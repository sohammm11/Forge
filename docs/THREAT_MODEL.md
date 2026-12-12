# FORGE — Threat Model (`THREAT_MODEL.md`)

**Scope:** Local development and Alpha testing environment (FORGE Backend + PostgreSQL + Simulated External Service + Milestone 2 LLM API integration).

---

## 1. Assets to Protect
1. **Host Machine & Local Filesystem:** Prevent LLM-driven or scripted workloads from executing arbitrary shell commands or modifying host files.
2. **External Production Systems & Credentials:** Prevent test workloads from ever hitting real payment, CRM, or cloud APIs.
3. **LLM API Keys & Database Credentials:** Prevent accidental leaks in Git, logs, or `events.payload` / `effects.evidence`.
4. **Experiment Integrity:** Prevent leftover simulator state from one run polluting the next run's correctness assertions.

---

## 2. Threats & Mitigations (Alpha)

| ID | Threat | Risk Level | Mitigation |
| :--- | :--- | :--- | :--- |
| **T1** | **Accidental Real API / Payment Calls:** A developer misconfigures the adapter URL to point at a real external service instead of the simulator. | High | Hard-enforce an explicit **URL allowlist** in `Settings` (`localhost`, `127.0.0.1`, `simulator`). Reject non-allowlisted URLs at config validation. |
| **T2** | **Unsafe LLM Tool Execution:** In Milestone 2, an LLM agent attempts to run shell commands, access local files, or call arbitrary endpoints. | High | Expose **only** `create_resource`, `get_resource`, and `list_resources` with strict Pydantic schemas (`extra="forbid"`), `data` capped at 4096 bytes, and `TOOL_CALL_REQUESTED` raw args capped at 1024 UTF-8 bytes. |
| **T3** | **Secret Leakage in Logs / Database:** LLM API keys or DB passwords get committed to Git or logged into `events.payload`. | High | Store all secrets in `.env` (gitignored), provide `.env.example` with placeholders only, and never pass raw `Authorization` headers into `events` or `effects` JSONB columns. |
| **T4** | **Cross-Run State Contamination:** State from Run A remains in the simulator when Run B starts, causing false-positive duplicate-effect failures. | Medium | The Execution Runner **must** call `POST /admin/reset` on the simulator before every run and verify an empty state before starting the workload. |
| **T5** | **Silent Retry Masking:** The HTTP client (`httpx`) or LLM SDK performs hidden automatic retries, bypassing FORGE's Fault Adapter and Event Journal. | Medium | Explicitly disable transport-level retries (`retries=0`) in `httpx` and LLM client configs so every retry is visible, logged, and controlled by the workload/agent. |
| **T6** | **Invalid Experiment Configs / Injection:** Malformed `fault_config` or `workload_config` causes crashes or unexpected behavior. | Low | Validate all experiment inputs strictly with **Pydantic** schemas before persisting or executing. |


## Alpha 2.1: Run-Scoped Simulator Namespace
- Missing `X-Forge-Run-Id` returns HTTP `400`; malformed UUID returns HTTP `422`.
- Cross-run `GET /resources/{id}` returns `404`; `POST /admin/reset` deletes only records belonging to the specified `run_id`.
- Sentinel records (`00000000-0000-0000-0000-000000000000`) are preserved across run resets.

## Alpha 2.2: Lease Renewal & Stale-Run Recovery
- `renew_run_lease()` raises `LeaseLostError` if conditional `UPDATE ... WHERE worker_id = :worker_id AND status = 'RUNNING'` affects 0 rows, preventing split-brain execution after lease loss.

## Alpha 2.2.1: Zombie Worker Protection
- Stale workers are fenced at both the FORGE PostgreSQL boundary (`_assert_lease_ownership`, conditional `UPDATE`s) and the simulator boundary (`sim_run_fences` rejecting stale `X-Forge-Lease-Generation` with `409`).
- Remaining race: an HTTP request already in-flight before `lease_lost_event` is set can still reach the simulator if no newer generation has fenced `sim_run_fences` yet.

## Alpha 2.2.2: Fence Registration & Assertion Fencing
- `sim_run_fences` is updated via `POST /admin/fence` before workload execution, preventing delayed lower-generation `POST /resources` or `POST /admin/reset` calls.
- `AssertionResult` persistence is fenced by `_assert_lease_ownership()`.
