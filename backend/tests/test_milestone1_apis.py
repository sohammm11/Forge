from datetime import datetime, timedelta, timezone
import uuid

import pytest

from app.adapters.simulator_adapter import SimulatorAdapter, SimulatorUnavailableError
from app.database.models import (
    Effect,
    EffectReconciliation,
    EffectStatus,
    Experiment,
    Run,
    RunStatus,
)


@pytest.fixture()
def db_session(db_session_factory):
    session = db_session_factory()
    try:
        yield session
    finally:
        session.close()


def _create_run_with_effect(db_session, *, status: str = RunStatus.ERROR.value) -> tuple[Run, Effect]:
    exp = Experiment(
        id=uuid.uuid4(),
        name="Milestone 1 API Test",
        workload_type="scripted",
        workload_config={},
        fault_config={},
    )
    db_session.add(exp)
    db_session.flush()
    run = Run(id=uuid.uuid4(), experiment_id=exp.id, status=status)
    db_session.add(run)
    db_session.flush()
    effect = Effect(
        id=uuid.uuid4(),
        run_id=run.id,
        logical_operation_id=uuid.uuid4(),
        attempt=1,
        tool_call_id="call-1",
        operation="create_resource",
        request_hash="a" * 64,
        status=EffectStatus.PROPOSED.value,
    )
    effect.status = EffectStatus.SUBMITTED.value
    effect.status = EffectStatus.UNKNOWN.value
    db_session.add(effect)
    db_session.commit()
    return run, effect


def test_reconciliations_404_for_unknown_run(client):
    resp = client.get(f"/runs/{uuid.uuid4()}/reconciliations")
    assert resp.status_code == 404


def test_reconciliations_empty_history(client, db_session):
    run, _ = _create_run_with_effect(db_session)
    resp = client.get(f"/runs/{run.id}/reconciliations")
    assert resp.status_code == 200
    body = resp.json()
    assert body["items"] == []
    assert body["total"] == 0
    assert body["limit"] == 50
    assert body["offset"] == 0


def test_reconciliations_history_isolation_pagination_and_ordering(client, db_session):
    run1, effect1 = _create_run_with_effect(db_session)
    run2, effect2 = _create_run_with_effect(db_session)
    base_time = datetime(2026, 12, 12, 12, 0, 0, tzinfo=timezone.utc)

    rec_ids = []
    for idx in range(3):
        rec = EffectReconciliation(
            id=uuid.uuid4(),
            effect_id=effect1.id,
            run_id=run1.id,
            attempt_num=idx + 1,
            reconciling_token=uuid.uuid4(),
            reconciliation_generation=1,
            original_effect_status=EffectStatus.UNKNOWN.value,
            logical_operation_id=effect1.logical_operation_id,
            inspector_used="simulator_admin_state",
            inspector_version="1.0",
            decision_rule_version="1.0",
            classification="unable_to_inspect",
            reason=f"Attempt {idx + 1}",
            evidence_observed={"attempt": idx + 1},
            inspected_at=base_time + timedelta(seconds=idx),
            created_at=base_time + timedelta(seconds=idx),
        )
        db_session.add(rec)
        rec_ids.append(str(rec.id))

    other_rec = EffectReconciliation(
        id=uuid.uuid4(),
        effect_id=effect2.id,
        run_id=run2.id,
        attempt_num=1,
        reconciling_token=uuid.uuid4(),
        reconciliation_generation=1,
        original_effect_status=EffectStatus.UNKNOWN.value,
        logical_operation_id=effect2.logical_operation_id,
        inspector_used="simulator_admin_state",
        inspector_version="1.0",
        decision_rule_version="1.0",
        classification="confirmed_applied",
        reason="Other run",
        evidence_observed={},
        inspected_at=base_time,
        created_at=base_time,
    )
    db_session.add(other_rec)
    db_session.commit()

    page1 = client.get(f"/runs/{run1.id}/reconciliations?limit=2&offset=0")
    assert page1.status_code == 200
    b1 = page1.json()
    assert b1["total"] == 3
    assert [item["id"] for item in b1["items"]] == rec_ids[:2]
    assert all(item["run_id"] == str(run1.id) for item in b1["items"])

    page2 = client.get(f"/runs/{run1.id}/reconciliations?limit=2&offset=2")
    assert page2.status_code == 200
    b2 = page2.json()
    assert b2["total"] == 3
    assert [item["id"] for item in b2["items"]] == rec_ids[2:]


def test_simulator_state_404_for_unknown_run(client):
    resp = client.get(f"/runs/{uuid.uuid4()}/simulator-state")
    assert resp.status_code == 404


