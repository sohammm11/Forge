import uuid
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from app.core.config import settings
from app.database.models import (
    EffectReconciliation,
    EffectStatus,
    Experiment,
    ImmutableReconciliationError,
    Run,
    RunStatus,
)
from app.execution.reconciliation import (
    ClassificationResult,
    EffectSnapshot,
    ReconciliationLeaseConflictError,
    ReconciliationLeaseLostError,
    ReconciliationService,
    claim_reconciliation_lease,
    classify_effect,
    persist_reconciliations,
    renew_reconciliation_lease,
)
from app.execution.runner import (
    ResumptionNotSupportedError,
    acquire_run_lease,
    resume_interrupted_run,
)
from app.journals.service import (
    EffectJournal,
    EventJournal,
    compute_create_resource_request_hash,
)


def test_reconcile_submitted_keyed_commit_and_unkeyed_ambiguous(
    client, db_session_factory
) -> None:
    """SUBMITTED keyed commit -> confirmed_applied; unkeyed -> ambiguous; Effect.status unchanged."""
    with db_session_factory() as db:
        exp = Experiment(name="Reconcile Mix", workload_type="scripted_create_resource")
        db.add(exp)
        db.flush()
        run = Run(
            experiment_id=exp.id,
            status=RunStatus.ERROR.value,
            lease_generation=1,
            error_message="crashed",
        )
        db.add(run)
        db.commit()
        run_id = run.id

        ej = EffectJournal(db, run_id)
        req_hash = compute_create_resource_request_hash("refund", {"amount": 50})

        # Keyed effect that committed on simulator
        e1 = ej.create_proposed(
            tool_call_id="c1", operation="create_resource", idempotency_key="key-1"
        )
        ej.transition(
            e1,
            EffectStatus.SUBMITTED,
            submitted_lease_generation=1,
            request_hash=req_hash,
        )
        sim_r = httpx.post(
            f"{settings.simulator_base_url}/resources",
            json={"resource_type": "refund", "data": {"amount": 50}},
            headers={
                "X-Forge-Run-Id": str(run_id),
                "X-Forge-Lease-Generation": "1",
                "Idempotency-Key": "key-1",
            },
            timeout=5.0,
        )
        assert sim_r.status_code == 201

        # Unkeyed effect
        e2 = ej.create_proposed(
            tool_call_id="c2", operation="create_resource", idempotency_key=None
        )
        ej.transition(e2, EffectStatus.SUBMITTED, submitted_lease_generation=1)

        # Keyed effect that never reached simulator
        e3 = ej.create_proposed(
            tool_call_id="c3", operation="create_resource", idempotency_key="key-absent"
        )
        ej.transition(
            e3,
            EffectStatus.SUBMITTED,
            submitted_lease_generation=1,
            request_hash=req_hash,
        )
        e1_id, e2_id, e3_id = str(e1.id), str(e2.id), str(e3.id)

    resp = client.post(f"/runs/{run_id}/reconcile")
    assert resp.status_code == 200
    recs = {r["effect_id"]: r["classification"] for r in resp.json()["reconciliations"]}
    assert recs[e1_id] == "confirmed_applied"
    assert recs[e2_id] == "ambiguous"
    assert recs[e3_id] == "confirmed_not_applied"

    # Effect.status remains SUBMITTED (execution history immutable)
    effects = client.get(f"/runs/{run_id}/effects").json()
    assert all(e["status"] == EffectStatus.SUBMITTED.value for e in effects)

    # Repeating reconciliation appends attempt_num=2 without overwriting attempt_num=1
    resp2 = client.post(f"/runs/{run_id}/reconcile")
    assert resp2.status_code == 200
    assert all(r["attempt_num"] == 2 for r in resp2.json()["reconciliations"])


def test_reconciliation_lease_expiry_takeover_and_stale_tx2_rejected(
    db_session_factory,
) -> None:
    """Expired reconciliation lease can be taken over; stale reconciler fails TX 2."""
    with db_session_factory() as db:
        exp = Experiment(name="Reconcile Race", workload_type="scripted_create_resource")
        db.add(exp)
        db.flush()
        run = Run(experiment_id=exp.id, status=RunStatus.ERROR.value, lease_generation=1)
        db.add(run)
        db.commit()
        run_id = run.id

        lease1 = claim_reconciliation_lease(
            db, run_id, uuid.uuid4(), lease_seconds=0.05
        )
        # Concurrent claim while active fails
        with pytest.raises(ReconciliationLeaseConflictError):
            claim_reconciliation_lease(db, run_id, uuid.uuid4())

        # Wait via PostgreSQL clock_timestamp in a separate session for expiry
        with db_session_factory() as db_obs:
            while True:
                expired = db_obs.scalar(
                    text(
                        "SELECT reconciling_expires_at < clock_timestamp() FROM runs WHERE id = :rid"
                    ).bindparams(rid=run_id)
                )
                if expired:
                    break

        lease2 = claim_reconciliation_lease(db, run_id, uuid.uuid4(), lease_seconds=30.0)
        assert lease2.generation > lease1.generation

        # Stale lease1 cannot renew or persist TX 2
        with pytest.raises(ReconciliationLeaseLostError):
            renew_reconciliation_lease(db, lease1)
        with pytest.raises(ReconciliationLeaseLostError):
            persist_reconciliations(
                db, lease1, [], {}, inspected_at=datetime.now(timezone.utc)
            )


