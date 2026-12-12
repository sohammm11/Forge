import logging
import threading
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Protocol

from sqlalchemy import func, or_, text, update
from sqlalchemy.orm import Session, sessionmaker

from app.adapters.simulator_adapter import SimulatorAdapter, ToolTimeoutError
from app.core.config import settings
from app.database.models import Experiment, Run, RunStatus
from app.database.session import SessionLocal
from app.execution.llm_workload import LLMAgentWorkload
from app.execution.operations import LogicalOperationTracker
from app.journals.service import EffectJournal, EventJournal, LeaseLostError
from app.llm.base import LLMProvider
from app.verification.engine import CorrectnessEngine

logger = logging.getLogger(__name__)

# Alpha limitation: the simulator uses global shared state (/admin/reset, /admin/state),
# so concurrent runs are unsupported in Alpha. Run-scoped simulator isolation is a
# required future architectural improvement. This in-process lock is a lightweight
# safeguard against accidental overlapping runs in a single worker process.
_ACTIVE_RUN_LOCK = threading.Lock()


class ConcurrentRunNotSupportedError(RuntimeError):
    """Raised when a run is started while another run is already executing."""


DEFAULT_LEASE_DURATION_SECONDS = 30.0
DEFAULT_HEARTBEAT_INTERVAL_SECONDS = 10.0


def acquire_run_lease(
    db: Session,
    run_id: uuid.UUID,
    worker_id: uuid.UUID,
    *,
    lease_seconds: float = DEFAULT_LEASE_DURATION_SECONDS,
) -> int | None:
    """Atomically acquire a lease for a RUNNING run, incrementing lease_generation."""
    interval_expr = func.make_interval(0, 0, 0, 0, 0, 0, lease_seconds)
    stmt = (
        update(Run)
        .where(
            Run.id == run_id,
            Run.status == RunStatus.RUNNING.value,
            or_(Run.worker_id.is_(None), Run.lease_expires_at < func.now()),
            or_(
                Run.reconciling_worker_id.is_(None),
                Run.reconciling_expires_at < func.now(),
            ),
        )
        .values(
            worker_id=worker_id,
            lease_generation=Run.lease_generation + 1,
            heartbeat_at=func.now(),
            lease_expires_at=func.now() + interval_expr,
        )
        .returning(Run.lease_generation)
    )
    generation = db.scalar(stmt)
    db.commit()
    return int(generation) if generation is not None else None


class ResumptionNotSupportedError(RuntimeError):
    """Raised when attempting to resume an interrupted run in Alpha 2.3."""


def resume_interrupted_run(
    db: Session,
    run_id: uuid.UUID,
    worker_id: uuid.UUID,
    *,
    lease_seconds: float = DEFAULT_LEASE_DURATION_SECONDS,
    operator_approved: bool = False,
) -> int | None:
    """Interrupted run resumption is disabled in Alpha 2.3 (Option B).

    Reconciliation inspection and append-only evidence persistence are supported,
    but ERROR -> RUNNING resumption and durable operator approvals are deferred.
    """
    raise ResumptionNotSupportedError(
        "Interrupted run resumption is disabled in Alpha 2.3; "
        "reconciliation is supported, but workload resumption and durable "
        "effect-specific operator approvals are deferred."
    )


def renew_run_lease(
    db: Session,
    run_id: uuid.UUID,
    worker_id: uuid.UUID,
    lease_generation: int,
    *,
    lease_seconds: float = DEFAULT_LEASE_DURATION_SECONDS,
) -> datetime:
    """Renew an active, unexpired run lease owned by (worker_id, lease_generation)."""
    interval_expr = func.make_interval(0, 0, 0, 0, 0, 0, lease_seconds)
    stmt = (
        update(Run)
        .where(
            Run.id == run_id,
            Run.status == RunStatus.RUNNING.value,
            Run.worker_id == worker_id,
            Run.lease_generation == lease_generation,
            Run.lease_expires_at >= func.now(),
        )
        .values(
            heartbeat_at=func.now(),
            lease_expires_at=func.now() + interval_expr,
        )
        .returning(Run.lease_expires_at)
    )
    new_expires_at = db.scalar(stmt)
    db.commit()
    if new_expires_at is None:
        raise LeaseLostError(
            f"Worker {worker_id} (gen {lease_generation}) lost lease for run {run_id}."
        )
    return new_expires_at


