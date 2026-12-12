import json
import subprocess
import sys
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from sqlalchemy import text

from app.adapters.simulator_adapter import SimulatorAdapter, ToolClientError
from app.core.config import settings
from app.database.models import EffectStatus, Experiment, Run, RunStatus
from app.execution.runner import (
    ExecutionRunner,
    LeaseHeartbeat,
    acquire_run_lease,
    renew_run_lease,
)
from app.journals.service import EffectJournal, EventJournal, LeaseLostError


def test_multiprocess_two_workers_race_acquire_expired_run(
    db_session_factory, test_engine
) -> None:
    """A: Two separate OS processes race acquire_run_lease on one expired run; exactly one wins."""
    past = datetime.now(timezone.utc) - timedelta(seconds=60)
    with db_session_factory() as db:
        exp = Experiment(name="MP Acquire Race", workload_type="scripted_create_resource")
        db.add(exp)
        db.flush()
        run = Run(
            experiment_id=exp.id,
            status=RunStatus.RUNNING.value,
            worker_id=uuid.uuid4(),
            lease_generation=1,
            heartbeat_at=past,
            lease_expires_at=past + timedelta(seconds=5),
        )
        db.add(run)
        db.commit()
        run_id = str(run.id)

    db_url = test_engine.url.render_as_string(hide_password=False)
    script = (
        "import json, sys, uuid; "
        "from sqlalchemy import create_engine; "
        "from sqlalchemy.orm import sessionmaker; "
        "from app.execution.runner import acquire_run_lease; "
        "eng = create_engine(sys.argv[1]); "
        "S = sessionmaker(bind=eng); "
        "db = S(); "
        "gen = acquire_run_lease(db, uuid.UUID(sys.argv[2]), uuid.uuid4()); "
        "print(json.dumps(gen))"
    )
    p1 = subprocess.Popen(
        [sys.executable, "-c", script, db_url, run_id],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    p2 = subprocess.Popen(
        [sys.executable, "-c", script, db_url, run_id],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    out1, err1 = p1.communicate(timeout=15)
    out2, err2 = p2.communicate(timeout=15)
    assert p1.returncode == 0, err1
    assert p2.returncode == 0, err2

    g1 = json.loads(out1.strip())
    g2 = json.loads(out2.strip())
    winners = [g for g in (g1, g2) if g is not None]
    assert winners == [2]


def test_expired_owner_cannot_renew_lease(db_session_factory) -> None:
    """B: An expired owner cannot renew its own lease even before another worker claims it."""
    worker_a = uuid.uuid4()
    past = datetime.now(timezone.utc) - timedelta(seconds=60)
    with db_session_factory() as db:
        exp = Experiment(name="Expired Renew", workload_type="scripted_create_resource")
        db.add(exp)
        db.flush()
        run = Run(
            experiment_id=exp.id,
            status=RunStatus.RUNNING.value,
            worker_id=worker_a,
            lease_generation=1,
            heartbeat_at=past,
            lease_expires_at=past + timedelta(seconds=5),
        )
        db.add(run)
        db.commit()

        with pytest.raises(LeaseLostError):
            renew_run_lease(db, run.id, worker_a, 1)


def test_stale_worker_fenced_from_renew_events_effects_and_status(
    db_session_factory,
) -> None:
    """C & G: Worker A expires, Worker B acquires gen 2; Worker A cannot renew, write events/effects, or overwrite status."""
    worker_a = uuid.uuid4()
    worker_b = uuid.uuid4()
    past = datetime.now(timezone.utc) - timedelta(seconds=60)

    with db_session_factory() as db:
        exp = Experiment(name="Fencing Test", workload_type="scripted_create_resource")
        db.add(exp)
        db.flush()
        run = Run(
            experiment_id=exp.id,
            status=RunStatus.RUNNING.value,
            worker_id=worker_a,
            lease_generation=1,
            heartbeat_at=past,
            lease_expires_at=past + timedelta(seconds=5),
        )
        db.add(run)
        db.commit()
        run_id = run.id

        gen_b = acquire_run_lease(db, run_id, worker_b)
        assert gen_b == 2

        # Worker A cannot renew
        with pytest.raises(LeaseLostError):
            renew_run_lease(db, run_id, worker_a, 1)

        # Worker A cannot append events
        stale_ev = EventJournal(
            db, run_id, expected_worker_id=worker_a, expected_lease_generation=1
        )
        with pytest.raises(LeaseLostError):
            stale_ev.record("STALE_EVENT", {})

        # Worker A cannot create effects
        stale_eff = EffectJournal(
            db, run_id, expected_worker_id=worker_a, expected_lease_generation=1
        )
        with pytest.raises(LeaseLostError):
            stale_eff.create_proposed(
                tool_call_id="stale-call",
                operation="create_resource",
            )

        # G: _persist_run_error from Worker A (gen 1) cannot overwrite Worker B's run
        runner = ExecutionRunner(
            adapter=SimulatorAdapter(settings.simulator_base_url, run_id=run_id)
        )
        try:
            persisted = runner._persist_run_error(
                db,
                run_id,
                "stale error",
                worker_id=worker_a,
                lease_generation=1,
            )
            assert persisted.status == RunStatus.RUNNING.value
            assert persisted.worker_id == worker_b
            assert persisted.lease_generation == 2
        finally:
            runner._adapter.close()


def test_heartbeat_keeps_lease_valid_during_slow_workload(
    db_session_factory,
) -> None:
    """D: LeaseHeartbeat renews lease in background while synchronous workload runs longer than lease."""
    worker_id = uuid.uuid4()
    with db_session_factory() as db:
        exp = Experiment(name="Heartbeat Slow", workload_type="scripted_create_resource")
        db.add(exp)
        db.flush()
        run = Run(experiment_id=exp.id, status=RunStatus.RUNNING.value)
        db.add(run)
        db.commit()
        run_id = run.id

        gen = acquire_run_lease(db, run_id, worker_id, lease_seconds=0.4)
        assert gen == 1

        hb = LeaseHeartbeat(
            run_id=run_id,
            worker_id=worker_id,
            lease_generation=gen,
            session_factory=db_session_factory,
            lease_seconds=0.4,
            interval_seconds=0.1,
        )
        hb.start()
        try:
            time.sleep(0.65)
            assert not hb.lease_lost_event.is_set()
            # Lease is still valid in PostgreSQL
            still_valid = db.scalar(
                text(
                    "SELECT lease_expires_at >= now() FROM runs WHERE id = :rid"
                ).bindparams(rid=run_id)
            )
            assert still_valid is True
        finally:
            hb.stop()


def test_lease_lost_signal_blocks_simulator_dispatch(db_session_factory) -> None:
    """E: If lease_lost_event is set, SimulatorAdapter.create_resource raises LeaseLostError before HTTP."""
    lost_event = threading.Event()
    lost_event.set()
    adapter = SimulatorAdapter(
        settings.simulator_base_url,
        run_id=uuid.uuid4(),
        lease_generation=1,
        lease_lost_event=lost_event,
    )
    try:
        with db_session_factory() as db:
            exp = Experiment(name="Blocked Dispatch", workload_type="scripted_create_resource")
            db.add(exp)
            db.flush()
            run = Run(experiment_id=exp.id, status=RunStatus.RUNNING.value)
            db.add(run)
            db.commit()

            with pytest.raises(LeaseLostError):
                adapter.create_resource(
                    event_journal=EventJournal(db, run.id),
                    effect_journal=EffectJournal(db, run.id),
                    tool_call_id="call-1",
                    attempt=1,
                    resource_type="refund",
                    data={"amount": 10},
                )
    finally:
        adapter.close()


def test_simulator_rejects_stale_lease_generation(db_session_factory) -> None:
    """F: Simulator rejects X-Forge-Lease-Generation < max_generation with HTTP 409."""
    run_id = uuid.uuid4()
    adapter_gen2 = SimulatorAdapter(
        settings.simulator_base_url, run_id=run_id, lease_generation=2
    )
    adapter_gen1 = SimulatorAdapter(
        settings.simulator_base_url, run_id=run_id, lease_generation=1
    )
    try:
        adapter_gen2.reset_simulator()
        with db_session_factory() as db:
            exp = Experiment(name="Sim Fence", workload_type="scripted_create_resource")
            db.add(exp)
            db.flush()
            run = Run(experiment_id=exp.id, status=RunStatus.RUNNING.value)
            db.add(run)
            db.commit()

            # Gen 2 succeeds
            adapter_gen2.create_resource(
                event_journal=EventJournal(db, run.id),
                effect_journal=EffectJournal(db, run.id),
                tool_call_id="call-gen2",
                attempt=1,
                resource_type="refund",
                data={"amount": 25},
            )

            # Stale Gen 1 is rejected with 409
            with pytest.raises(ToolClientError) as exc_info:
                adapter_gen1.create_resource(
                    event_journal=EventJournal(db, run.id),
                    effect_journal=EffectJournal(db, run.id),
                    tool_call_id="call-gen1",
                    attempt=1,
                    resource_type="refund",
                    data={"amount": 25},
                )
            assert exc_info.value.status_code == 409
    finally:
        adapter_gen2.close()
        adapter_gen1.close()


def test_heartbeat_threads_stopped_and_joined_after_success_and_failure(
    client, db_session_factory
) -> None:
    """H: No forge-heartbeat-* threads remain alive after successful or failed runs."""
    exp_id = client.post(
        "/experiments",
        json={"name": "HB Cleanup", "workload_type": "scripted_create_resource"},
    ).json()["id"]

    ok_resp = client.post(f"/experiments/{exp_id}/runs")
    assert ok_resp.status_code == 201
    assert not any(t.name.startswith("forge-heartbeat-") for t in threading.enumerate())

    with db_session_factory() as db:
        exp = db.get(Experiment, uuid.UUID(exp_id))
        assert exp is not None
        bad_adapter = SimulatorAdapter("http://127.0.0.1:59999", timeout_seconds=0.5)
        try:
            err_run = ExecutionRunner(adapter=bad_adapter).run_experiment(db, exp)
            assert err_run.status == RunStatus.ERROR.value
        finally:
            bad_adapter.close()
    assert not any(t.name.startswith("forge-heartbeat-") for t in threading.enumerate())


def test_registration_failure_prevents_workload_execution(
    db_session_factory, monkeypatch
) -> None:
    """E: If register_fence() fails, workload.execute() is never called and Run is ERROR."""
    from app.adapters.simulator_adapter import SimulatorUnavailableError
    from app.execution import runner as runner_mod

    called = False

    class _SpyWorkload:
        def execute(self, **_kwargs) -> None:
            nonlocal called
            called = True

    orig = runner_mod.WORKLOAD_REGISTRY["scripted_create_resource"]
    runner_mod.WORKLOAD_REGISTRY["scripted_create_resource"] = _SpyWorkload()  # type: ignore[assignment]
    try:
        bad_adapter = SimulatorAdapter("http://127.0.0.1:59999", timeout_seconds=0.5)
        try:
            with db_session_factory() as db:
                exp = Experiment(
                    name="Fence Fail", workload_type="scripted_create_resource"
                )
                db.add(exp)
                db.commit()
                db.refresh(exp)

                run = ExecutionRunner(adapter=bad_adapter).run_experiment(db, exp)
                assert run.status == RunStatus.ERROR.value
                assert called is False
        finally:
            bad_adapter.close()
    finally:
        runner_mod.WORKLOAD_REGISTRY["scripted_create_resource"] = orig


def test_stale_generation_cannot_persist_assertion_result(
    db_session_factory,
) -> None:
    """F: A stale worker (gen 1) cannot commit AssertionResult after Worker B acquires gen 2."""
    from app.verification.engine import CorrectnessEngine

    worker_a = uuid.uuid4()
    worker_b = uuid.uuid4()
    past = datetime.now(timezone.utc) - timedelta(seconds=60)

    with db_session_factory() as db:
        exp = Experiment(name="Assertion Fence", workload_type="scripted_create_resource")
        db.add(exp)
        db.flush()
        run = Run(
            experiment_id=exp.id,
            status=RunStatus.RUNNING.value,
            worker_id=worker_a,
            lease_generation=1,
            heartbeat_at=past,
            lease_expires_at=past + timedelta(seconds=5),
        )
        db.add(run)
        db.commit()
        run_id = run.id

        gen_b = acquire_run_lease(db, run_id, worker_b)
        assert gen_b == 2

        adapter = SimulatorAdapter(
            settings.simulator_base_url, run_id=run_id, lease_generation=1
        )
        try:
            with pytest.raises(LeaseLostError):
                CorrectnessEngine().evaluate_exact_resource_count(
                    db=db,
                    run_id=run_id,
                    adapter=adapter,
                    event_journal=EventJournal(
                        db,
                        run_id,
                        expected_worker_id=worker_a,
                        expected_lease_generation=1,
                    ),
                    assertions_config={"expected_resource_count": 1},
                    expected_worker_id=worker_a,
                    expected_lease_generation=1,
                )
        finally:
            adapter.close()


def test_assertion_for_update_blocks_competing_lease_acquisition_until_commit(
    db_session_factory,
) -> None:
    """TOCTOU fix: CorrectnessEngine holds FOR UPDATE on Run until AssertionResult commits."""
    from app.database.models import AssertionResult
    from app.verification.engine import CorrectnessEngine

    worker_a = uuid.uuid4()
    worker_b = uuid.uuid4()

    with db_session_factory() as db:
        exp = Experiment(name="Assertion TOCTOU", workload_type="scripted_create_resource")
        db.add(exp)
        db.flush()
        run = Run(experiment_id=exp.id, status=RunStatus.RUNNING.value)
        db.add(run)
        db.commit()
        run_id = run.id
        gen_a = acquire_run_lease(db, run_id, worker_a, lease_seconds=2.0)
        assert gen_a == 1

    lock_acquired = threading.Event()
    start_b = threading.Event()
    b_started = threading.Event()
    release_a = threading.Event()
    b_finished = threading.Event()
    a_result: dict[str, Any] = {}
    b_result: dict[str, Any] = {}

    def _worker_a_tx() -> None:
        with db_session_factory() as db_a:
            adapter_a = SimulatorAdapter(
                settings.simulator_base_url, run_id=run_id, lease_generation=gen_a
            )
            adapter_a.register_fence()
            adapter_a.reset_simulator()
            orig_commit = db_a.commit

            def _pausing_commit() -> None:
                # Pause right after _assert_lease_ownership() acquired FOR UPDATE, before commit
                lock_acquired.set()
                assert release_a.wait(timeout=5.0)
                db_a.commit = orig_commit  # type: ignore[method-assign]
                orig_commit()

            db_a.commit = _pausing_commit  # type: ignore[method-assign]
            try:
                res = CorrectnessEngine().evaluate_exact_resource_count(
                    db=db_a,
                    run_id=run_id,
                    adapter=adapter_a,
                    event_journal=EventJournal(
                        db_a,
                        run_id,
                        expected_worker_id=worker_a,
                        expected_lease_generation=gen_a,
                    ),
                    assertions_config={"expected_resource_count": 0},
                    expected_worker_id=worker_a,
                    expected_lease_generation=gen_a,
                )
                a_result["assertion_id"] = res.id
            except LeaseLostError as exc:
                a_result["error"] = exc
            finally:
                adapter_a.close()

    def _worker_b_acquire() -> None:
        assert start_b.wait(timeout=5.0)
        b_started.set()
        with db_session_factory() as db_b:
            b_result["gen"] = acquire_run_lease(db_b, run_id, worker_b)
        b_finished.set()

    ta = threading.Thread(target=_worker_a_tx, daemon=True)
    tb = threading.Thread(target=_worker_b_acquire, daemon=True)
    ta.start()
    tb.start()

    try:
        assert lock_acquired.wait(timeout=5.0)
        # Observe lease expiry using PostgreSQL database time (no arbitrary sleep)
        with db_session_factory() as db_obs:
            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline:
                expired = db_obs.scalar(
                    text("SELECT lease_expires_at < clock_timestamp() FROM runs WHERE id = :rid").bindparams(
                        rid=run_id
                    )
                )
                if expired:
                    break
            assert expired is True

        start_b.set()
        assert b_started.wait(timeout=5.0)
        # While Worker A holds FOR UPDATE, Worker B must remain blocked
        assert not b_finished.wait(timeout=0.15)
    finally:
        release_a.set()
        ta.join(timeout=5.0)
        tb.join(timeout=5.0)

    assert b_finished.is_set()
    assert b_result["gen"] == 2
    assert isinstance(a_result.get("error"), LeaseLostError)

    with db_session_factory() as db:
        from sqlalchemy import select

        persisted_list = db.scalars(
            select(AssertionResult).where(AssertionResult.run_id == run_id)
        ).all()
        assert len(persisted_list) == 1

        # Stale Worker A (gen 1) cannot persist another AssertionResult after B acquired gen 2
        adapter_stale = SimulatorAdapter(
            settings.simulator_base_url, run_id=run_id, lease_generation=1
        )
        try:
            with pytest.raises(LeaseLostError):
                CorrectnessEngine().evaluate_exact_resource_count(
                    db=db,
                    run_id=run_id,
                    adapter=adapter_stale,
                    event_journal=EventJournal(
                        db,
                        run_id,
                        expected_worker_id=worker_a,
                        expected_lease_generation=1,
                    ),
                    assertions_config={"expected_resource_count": 0},
                    expected_worker_id=worker_a,
                    expected_lease_generation=1,
                )
        finally:
            adapter_stale.close()