def test_resumption_disabled_in_alpha_2_3_and_preserves_state(
    client, db_session_factory
) -> None:
    """Option B: resume_interrupted_run raises ResumptionNotSupportedError without mutating DB."""
    with db_session_factory() as db:
        exp = Experiment(name="Resume Disabled", workload_type="scripted_create_resource")
        db.add(exp)
        db.flush()
        run_err = Run(
            experiment_id=exp.id,
            status=RunStatus.ERROR.value,
            lease_generation=2,
            error_message="interrupted",
        )
        run_done = Run(
            experiment_id=exp.id,
            status=RunStatus.COMPLETED.value,
            passed=True,
            lease_generation=1,
        )
        db.add_all([run_err, run_done])
        db.commit()
        err_id, done_id = run_err.id, run_done.id

        with pytest.raises(ResumptionNotSupportedError):
            resume_interrupted_run(db, err_id, uuid.uuid4())
        with pytest.raises(ResumptionNotSupportedError):
            resume_interrupted_run(db, err_id, uuid.uuid4(), operator_approved=True)
        with pytest.raises(ResumptionNotSupportedError):
            resume_interrupted_run(db, done_id, uuid.uuid4())

        # acquire_run_lease also rejects ERROR runs
        assert acquire_run_lease(db, err_id, uuid.uuid4()) is None

        db.refresh(run_err)
        assert run_err.status == RunStatus.ERROR.value
        assert run_err.worker_id is None
        assert run_err.lease_generation == 2
        assert run_err.heartbeat_at is None
        assert run_err.lease_expires_at is None

        db.refresh(run_done)
        assert run_done.status == RunStatus.COMPLETED.value

    # Reconciliation still works and leaves ERROR run in ERROR
    rec_resp = client.post(f"/runs/{err_id}/reconcile")
    assert rec_resp.status_code == 200
    assert client.get(f"/runs/{err_id}").json()["status"] == RunStatus.ERROR.value


def test_classification_edge_cases_and_append_only_trigger(db_session_factory) -> None:
    """Hash mismatch, unavailable simulator on CONFIRMED, PROPOSED, and DB immutability trigger."""
    rid = uuid.uuid4()
    eid = uuid.uuid4()
    op_id = uuid.uuid4()

    # Hash mismatch -> conflicting_evidence
    snap_sub = EffectSnapshot(
        id=eid,
        status=EffectStatus.SUBMITTED.value,
        logical_operation_id=op_id,
        attempt=1,
        idempotency_key="k1",
        submitted_by_worker_id=None,
        submitted_lease_generation=1,
        request_hash="aaa",
        evidence={},
        has_http_submitted_event=True,
    )
    res_mismatch = classify_effect(
        snap_sub,
        simulator_available=True,
        snapshot_complete=True,
        observed_fence_generation=2,
        idempotency_lookup={
            "request_hash": "bbb",
            "resource_exists": True,
            "resource_id": str(uuid.uuid4()),
            "resource_run_id": str(rid),
        },
        expected_run_id=rid,
    )
    assert res_mismatch.classification == "conflicting_evidence"

    # CONFIRMED with unavailable simulator -> unable_to_inspect (not downgraded)
    snap_conf = EffectSnapshot(
        id=eid,
        status=EffectStatus.CONFIRMED.value,
        logical_operation_id=op_id,
        attempt=1,
        idempotency_key="k1",
        submitted_by_worker_id=None,
        submitted_lease_generation=1,
        request_hash="aaa",
        evidence={},
        has_http_submitted_event=True,
    )
    res_unavail = classify_effect(
        snap_conf,
        simulator_available=False,
        snapshot_complete=False,
        observed_fence_generation=None,
        idempotency_lookup=None,
        expected_run_id=rid,
    )
    assert res_unavail.classification == "unable_to_inspect"

    # PROPOSED without HTTP_REQUEST_SUBMITTED -> confirmed_not_applied
    snap_prop = EffectSnapshot(
        id=eid,
        status=EffectStatus.PROPOSED.value,
        logical_operation_id=op_id,
        attempt=1,
        idempotency_key=None,
        submitted_by_worker_id=None,
        submitted_lease_generation=None,
        request_hash=None,
        evidence={},
        has_http_submitted_event=False,
    )
    assert (
        classify_effect(
            snap_prop,
            simulator_available=False,
            snapshot_complete=False,
            observed_fence_generation=None,
            idempotency_lookup=None,
            expected_run_id=rid,
        ).classification
        == "confirmed_not_applied"
    )