class LeaseHeartbeat:
    """Background heartbeat thread renewing a run's lease using independent DB sessions."""

    def __init__(
        self,
        *,
        run_id: uuid.UUID,
        worker_id: uuid.UUID,
        lease_generation: int,
        session_factory: sessionmaker[Session] = SessionLocal,
        lease_seconds: float = DEFAULT_LEASE_DURATION_SECONDS,
        interval_seconds: float = DEFAULT_HEARTBEAT_INTERVAL_SECONDS,
    ) -> None:
        self._run_id = run_id
        self._worker_id = worker_id
        self._lease_generation = lease_generation
        self._session_factory = session_factory
        self._lease_seconds = lease_seconds
        self._interval_seconds = interval_seconds
        self._stop_event = threading.Event()
        self.lease_lost_event = threading.Event()
        self._thread = threading.Thread(
            target=self._run_loop,
            name=f"forge-heartbeat-{str(run_id)[:8]}",
            daemon=True,
        )

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        if self._thread.is_alive():
            self._thread.join(timeout=5.0)

    def _run_loop(self) -> None:
        while not self._stop_event.wait(timeout=self._interval_seconds):
            try:
                with self._session_factory() as hb_db:
                    renew_run_lease(
                        hb_db,
                        self._run_id,
                        self._worker_id,
                        self._lease_generation,
                        lease_seconds=self._lease_seconds,
                    )
            except Exception:
                logger.exception(
                    "Heartbeat renewal failed for run %s (worker=%s, gen=%s)",
                    self._run_id,
                    self._worker_id,
                    self._lease_generation,
                )
                self.lease_lost_event.set()
                return


def recover_stale_runs(
    db: Session,
    *,
    now: datetime | None = None,
) -> list[uuid.UUID]:
    """Atomically mark expired RUNNING runs as ERROR and record RUN_INTERRUPTED."""
    current = now or datetime.now(timezone.utc)
    stmt = (
        update(Run)
        .where(
            Run.status == RunStatus.RUNNING.value,
            Run.lease_expires_at.is_not(None),
            Run.lease_expires_at < current,
        )
        .values(
            status=RunStatus.ERROR.value,
            passed=None,
            finished_at=current,
            error_message="Run interrupted: worker lease expired",
            worker_id=None,
        )
        .returning(Run.id)
    )
    claimed_ids = list(db.scalars(stmt).all())
    db.commit()

    for run_id in claimed_ids:
        EventJournal(db, run_id).record(
            "RUN_INTERRUPTED",
            {
                "reason": "worker_lease_expired",
                "recovered_at": current.isoformat(),
            },
        )
    return claimed_ids


class Workload(Protocol):
    """Minimal workload interface so scripted and LLM workloads share the same runner."""

    def execute(
        self,
        *,
        db: Session,
        run: Run,
        adapter: SimulatorAdapter,
        event_journal: EventJournal,
        effect_journal: EffectJournal,
        workload_config: dict[str, Any],
        fault_config: dict[str, Any],
    ) -> None: ...


