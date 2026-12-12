import subprocess
import sys
import uuid
from datetime import datetime, timedelta, timezone

import httpx
import pytest

from app.core.config import settings
from app.database.models import Effect, EffectStatus, Experiment, Run, RunStatus
from app.execution.runner import (
    LeaseLostError,
    acquire_run_lease,
    recover_stale_runs,
    renew_run_lease,
)
from app.journals.service import EffectJournal, EventJournal


def test_active_lease_prevents_other_worker_and_stale_recovery(
    db_session_factory,
) -> None:
    """Active lease blocks another worker from claiming and is not marked stale."""
    worker_a = uuid.uuid4()
    worker_b = uuid.uuid4()
    now = datetime.now(timezone.utc)

    with db_session_factory() as db:
        exp = Experiment(name="Active Lease", workload_type="scripted_create_resource")
        db.add(exp)
        db.flush()
        run = Run(
            experiment_id=exp.id,
            status=RunStatus.RUNNING.value,
            worker_id=worker_a,
            heartbeat_at=now,
            lease_expires_at=now + timedelta(seconds=30),
        )
        db.add(run)
        db.commit()
        run_id = run.id

        assert acquire_run_lease(db, run_id, worker_b) is None
        assert recover_stale_runs(db, now=now) == []

        db.refresh(run)
        assert run.status == RunStatus.RUNNING.value
        assert run.worker_id == worker_a


def test_expired_lease_can_be_claimed_and_renewed(db_session_factory) -> None:
    """Expired lease can be claimed by a new worker and renewed via heartbeat."""
    worker_a = uuid.uuid4()
    worker_b = uuid.uuid4()
    past = datetime.now(timezone.utc) - timedelta(seconds=60)
    now = datetime.now(timezone.utc)

    with db_session_factory() as db:
        exp = Experiment(name="Expired Lease", workload_type="scripted_create_resource")
        db.add(exp)
        db.flush()
        run = Run(
            experiment_id=exp.id,
            status=RunStatus.RUNNING.value,
            worker_id=worker_a,
            heartbeat_at=past,
            lease_expires_at=past + timedelta(seconds=10),
        )
        db.add(run)
        db.commit()
        run_id = run.id

        gen = acquire_run_lease(db, run_id, worker_b, lease_seconds=30)
        assert gen == 1
        new_exp = renew_run_lease(db, run_id, worker_b, gen, lease_seconds=30)
        assert new_exp > now


def test_lease_renewal_failure_raises_lease_lost_error(db_session_factory) -> None:
    """If ownership is lost, renew_run_lease raises LeaseLostError."""
    worker_a = uuid.uuid4()
    worker_b = uuid.uuid4()
    now = datetime.now(timezone.utc)

    with db_session_factory() as db:
        exp = Experiment(name="Lost Lease", workload_type="scripted_create_resource")
        db.add(exp)
        db.flush()
        run = Run(
            experiment_id=exp.id,
            status=RunStatus.RUNNING.value,
            worker_id=worker_b,
            heartbeat_at=now,
            lease_expires_at=now + timedelta(seconds=30),
        )
        db.add(run)
        db.commit()

        with pytest.raises(LeaseLostError):
            renew_run_lease(db, run.id, worker_a, 1)


def test_interrupted_run_preserves_effects_events_and_simulator_state(
    client, db_session_factory
) -> None:
    """recover_stale_runs preserves SUBMITTED effects, appends RUN_INTERRUPTED, and does not reset simulator."""
    past = datetime.now(timezone.utc) - timedelta(seconds=60)
    with db_session_factory() as db:
        exp = Experiment(name="Stale Run", workload_type="scripted_create_resource")
        db.add(exp)
        db.flush()
        run = Run(
            experiment_id=exp.id,
            status=RunStatus.RUNNING.value,
            worker_id=uuid.uuid4(),
            heartbeat_at=past,
            lease_expires_at=past + timedelta(seconds=5),
        )
        db.add(run)
        db.commit()
        run_id = run.id

        EventJournal(db, run_id).record("RUN_STARTED", {"experiment_id": str(exp.id)})
        eff = EffectJournal(db, run_id).create_proposed(
            tool_call_id="call-1",
            operation="create_resource",
            logical_operation_id=uuid.uuid4(),
            attempt=1,
            canonical_args={"resource_type": "refund", "data": {"amount": 99}},
        )
        EffectJournal(db, run_id).transition(eff, EffectStatus.SUBMITTED)

        # Create a resource in simulator under this run_id
        sim_resp = httpx.post(
            f"{settings.simulator_base_url}/resources",
            json={"resource_type": "refund", "data": {"amount": 99}},
            headers={"X-Forge-Run-Id": str(run_id)},
            timeout=5.0,
        )
        assert sim_resp.status_code == 201

    resp = client.post("/runs/recover-stale")
    assert resp.status_code == 200
    assert str(run_id) in resp.json()["recovered_run_ids"]

    # Effects remain SUBMITTED (not retried, not marked FAILED)
    effects = client.get(f"/runs/{run_id}/effects").json()
    assert len(effects) == 1
    assert effects[0]["status"] == EffectStatus.SUBMITTED.value

    # RUN_INTERRUPTED appended
    events = client.get(f"/runs/{run_id}/events").json()
    assert events[-1]["event_type"] == "RUN_INTERRUPTED"

    # Simulator state untouched
    sim_state = httpx.get(
        f"{settings.simulator_base_url}/admin/state",
        headers={"X-Forge-Run-Id": str(run_id)},
        timeout=5.0,
    ).json()
    assert sim_state["resource_count"] == 1


def test_multiprocess_two_workers_cannot_claim_same_stale_run(
    db_session_factory, test_engine
) -> None:
    """Two separate OS processes racing recover_stale_runs: exactly one claims the stale run."""
    past = datetime.now(timezone.utc) - timedelta(seconds=60)
    with db_session_factory() as db:
        exp = Experiment(name="Multiprocess Race", workload_type="scripted_create_resource")
        db.add(exp)
        db.flush()
        run = Run(
            experiment_id=exp.id,
            status=RunStatus.RUNNING.value,
            worker_id=uuid.uuid4(),
            heartbeat_at=past,
            lease_expires_at=past + timedelta(seconds=5),
        )
        db.add(run)
        db.commit()
        run_id = str(run.id)

    db_url = test_engine.url.render_as_string(hide_password=False)
    script = (
        "import json, sys; "
        "from sqlalchemy import create_engine; "
        "from sqlalchemy.orm import sessionmaker; "
        "from app.execution.runner import recover_stale_runs; "
        "eng = create_engine(sys.argv[1]); "
        "S = sessionmaker(bind=eng); "
        "db = S(); "
        "ids = [str(x) for x in recover_stale_runs(db)]; "
        "print(json.dumps(ids))"
    )
    p1 = subprocess.Popen(
        [sys.executable, "-c", script, db_url],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    p2 = subprocess.Popen(
        [sys.executable, "-c", script, db_url],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    out1, err1 = p1.communicate(timeout=15)
    out2, err2 = p2.communicate(timeout=15)
    assert p1.returncode == 0, err1
    assert p2.returncode == 0, err2

    import json

    claimed1 = json.loads(out1.strip())
    claimed2 = json.loads(out2.strip())
    total_claims = claimed1.count(run_id) + claimed2.count(run_id)
    assert total_claims == 1
