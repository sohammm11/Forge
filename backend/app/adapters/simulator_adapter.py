import threading
import uuid
from typing import Any

import httpx

from app.database.models import EffectStatus
from app.journals.service import (
    EffectJournal,
    EventJournal,
    LeaseLostError,
    compute_create_resource_request_hash,
)


class ToolTimeoutError(TimeoutError):
    """Raised when the workload observes a timeout (e.g. post-commit response suppression)."""


class ToolClientError(RuntimeError):
    """Raised when the simulator rejects a request with an HTTP 4xx client error."""

    def __init__(self, message: str, *, status_code: int, detail: Any = None) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.detail = detail


class SimulatorUnavailableError(RuntimeError):
    """Raised when the Simulated External Service cannot be reached or fails unexpectedly."""


def _safe_response_body(resp: httpx.Response) -> Any:
    """Parse JSON body when possible, falling back to text."""
    try:
        return resp.json()
    except ValueError:
        return resp.text


class SimulatorAdapter:
    """HTTP adapter between FORGE workloads and the Simulated External Service.

    Transport-level retries are explicitly disabled (retries=0) so every retry
    is initiated and recorded by the workload and Event/Effect journals.
    """

    def __init__(
        self,
        base_url: str,
        *,
        run_id: uuid.UUID | None = None,
        lease_generation: int | None = None,
        lease_lost_event: threading.Event | None = None,
        timeout_seconds: float = 5.0,
        http_client: httpx.Client | None = None,
    ) -> None:
        self._run_id = run_id
        self._lease_generation = lease_generation
        self._lease_lost_event = lease_lost_event
        self._owns_client = http_client is None
        self._client = http_client or httpx.Client(
            base_url=base_url.rstrip("/"),
            timeout=timeout_seconds,
            transport=httpx.HTTPTransport(retries=0),
        )

    def set_run_id(self, run_id: uuid.UUID) -> None:
        """Bind this adapter instance to a specific FORGE run ID."""
        self._run_id = run_id

    def set_lease_context(
        self,
        run_id: uuid.UUID,
        lease_generation: int,
        lease_lost_event: threading.Event | None = None,
    ) -> None:
        """Bind this adapter to a run_id, lease_generation, and lease-lost signal."""
        self._run_id = run_id
        self._lease_generation = lease_generation
        self._lease_lost_event = lease_lost_event

    def _run_headers(self) -> dict[str, str]:
        """Return the required X-Forge-Run-Id header for run-scoped simulator calls."""
        if self._run_id is None:
            raise ValueError(
                "SimulatorAdapter requires run_id before making simulator requests"
            )
        return {"X-Forge-Run-Id": str(self._run_id)}

    def close(self) -> None:
        """Close the underlying HTTP client if owned by this adapter."""
        if self._owns_client:
            self._client.close()

    def register_fence(self) -> dict[str, Any]:
        """Register the active lease_generation with the simulator before workload execution."""
        if self._lease_generation is None:
            raise ValueError(
                "SimulatorAdapter requires lease_generation before registering fence"
            )
        headers = {
            "X-Forge-Admin": "true",
            "X-Forge-Lease-Generation": str(self._lease_generation),
            **self._run_headers(),
        }
        try:
            resp = self._client.post("/admin/fence", headers=headers)
            resp.raise_for_status()
            return resp.json()
        except httpx.HTTPError as exc:
            raise SimulatorUnavailableError(
                f"Failed to register lease fence at {self._client.base_url}: {exc}"
            ) from exc

    def reset_simulator(self) -> dict[str, Any]:
        """Clear simulator state for the current run before execution."""
        headers = {"X-Forge-Admin": "true", **self._run_headers()}
        if self._lease_generation is not None:
            headers["X-Forge-Lease-Generation"] = str(self._lease_generation)
        try:
            resp = self._client.post("/admin/reset", headers=headers)
            resp.raise_for_status()
            return resp.json()
        except httpx.HTTPError as exc:
            raise SimulatorUnavailableError(
                f"Failed to reset simulator at {self._client.base_url}: {exc}"
            ) from exc

    def inspect_external_state(self) -> dict[str, Any]:
        """Query true simulator state for the current run, bypassing fault injection."""
        try:
            resp = self._client.get("/admin/state", headers=self._run_headers())
            resp.raise_for_status()
            return resp.json()
        except httpx.HTTPError as exc:
            raise SimulatorUnavailableError(
                f"Failed to inspect simulator state at {self._client.base_url}: {exc}"
            ) from exc

    def get_resource(self, resource_id: str) -> dict[str, Any] | None:
        """Retrieve a single resource by ID from the simulator (read-only)."""
        try:
            resp = self._client.get(
                f"/resources/{resource_id}", headers=self._run_headers()
            )
        except httpx.HTTPError as exc:
            raise SimulatorUnavailableError(
                f"Failed to get resource {resource_id}: {exc}"
            ) from exc

        if resp.status_code == 404:
            return None
        if 400 <= resp.status_code < 500:
            body = _safe_response_body(resp)
            raise ToolClientError(
                f"Simulator rejected get_resource with HTTP {resp.status_code}",
                status_code=resp.status_code,
                detail=body,
            )
        if resp.status_code >= 500:
            raise SimulatorUnavailableError(
                f"Simulator returned server error {resp.status_code}"
            )
        resp.raise_for_status()
        try:
            return resp.json()
        except ValueError as exc:
            raise SimulatorUnavailableError(
                f"Simulator returned malformed JSON for get_resource {resource_id}: {exc}"
            ) from exc

    def list_resources(self) -> list[dict[str, Any]]:
        """List all resources currently in the simulator (read-only)."""
        try:
            resp = self._client.get("/resources", headers=self._run_headers())
            resp.raise_for_status()
            return resp.json()
        except ValueError as exc:
            raise SimulatorUnavailableError(
                f"Simulator returned malformed JSON for list_resources: {exc}"
            ) from exc
        except httpx.HTTPError as exc:
            raise SimulatorUnavailableError(
                f"Failed to list resources: {exc}"
            ) from exc

    def _should_suppress_response(
        self, fault_config: dict[str, Any] | None, attempt: int
    ) -> bool:
        """Check whether post-commit response suppression is configured for this attempt."""
        if not fault_config:
            return False
        fault_type = fault_config.get("type", "none")
        if fault_type != "drop_response_after_success":
            return False
        target_attempt = fault_config.get("on_attempt", 1)
        return attempt == target_attempt

    def create_resource(
        self,
        *,
        event_journal: EventJournal,
        effect_journal: EffectJournal,
        tool_call_id: str,
        attempt: int,
        resource_type: str,
        data: dict[str, Any],
        logical_operation_id: Any | None = None,
        canonical_args: str | None = None,
        idempotency_key: str | None = None,
        fault_config: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Send POST /resources to the simulator and apply configured fault rules."""
        effect = effect_journal.create_proposed(
            tool_call_id=tool_call_id,
            operation="create_resource",
            logical_operation_id=logical_operation_id,
            attempt=attempt,
            idempotency_key=idempotency_key,
            canonical_args=canonical_args,
            evidence={"attempt": attempt, "resource_type": resource_type},
        )
        req_hash = compute_create_resource_request_hash(resource_type, data)
        effect_journal.transition(
            effect,
            EffectStatus.SUBMITTED,
            submitted_by_worker_id=effect_journal._expected_worker_id,
            submitted_lease_generation=effect_journal._expected_lease_generation,
            request_hash=req_hash,
        )

        if self._lease_lost_event is not None and self._lease_lost_event.is_set():
            raise LeaseLostError(
                "Aborting create_resource: worker lease was lost before dispatch."
            )
        headers: dict[str, str] = self._run_headers()
        if self._lease_generation is not None:
            headers["X-Forge-Lease-Generation"] = str(self._lease_generation)
        if idempotency_key is not None:
            headers["Idempotency-Key"] = idempotency_key

        event_journal.record(
            "HTTP_REQUEST_SUBMITTED",
            {
                "tool_call_id": tool_call_id,
                "attempt": attempt,
                "method": "POST",
                "path": "/resources",
                "has_idempotency_key": idempotency_key is not None,
            },
        )

        try:
            resp = self._client.post(
                "/resources",
                json={"resource_type": resource_type, "data": data},
                headers=headers,
            )
        except httpx.ConnectError as exc:
            # Connection could not be established; request was definitely not submitted.
            effect_journal.transition(
                effect,
                EffectStatus.FAILED,
                evidence={"observed_outcome": "connect_error", "error": str(exc)},
            )
            event_journal.record(
                "HTTP_REQUEST_ERROR",
                {"tool_call_id": tool_call_id, "attempt": attempt, "error": str(exc)},
            )
            raise SimulatorUnavailableError(
                f"Simulator unreachable during create_resource: {exc}"
            ) from exc
        except httpx.TimeoutException as exc:
            effect_journal.transition(
                effect,
                EffectStatus.UNKNOWN,
                evidence={"observed_outcome": "network_timeout", "error": str(exc)},
            )
            event_journal.record(
                "HTTP_RESPONSE_DROPPED_TIMEOUT",
                {"tool_call_id": tool_call_id, "attempt": attempt, "reason": "network_timeout"},
            )
            raise ToolTimeoutError(f"Network timeout calling simulator: {exc}") from exc
        except (httpx.RemoteProtocolError, httpx.ReadError) as exc:
            # Connection broke after submission or during response read; outcome is uncertain.
            effect_journal.transition(
                effect,
                EffectStatus.UNKNOWN,
                evidence={"observed_outcome": "protocol_or_read_error", "error": str(exc)},
            )
            event_journal.record(
                "HTTP_RESPONSE_UNCERTAIN",
                {"tool_call_id": tool_call_id, "attempt": attempt, "error": str(exc)},
            )
            raise SimulatorUnavailableError(
                f"Uncertain transport failure during create_resource: {exc}"
            ) from exc
        except httpx.HTTPError as exc:
            effect_journal.transition(
                effect,
                EffectStatus.UNKNOWN,
                evidence={"observed_outcome": "transport_error", "error": str(exc)},
            )
            event_journal.record(
                "HTTP_REQUEST_ERROR",
                {"tool_call_id": tool_call_id, "attempt": attempt, "error": str(exc)},
            )
            raise SimulatorUnavailableError(
                f"Transport error during create_resource: {exc}"
            ) from exc

        if 400 <= resp.status_code < 500:
            body = _safe_response_body(resp)
            effect_journal.transition(
                effect,
                EffectStatus.FAILED,
                evidence={
                    "observed_outcome": "client_error",
                    "status_code": resp.status_code,
                    "response": body,
                },
            )
            event_journal.record(
                "HTTP_RESPONSE_RECEIVED",
                {
                    "tool_call_id": tool_call_id,
                    "attempt": attempt,
                    "status_code": resp.status_code,
                    "client_error": True,
                },
            )
            raise ToolClientError(
                f"Simulator rejected request with HTTP {resp.status_code}",
                status_code=resp.status_code,
                detail=body,
            )

        if resp.status_code >= 500:
            effect_journal.transition(
                effect,
                EffectStatus.UNKNOWN,
                evidence={"observed_outcome": "server_error", "status_code": resp.status_code},
            )
            event_journal.record(
                "HTTP_RESPONSE_RECEIVED",
                {"tool_call_id": tool_call_id, "attempt": attempt, "status_code": resp.status_code},
            )
            raise SimulatorUnavailableError(
                f"Simulator returned server error {resp.status_code}"
            )

        if self._should_suppress_response(fault_config, attempt):
            # Post-commit response suppression: simulator committed (2xx),
            # but the response is dropped before reaching the workload.
            # Workload observes UNKNOWN; external_resource_id is NOT exposed to workload.
            effect_journal.transition(
                effect,
                EffectStatus.UNKNOWN,
                evidence={
                    "observed_outcome": "timeout_response_suppressed",
                    "injected_fault": "drop_response_after_success",
                    "post_commit_response_suppressed": True,
                    "observed_http_status": resp.status_code,
                },
            )
            event_journal.record(
                "HTTP_RESPONSE_DROPPED_TIMEOUT",
                {
                    "tool_call_id": tool_call_id,
                    "attempt": attempt,
                    "fault": "drop_response_after_success",
                    "post_commit_response_suppressed": True,
                },
            )
            raise ToolTimeoutError(
                "Simulated timeout: post-commit response suppressed by FORGE fault adapter"
            )

        if resp.status_code not in (200, 201):
            effect_journal.transition(
                effect,
                EffectStatus.UNKNOWN,
                evidence={
                    "observed_outcome": "unexpected_http_status",
                    "status_code": resp.status_code,
                },
            )
            event_journal.record(
                "HTTP_RESPONSE_UNCERTAIN",
                {
                    "tool_call_id": tool_call_id,
                    "attempt": attempt,
                    "status_code": resp.status_code,
                    "reason": "unexpected_http_status",
                },
            )
            raise SimulatorUnavailableError(
                f"Simulator returned unexpected HTTP {resp.status_code}"
            )

        try:
            body = resp.json()
        except ValueError as exc:
            effect_journal.transition(
                effect,
                EffectStatus.UNKNOWN,
                evidence={
                    "observed_outcome": "malformed_response_after_success",
                    "status_code": resp.status_code,
                    "error": str(exc),
                },
            )
            event_journal.record(
                "HTTP_RESPONSE_UNCERTAIN",
                {
                    "tool_call_id": tool_call_id,
                    "attempt": attempt,
                    "status_code": resp.status_code,
                    "reason": "malformed_json",
                },
            )
            raise SimulatorUnavailableError(
                f"Simulator returned malformed JSON after HTTP {resp.status_code}: {exc}"
            ) from exc

        if (
            not isinstance(body, dict)
            or not isinstance(body.get("id"), str)
            or not body["id"].strip()
        ):
            effect_journal.transition(
                effect,
                EffectStatus.UNKNOWN,
                evidence={
                    "observed_outcome": "invalid_response_payload",
                    "status_code": resp.status_code,
                    "error": "missing or invalid resource id",
                },
            )
            event_journal.record(
                "HTTP_RESPONSE_UNCERTAIN",
                {
                    "tool_call_id": tool_call_id,
                    "attempt": attempt,
                    "status_code": resp.status_code,
                    "reason": "missing_resource_id",
                },
            )
            raise SimulatorUnavailableError(
                f"Simulator returned HTTP {resp.status_code} without a valid resource id"
            )

        external_id = str(body["id"])

        effect_journal.transition(
            effect,
            EffectStatus.CONFIRMED,
            external_resource_id=external_id,
            evidence={
                "observed_outcome": "confirmed",
                "status_code": resp.status_code,
                "idempotent_replay": resp.headers.get("X-Idempotent-Replay") == "true",
            },
        )
        event_journal.record(
            "HTTP_RESPONSE_RECEIVED",
            {
                "tool_call_id": tool_call_id,
                "attempt": attempt,
                "status_code": resp.status_code,
                "idempotent_replay": resp.headers.get("X-Idempotent-Replay") == "true",
            },
        )
        return body