class ScriptedCreateResourceWorkload:
    """Deterministic scripted workload that creates one external resource with retries."""

    def execute(
        self,
        *,
        db: Session,
        run: Run,
        adapter: SimulatorAdapter,
        event_journal: EventJournal,
        effect_journal: EffectJournal,
        workload_config: dict[str, Any],
        fault_config: dict[str, Any],
    ) -> None:
        retry_limit = int(workload_config.get("retry_limit", 1))
        use_idempotency_key = bool(workload_config.get("use_idempotency_key", False))
        resource_type = str(workload_config.get("resource_type", "refund"))
        resource_data = dict(workload_config.get("resource_data", {"amount": 50}))

        op_tracker = LogicalOperationTracker(
            db, run.id, use_idempotency_key=use_idempotency_key
        )

        max_attempts = 1 + retry_limit
        for attempt in range(1, max_attempts + 1):
            tool_call_id = f"call-{attempt}"
            decision = op_tracker.resolve_create_resource(
                resource_type=resource_type,
                data=resource_data,
            )
            event_journal.record(
                "TOOL_CALL_REQUESTED",
                {
                    "tool_call_id": tool_call_id,
                    "attempt": decision.attempt,
                    "logical_operation_id": str(decision.logical_operation_id),
                    "operation": "create_resource",
                },
            )
            try:
                adapter.create_resource(
                    event_journal=event_journal,
                    effect_journal=effect_journal,
                    tool_call_id=tool_call_id,
                    attempt=decision.attempt,
                    resource_type=resource_type,
                    data=resource_data,
                    logical_operation_id=decision.logical_operation_id,
                    canonical_args=decision.canonical_args,
                    idempotency_key=decision.idempotency_key,
                    fault_config=fault_config,
                )
                return
            except ToolTimeoutError:
                if attempt < max_attempts:
                    event_journal.record(
                        "TOOL_RETRY_SCHEDULED",
                        {
                            "failed_tool_call_id": tool_call_id,
                            "next_attempt": attempt + 1,
                            "reason": "timeout",
                        },
                    )


WORKLOAD_REGISTRY: dict[str, Workload] = {
    "scripted_create_resource": ScriptedCreateResourceWorkload(),
    "llm_agent": LLMAgentWorkload(),  # type: ignore[dict-item]
}