def test_simulator_state_scoped_and_read_only(client, db_session, monkeypatch):
    run1, effect1 = _create_run_with_effect(db_session)
    captured_run_ids = []

    def fake_inspect(self):
        captured_run_ids.append(self._run_id)
        return {
            "resources": [{"id": "res-1", "run_id": str(self._run_id)}],
            "idempotency_records": [{"key": "k1", "run_id": str(self._run_id)}],
            "max_fence_generation": 2,
            "snapshot_id": str(uuid.uuid4()),
            "snapshot_complete": True,
        }

    monkeypatch.setattr(SimulatorAdapter, "inspect_external_state", fake_inspect)

    resp = client.get(f"/runs/{run1.id}/simulator-state")
    assert resp.status_code == 200
    body = resp.json()
    assert body["run_id"] == str(run1.id)
    assert len(body["resources"]) == 1
    assert body["max_fence_generation"] == 2
    assert captured_run_ids == [run1.id]

    db_session.refresh(run1)
    db_session.refresh(effect1)
    assert run1.status == RunStatus.ERROR.value
    assert effect1.status == EffectStatus.UNKNOWN.value


def test_simulator_state_unavailable_returns_503(client, db_session, monkeypatch):
    run, _ = _create_run_with_effect(db_session)

    def fake_unavailable(self):
        raise SimulatorUnavailableError("Simulator unreachable")

    monkeypatch.setattr(SimulatorAdapter, "inspect_external_state", fake_unavailable)

    resp = client.get(f"/runs/{run.id}/simulator-state")
    assert resp.status_code == 503


def test_run_and_effect_responses_include_lease_and_request_hash(client, db_session):
    run, effect = _create_run_with_effect(db_session)
    worker_id = uuid.uuid4()
    now = datetime(2026, 12, 12, 12, 0, 0, tzinfo=timezone.utc)
    run.worker_id = worker_id
    run.lease_generation = 4
    run.heartbeat_at = now
    run.lease_expires_at = now + timedelta(seconds=30)
    db_session.commit()

    run_resp = client.get(f"/runs/{run.id}")
    assert run_resp.status_code == 200
    r_body = run_resp.json()
    assert r_body["worker_id"] == str(worker_id)
    assert r_body["lease_generation"] == 4
    assert r_body["heartbeat_at"] is not None
    assert r_body["lease_expires_at"] is not None

    eff_resp = client.get(f"/runs/{run.id}/effects")
    assert eff_resp.status_code == 200
    e_body = eff_resp.json()
    assert len(e_body) == 1
    assert e_body[0]["request_hash"] == effect.request_hash


def test_run_and_effect_responses_serialize_null_lease_and_hash(client, db_session):
    run, effect = _create_run_with_effect(db_session)
    effect.request_hash = None
    db_session.commit()

    run_resp = client.get(f"/runs/{run.id}")
    assert run_resp.status_code == 200
    r_body = run_resp.json()
    assert r_body["worker_id"] is None
    assert r_body["lease_generation"] == 0
    assert r_body["heartbeat_at"] is None
    assert r_body["lease_expires_at"] is None

    eff_resp = client.get(f"/runs/{run.id}/effects")
    assert eff_resp.status_code == 200
    assert eff_resp.json()[0]["request_hash"] is None


def test_global_reconciliations_filter_and_pagination(client, db_session):
    run1, effect1 = _create_run_with_effect(db_session)
    base_time = datetime(2026, 12, 12, 12, 0, 0, tzinfo=timezone.utc)
    for idx, cls in enumerate(("ambiguous", "confirmed_applied")):
        db_session.add(
            EffectReconciliation(
                id=uuid.uuid4(),
                effect_id=effect1.id,
                run_id=run1.id,
                attempt_num=idx + 1,
                reconciling_token=uuid.uuid4(),
                reconciliation_generation=1,
                original_effect_status=EffectStatus.UNKNOWN.value,
                logical_operation_id=effect1.logical_operation_id,
                inspector_used="simulator_admin_state",
                inspector_version="1.0",
                decision_rule_version="1.0",
                classification=cls,
                reason=f"Global {cls}",
                evidence_observed={},
                inspected_at=base_time + timedelta(seconds=idx),
                created_at=base_time + timedelta(seconds=idx),
            )
        )
    db_session.commit()

    resp = client.get("/reconciliations?classification=ambiguous")
    assert resp.status_code == 200
    body = resp.json()
    assert body["total"] == 1
    assert body["items"][0]["classification"] == "ambiguous"


def test_global_reconciliations_invalid_classification_returns_422(client):
    resp = client.get("/reconciliations?classification=invalid_value")
    assert resp.status_code == 422