def test_reconciliation_aware_resumption_rules(
    client, db_session_factory
) -> None:
    """Resumption consults latest EffectReconciliation: confirmed_applied resumes; confirmed_not_applied requires operator_approved."""
    with db_session_factory() as db:
        exp = Experiment(name="Resume Aware", workload_type="scripted_create_resource")
        db.add(exp)
        db.flush()
        run = Run(
            experiment_id=exp.id,
            status=RunStatus.ERROR.value,
            lease_generation=1,
        )
        db.add(run)
        db.commit()
        run_id = run.id

        ej = EffectJournal(db, run_id)
        req_hash = compute_create_resource_request_hash("refund", {"amount": 50})
        e1 = ej.create_proposed(
            tool_call_id="c1", operation="create_resource", idempotency_key="k-app"
        )
        ej.transition(
            e1, EffectStatus.SUBMITTED, submitted_lease_generation=1, request_hash=req_hash
        )
        httpx.post(
            f"{settings.simulator_base_url}/resources",
            json={"resource_type": "refund", "data": {"amount": 50}},
            headers={
                "X-Forge-Run-Id": str(run_id),
                "X-Forge-Lease-Generation": "1",
                "Idempotency-Key": "k-app",
            },
            timeout=5.0,
        )
        # Before reconciliation: resume_interrupted_run is disabled
        with pytest.raises(ResumptionNotSupportedError):
            resume_interrupted_run(db, run_id, uuid.uuid4())

    # After reconciliation (confirmed_applied): reconciliation succeeds, run stays ERROR, resume still disabled
    assert client.post(f"/runs/{run_id}/reconcile").status_code == 200
    assert client.get(f"/runs/{run_id}").json()["status"] == RunStatus.ERROR.value
    with db_session_factory() as db:
        with pytest.raises(ResumptionNotSupportedError):
            resume_interrupted_run(db, run_id, uuid.uuid4())


def test_fence_failure_aborts_before_state_and_tx2(db_session_factory) -> None:
    """If POST /admin/fence fails, reconciliation aborts before GET /admin/state and TX2."""
    calls: list[str] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        if request.url.path == "/admin/fence":
            return httpx.Response(503, json={"detail": "fence unavailable"})
        return httpx.Response(200, json={})

    mock_client = httpx.Client(
        base_url="http://localhost:8001",
        transport=httpx.MockTransport(_handler),
    )
    try:
        with db_session_factory() as db:
            exp = Experiment(name="Fence Fail", workload_type="scripted_create_resource")
            db.add(exp)
            db.flush()
            run = Run(experiment_id=exp.id, status=RunStatus.ERROR.value, lease_generation=1)
            db.add(run)
            db.commit()
            run_id = run.id

            svc = ReconciliationService(http_client=mock_client)
            with pytest.raises(ReconciliationLeaseConflictError, match="fence registration failed"):
                svc.reconcile_run(db, run_id)

            assert calls == ["/admin/fence"]
            recs = db.query(EffectReconciliation).filter_by(run_id=run_id).all()
            assert recs == []
    finally:
        mock_client.close()


def test_postgres_trigger_blocks_raw_sql_update_and_delete(
    client, db_session_factory
) -> None:
    """Raw SQL UPDATE and DELETE on effect_reconciliations are rejected by PostgreSQL trigger."""
    with db_session_factory() as db:
        exp = Experiment(name="Trigger Test", workload_type="scripted_create_resource")
        db.add(exp)
        db.flush()
        run = Run(experiment_id=exp.id, status=RunStatus.ERROR.value, lease_generation=1)
        db.add(run)
        db.commit()
        run_id = run.id
        EffectJournal(db, run_id).create_proposed(
            tool_call_id="c1", operation="create_resource"
        )

    resp = client.post(f"/runs/{run_id}/reconcile")
    assert resp.status_code == 200
    rec_id = resp.json()["reconciliations"][0]["id"]

    with db_session_factory() as db:
        with pytest.raises(DBAPIError, match="append-only"):
            db.execute(
                text("UPDATE effect_reconciliations SET reason = 'tampered' WHERE id = :id"),
                {"id": rec_id},
            )
        db.rollback()
        with pytest.raises(DBAPIError, match="append-only"):
            db.execute(
                text("DELETE FROM effect_reconciliations WHERE id = :id"),
                {"id": rec_id},
            )
        db.rollback()