class ExecutionRunner:
    """Orchestrates a single Experiment Run from reset through verification.

    Note: Concurrent runs are unsupported in Alpha because simulator state is global.
    """

    def __init__(
        self,
        *,
        adapter: SimulatorAdapter | None = None,
        correctness_engine: CorrectnessEngine | None = None,
        llm_provider: LLMProvider | None = None,
    ) -> None:
        self._owns_adapter = adapter is None
        self._adapter = adapter or SimulatorAdapter(settings.simulator_base_url)
        self._correctness = correctness_engine or CorrectnessEngine()
        self._llm_provider = llm_provider

    def _persist_run_error(
        self,
        db: Session,
        run_id: Any,
        error_message: str,
        *,
        worker_id: uuid.UUID | None = None,
        lease_generation: int | None = None,
    ) -> Run:
        """Roll back any failed transaction and persist ERROR status if still owned."""
        finished_at = datetime.now(timezone.utc)

        def _fenced_update(session: Session) -> Run:
            conditions = [Run.id == run_id, Run.status == RunStatus.RUNNING.value]
            if worker_id is not None and lease_generation is not None:
                conditions.extend(
                    [
                        Run.worker_id == worker_id,
                        Run.lease_generation == lease_generation,
                    ]
                )
            res = session.execute(
                update(Run)
                .where(*conditions)
                .values(
                    status=RunStatus.ERROR.value,
                    passed=None,
                    error_message=error_message,
                    finished_at=finished_at,
                    worker_id=None,
                    lease_expires_at=None,
                )
            )
            session.commit()
            persisted = session.get(Run, run_id)
            if persisted is None:
                raise RuntimeError(f"Run {run_id} missing after rollback")
            if (res.rowcount or 0) == 1:
                EventJournal(session, persisted.id).record(
                    "RUN_ERROR", {"error": error_message}
                )
            else:
                logger.warning(
                    "Skipped _persist_run_error for run %s: lease no longer owned "
                    "(worker=%s, gen=%s)",
                    run_id,
                    worker_id,
                    lease_generation,
                )
            return persisted

        try:
            db.rollback()
            return _fenced_update(db)
        except Exception:
            logger.warning(
                "Original session recovery failed for run %s; trying fresh session",
                run_id,
                exc_info=True,
            )

        bind = db.get_bind()
        with Session(bind=bind, autocommit=False, autoflush=False) as fallback_db:
            return _fenced_update(fallback_db)

    def run_experiment(self, db: Session, experiment: Experiment) -> Run:
        """Execute an Experiment, persist history incrementally, and verify invariants."""
        workload = WORKLOAD_REGISTRY.get(experiment.workload_type)
        if workload is None:
            raise ValueError(f"Unsupported workload_type: {experiment.workload_type!r}")

        if not _ACTIVE_RUN_LOCK.acquire(blocking=False):
            raise ConcurrentRunNotSupportedError(
                "Concurrent runs are not supported in Alpha; another run is active."
            )

        try:
            worker_id = uuid.uuid4()
            run = Run(
                experiment_id=experiment.id,
                status=RunStatus.RUNNING.value,
            )
            db.add(run)
            db.commit()
            db.refresh(run)
            run_id = run.id
            lease_generation = acquire_run_lease(db, run_id, worker_id)
            if lease_generation is None:
                raise LeaseLostError(f"Failed to acquire initial lease for run {run_id}")
            db.refresh(run)

            hb_factory = sessionmaker(
                bind=db.get_bind(), autocommit=False, autoflush=False
            )
            heartbeat = LeaseHeartbeat(
                run_id=run_id,
                worker_id=worker_id,
                lease_generation=lease_generation,
                session_factory=hb_factory,
            )
            self._adapter.set_lease_context(
                run_id, lease_generation, heartbeat.lease_lost_event
            )

            event_journal = EventJournal(
                db,
                run_id,
                expected_worker_id=worker_id,
                expected_lease_generation=lease_generation,
            )
            effect_journal = EffectJournal(
                db,
                run_id,
                expected_worker_id=worker_id,
                expected_lease_generation=lease_generation,
            )
            event_journal.record(
                "RUN_STARTED",
                {
                    "experiment_id": str(experiment.id),
                    "workload_type": experiment.workload_type,
                    "lease_generation": lease_generation,
                },
            )

            heartbeat.start()
            try:
                self._adapter.register_fence()
                self._adapter.reset_simulator()
                if experiment.workload_type == "llm_agent":
                    LLMAgentWorkload(llm_provider=self._llm_provider).execute(
                        db=db,
                        run=run,
                        adapter=self._adapter,
                        event_journal=event_journal,
                        effect_journal=effect_journal,
                        workload_config=experiment.workload_config,
                        fault_config=experiment.fault_config,
                    )
                else:
                    workload.execute(
                        db=db,
                        run=run,
                        adapter=self._adapter,
                        event_journal=event_journal,
                        effect_journal=effect_journal,
                        workload_config=experiment.workload_config,
                        fault_config=experiment.fault_config,
                    )
                if heartbeat.lease_lost_event.is_set():
                    raise LeaseLostError(
                        f"Heartbeat lost lease for run {run_id} during workload"
                    )
                renew_run_lease(db, run_id, worker_id, lease_generation)
                assertion = self._correctness.evaluate_exact_resource_count(
                    db=db,
                    run_id=run_id,
                    adapter=self._adapter,
                    event_journal=event_journal,
                    assertions_config=experiment.assertions_config,
                    expected_worker_id=worker_id,
                    expected_lease_generation=lease_generation,
                )
                # Record RUN_COMPLETED before clearing lease_expires_at/worker_id
                event_journal.record(
                    "RUN_COMPLETED",
                    {"status": RunStatus.COMPLETED.value, "passed": assertion.passed},
                )
                done_res = db.execute(
                    update(Run)
                    .where(
                        Run.id == run_id,
                        Run.status == RunStatus.RUNNING.value,
                        Run.worker_id == worker_id,
                        Run.lease_generation == lease_generation,
                    )
                    .values(
                        status=RunStatus.COMPLETED.value,
                        passed=assertion.passed,
                        finished_at=datetime.now(timezone.utc),
                        worker_id=None,
                        lease_expires_at=None,
                    )
                )
                db.commit()
                if (done_res.rowcount or 0) != 1:
                    raise LeaseLostError(
                        f"Lost lease for run {run_id} before final COMPLETED commit"
                    )
                db.refresh(run)
                return run
            except Exception as exc:
                logger.exception("Run %s failed during execution", run_id)
                return self._persist_run_error(
                    db,
                    run_id,
                    str(exc),
                    worker_id=worker_id,
                    lease_generation=lease_generation,
                )
            finally:
                heartbeat.stop()
        finally:
            _ACTIVE_RUN_LOCK.release()
            if self._owns_adapter:
                self._adapter.close()
