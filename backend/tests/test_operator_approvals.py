from datetime import timedelta
import threading
import uuid

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.orm import sessionmaker

from app.core.auth import Principal
from app.core.config import settings
from app.database.models import (
    ApprovalRevocation,
    ApprovalSupersession,
    Effect,
    EffectStatus,
    Experiment,
    OperatorApproval,
    Run,
    RunStatus,
)
from app.execution.approvals import OperatorApprovalService


@pytest.fixture()
def db_session(db_session_factory):
    session = db_session_factory()
    try:
        yield session
    finally:
        session.close()


def _make_run_and_effect(db_session, *, status: str = RunStatus.ERROR.value) -> tuple[Run, Effect]:
    exp = Experiment(
        id=uuid.uuid4(),
        name="Alpha 2.4 Approval Test",
        workload_type="scripted",
        workload_config={},
        fault_config={},
    )
    db_session.add(exp)
    db_session.flush()

    run = Run(
        id=uuid.uuid4(),
        experiment_id=exp.id,
        status=status,
    )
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


def test_auth_and_role_enforcement(client, db_session, monkeypatch):
    monkeypatch.setattr(settings, "forge_operator_token", "secret-test-token")
    run, effect = _make_run_and_effect(db_session)

    # Missing header -> 401
    resp = client.post(
        f"/runs/{run.id}/effects/{effect.id}/approvals",
        json={
            "logical_operation_id": str(effect.logical_operation_id),
            "action": "approve_retry",
            "expected_request_hash": effect.request_hash,
            "reason": "Retry after inspection",
        },
    )
    assert resp.status_code == 401

    # Wrong token -> 403
    resp = client.post(
        f"/runs/{run.id}/effects/{effect.id}/approvals",
        headers={"Authorization": "Bearer wrong-token"},
        json={
            "logical_operation_id": str(effect.logical_operation_id),
            "action": "approve_retry",
            "expected_request_hash": effect.request_hash,
            "reason": "Retry after inspection",
        },
    )
    assert resp.status_code == 403

    # Valid token -> 201
    resp = client.post(
        f"/runs/{run.id}/effects/{effect.id}/approvals",
        headers={"Authorization": "Bearer secret-test-token"},
        json={
            "logical_operation_id": str(effect.logical_operation_id),
            "action": "approve_retry",
            "expected_request_hash": effect.request_hash,
            "reason": "Retry after inspection",
        },
    )
    assert resp.status_code == 201
    assert resp.json()["actor_id"] == "local-operator"
    assert resp.json()["actor_type"] == "human_operator"


def test_caller_supplied_actor_id_rejected(client, db_session, monkeypatch):
    monkeypatch.setattr(settings, "forge_operator_token", "secret-test-token")
    run, effect = _make_run_and_effect(db_session)

    resp = client.post(
        f"/runs/{run.id}/effects/{effect.id}/approvals",
        headers={"Authorization": "Bearer secret-test-token"},
        json={
            "logical_operation_id": str(effect.logical_operation_id),
            "action": "approve_skip",
            "reason": "Skip",
            "actor_id": "spoofed-admin",
        },
    )
    assert resp.status_code == 422


def test_approval_on_error_run_without_execution_lease(client, db_session, monkeypatch):
    monkeypatch.setattr(settings, "forge_operator_token", "secret-test-token")
    run, effect = _make_run_and_effect(db_session, status=RunStatus.ERROR.value)
    assert run.worker_id is None
    assert run.lease_expires_at is None

    resp = client.post(
        f"/runs/{run.id}/effects/{effect.id}/approvals",
        headers={"Authorization": "Bearer secret-test-token"},
        json={
            "logical_operation_id": str(effect.logical_operation_id),
            "action": "approve_skip",
            "reason": "Operator skip on ERROR run",
        },
    )
    assert resp.status_code == 201
    db_session.refresh(run)
    assert run.status == RunStatus.ERROR.value
    assert run.worker_id is None


def test_cross_run_and_cross_effect_reference_rejected(db_session):
    run1, effect1 = _make_run_and_effect(db_session)
    run2, _effect2 = _make_run_and_effect(db_session)

    bad_approval = OperatorApproval(
        id=uuid.uuid4(),
        run_id=run2.id,
        effect_id=effect1.id,
        logical_operation_id=effect1.logical_operation_id,
        action="approve_skip",
        actor_id="local-operator",
        actor_type="human_operator",
        reason="Cross-run attempt",
        expires_at=db_session.execute(text("SELECT now() + interval '1 hour'")).scalar_one(),
    )
    db_session.add(bad_approval)
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()


def test_logical_operation_and_request_hash_matching(client, db_session, monkeypatch):
    monkeypatch.setattr(settings, "forge_operator_token", "secret-test-token")
    run, effect = _make_run_and_effect(db_session)

    # Same-op retry with mismatched hash -> 422
    resp = client.post(
        f"/runs/{run.id}/effects/{effect.id}/approvals",
        headers={"Authorization": "Bearer secret-test-token"},
        json={
            "logical_operation_id": str(effect.logical_operation_id),
            "action": "approve_retry",
            "expected_request_hash": "b" * 64,
            "reason": "Mismatched hash",
        },
    )
    assert resp.status_code == 422

    # Corrected payload with new target_logical_operation_id -> 201
    new_op_id = uuid.uuid4()
    resp = client.post(
        f"/runs/{run.id}/effects/{effect.id}/approvals",
        headers={"Authorization": "Bearer secret-test-token"},
        json={
            "logical_operation_id": str(effect.logical_operation_id),
            "action": "approve_retry",
            "expected_request_hash": "b" * 64,
            "target_logical_operation_id": str(new_op_id),
            "reason": "Corrected payload",
        },
    )
    assert resp.status_code == 201
    assert resp.json()["target_logical_operation_id"] == str(new_op_id)


def test_concurrent_supersession(db_session):
    run, effect = _make_run_and_effect(db_session)
    service = OperatorApprovalService()
    principal = Principal(actor_id="local-operator", role="operator")
    first = service.create_approval(
        db_session,
        run_id=run.id,
        effect_id=effect.id,
        logical_operation_id=effect.logical_operation_id,
        action="approve_retry",
        expected_request_hash=effect.request_hash,
        target_logical_operation_id=None,
        reason="Initial",
        expires_in_seconds=3600,
        principal=principal,
    )

    engine = create_engine(db_session.bind.url)
    SessionLocal = sessionmaker(bind=engine)
    barrier = threading.Barrier(2)
    results = []

    def worker(reason: str):
        s = SessionLocal()
        try:
            barrier.wait(timeout=5)
            app = service.create_approval(
                s,
                run_id=run.id,
                effect_id=effect.id,
                logical_operation_id=effect.logical_operation_id,
                action="approve_skip",
                expected_request_hash=None,
                target_logical_operation_id=None,
                reason=reason,
                expires_in_seconds=3600,
                principal=principal,
            )
            results.append(("ok", app.id))
        except Exception as exc:
            results.append(("err", str(exc)))
        finally:
            s.close()

    t1 = threading.Thread(target=worker, args=("Worker 1",))
    t2 = threading.Thread(target=worker, args=("Worker 2",))
    t1.start()
    t2.start()
    t1.join(timeout=10)
    t2.join(timeout=10)

    assert len(results) == 2
    assert all(r[0] == "ok" for r in results)
    # Exactly one authoritative approval remains; first is superseded
    auth = service.get_authoritative_approval(db_session, effect_id=effect.id)
    assert auth is not None
    assert auth.id != first.id
    sup_count = db_session.query(ApprovalSupersession).filter_by(approval_id=first.id).count()
    assert sup_count == 1
    engine.dispose()


def test_concurrent_revocation_and_supersession(db_session):
    run, effect = _make_run_and_effect(db_session)
    service = OperatorApprovalService()
    principal = Principal(actor_id="local-operator", role="operator")
    first = service.create_approval(
        db_session,
        run_id=run.id,
        effect_id=effect.id,
        logical_operation_id=effect.logical_operation_id,
        action="approve_retry",
        expected_request_hash=effect.request_hash,
        target_logical_operation_id=None,
        reason="Initial",
        expires_in_seconds=3600,
        principal=principal,
    )

    engine = create_engine(db_session.bind.url)
    SessionLocal = sessionmaker(bind=engine)
    barrier = threading.Barrier(2)
    outcomes = []

    def do_revoke():
        s = SessionLocal()
        try:
            barrier.wait(timeout=5)
            service.revoke_approval(
                s,
                run_id=run.id,
                effect_id=effect.id,
                approval_id=first.id,
                reason="Revoke",
                principal=principal,
            )
            outcomes.append("revoked")
        except Exception:
            outcomes.append("revoke_conflict")
        finally:
            s.close()

    def do_supersede():
        s = SessionLocal()
        try:
            barrier.wait(timeout=5)
            service.create_approval(
                s,
                run_id=run.id,
                effect_id=effect.id,
                logical_operation_id=effect.logical_operation_id,
                action="approve_skip",
                expected_request_hash=None,
                target_logical_operation_id=None,
                reason="Supersede",
                expires_in_seconds=3600,
                principal=principal,
            )
            outcomes.append("superseded")
        except Exception:
            outcomes.append("supersede_conflict")
        finally:
            s.close()

    t1 = threading.Thread(target=do_revoke)
    t2 = threading.Thread(target=do_supersede)
    t1.start()
    t2.start()
    t1.join(timeout=10)
    t2.join(timeout=10)

    assert len(outcomes) == 2
    assert "superseded" in outcomes
    engine.dispose()


def test_expiration_using_database_time(db_session):
    run, effect = _make_run_and_effect(db_session)
    service = OperatorApprovalService()
    now_db = db_session.execute(text("SELECT now()")).scalar_one()
    expired = OperatorApproval(
        id=uuid.uuid4(),
        run_id=run.id,
        effect_id=effect.id,
        logical_operation_id=effect.logical_operation_id,
        action="approve_skip",
        actor_id="local-operator",
        actor_type="human_operator",
        reason="Expired",
        created_at=now_db - timedelta(hours=2),
        expires_at=now_db - timedelta(hours=1),
    )
    db_session.add(expired)
    db_session.commit()

    assert service.get_authoritative_approval(db_session, effect_id=effect.id) is None


def test_rejection_and_subsequent_supersession(db_session):
    run, effect = _make_run_and_effect(db_session)
    service = OperatorApprovalService()
    principal = Principal(actor_id="local-operator", role="operator")

    rej = service.create_approval(
        db_session,
        run_id=run.id,
        effect_id=effect.id,
        logical_operation_id=effect.logical_operation_id,
        action="reject",
        expected_request_hash=None,
        target_logical_operation_id=None,
        reason="Reject first",
        expires_in_seconds=3600,
        principal=principal,
    )
    auth1 = service.get_authoritative_approval(db_session, effect_id=effect.id)
    assert auth1 is not None and auth1.id == rej.id and auth1.action == "reject"

    retry = service.create_approval(
        db_session,
        run_id=run.id,
        effect_id=effect.id,
        logical_operation_id=effect.logical_operation_id,
        action="approve_retry",
        expected_request_hash=effect.request_hash,
        target_logical_operation_id=None,
        reason="Now approve retry",
        expires_in_seconds=3600,
        principal=principal,
    )
    auth2 = service.get_authoritative_approval(db_session, effect_id=effect.id)
    assert auth2 is not None and auth2.id == retry.id and auth2.action == "approve_retry"


def test_append_only_database_enforcement(db_session):
    run, effect = _make_run_and_effect(db_session)
    service = OperatorApprovalService()
    principal = Principal(actor_id="local-operator", role="operator")
    approval = service.create_approval(
        db_session,
        run_id=run.id,
        effect_id=effect.id,
        logical_operation_id=effect.logical_operation_id,
        action="approve_skip",
        expected_request_hash=None,
        target_logical_operation_id=None,
        reason="Immutable",
        expires_in_seconds=3600,
        principal=principal,
    )

    with pytest.raises(DBAPIError):
        db_session.execute(
            text("UPDATE operator_approvals SET reason = 'tampered' WHERE id = :id"),
            {"id": approval.id},
        )
    db_session.rollback()

    with pytest.raises(DBAPIError):
        db_session.execute(
            text("DELETE FROM operator_approvals WHERE id = :id"),
            {"id": approval.id},
        )
    db_session.rollback()


def test_non_interference_runs_and_effects_unchanged(client, db_session, monkeypatch):
    monkeypatch.setattr(settings, "forge_operator_token", "secret-test-token")
    run, effect = _make_run_and_effect(db_session, status=RunStatus.ERROR.value)
    orig_run_status = run.status
    orig_effect_status = effect.status
    orig_attempt = effect.attempt
    orig_hash = effect.request_hash

    resp = client.post(
        f"/runs/{run.id}/effects/{effect.id}/approvals",
        headers={"Authorization": "Bearer secret-test-token"},
        json={
            "logical_operation_id": str(effect.logical_operation_id),
            "action": "approve_retry",
            "expected_request_hash": effect.request_hash,
            "reason": "Non-interference check",
        },
    )
    assert resp.status_code == 201

    db_session.refresh(run)
    db_session.refresh(effect)
    assert run.status == orig_run_status
    assert effect.status == orig_effect_status
    assert effect.attempt == orig_attempt
    assert effect.request_hash == orig_hash


def test_null_same_operation_request_hash_rejected(client, db_session, monkeypatch):
    monkeypatch.setattr(settings, "forge_operator_token", "secret-test-token")
    run, effect = _make_run_and_effect(db_session)
    effect.request_hash = None
    db_session.commit()

    resp = client.post(
        f"/runs/{run.id}/effects/{effect.id}/approvals",
        headers={"Authorization": "Bearer secret-test-token"},
        json={
            "logical_operation_id": str(effect.logical_operation_id),
            "action": "approve_retry",
            "expected_request_hash": "a" * 64,
            "reason": "Retry with null effect hash",
        },
    )
    assert resp.status_code == 422


def test_confirmed_effect_retry_and_invalid_state_rejected(client, db_session, monkeypatch):
    monkeypatch.setattr(settings, "forge_operator_token", "secret-test-token")
    exp = Experiment(
        id=uuid.uuid4(),
        name="Alpha 2.4 Confirmed Test",
        workload_type="scripted",
        workload_config={},
        fault_config={},
    )
    db_session.add(exp)
    db_session.flush()
    run = Run(id=uuid.uuid4(), experiment_id=exp.id, status=RunStatus.ERROR.value)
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
    effect.status = EffectStatus.CONFIRMED.value
    db_session.add(effect)
    db_session.commit()

    for action in ("approve_retry", "approve_skip", "reject"):
        payload = {
            "logical_operation_id": str(effect.logical_operation_id),
            "action": action,
            "reason": f"Invalid {action} on CONFIRMED",
        }
        if action == "approve_retry":
            payload["expected_request_hash"] = effect.request_hash
        resp = client.post(
            f"/runs/{run.id}/effects/{effect.id}/approvals",
            headers={"Authorization": "Bearer secret-test-token"},
            json=payload,
        )
        assert resp.status_code == 422


def test_proposed_effect_retry_rejected(client, db_session, monkeypatch):
    monkeypatch.setattr(settings, "forge_operator_token", "secret-test-token")
    exp = Experiment(
        id=uuid.uuid4(),
        name="Alpha 2.4 Proposed Test",
        workload_type="scripted",
        workload_config={},
        fault_config={},
    )
    db_session.add(exp)
    db_session.flush()
    run = Run(id=uuid.uuid4(), experiment_id=exp.id, status=RunStatus.ERROR.value)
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
    db_session.add(effect)
    db_session.commit()

    resp = client.post(
        f"/runs/{run.id}/effects/{effect.id}/approvals",
        headers={"Authorization": "Bearer secret-test-token"},
        json={
            "logical_operation_id": str(effect.logical_operation_id),
            "action": "approve_retry",
            "expected_request_hash": effect.request_hash,
            "reason": "Retry on PROPOSED",
        },
    )
    assert resp.status_code == 422


def test_corrected_operation_id_collision_rejected(client, db_session, monkeypatch):
    monkeypatch.setattr(settings, "forge_operator_token", "secret-test-token")
    run, effect1 = _make_run_and_effect(db_session)
    effect2 = Effect(
        id=uuid.uuid4(),
        run_id=run.id,
        logical_operation_id=uuid.uuid4(),
        attempt=1,
        tool_call_id="call-2",
        operation="create_resource",
        request_hash="c" * 64,
        status=EffectStatus.PROPOSED.value,
    )
    db_session.add(effect2)
    db_session.commit()

    resp = client.post(
        f"/runs/{run.id}/effects/{effect1.id}/approvals",
        headers={"Authorization": "Bearer secret-test-token"},
        json={
            "logical_operation_id": str(effect1.logical_operation_id),
            "action": "approve_retry",
            "expected_request_hash": "b" * 64,
            "target_logical_operation_id": str(effect2.logical_operation_id),
            "reason": "Colliding target_logical_operation_id",
        },
    )
    assert resp.status_code == 422


def test_cross_effect_and_cross_run_supersession_rejected_by_postgres(db_session):
    run1, effect1 = _make_run_and_effect(db_session)
    run2, effect2 = _make_run_and_effect(db_session)
    service = OperatorApprovalService()
    principal = Principal(actor_id="local-operator", role="operator")

    app1 = service.create_approval(
        db_session,
        run_id=run1.id,
        effect_id=effect1.id,
        logical_operation_id=effect1.logical_operation_id,
        action="approve_skip",
        expected_request_hash=None,
        target_logical_operation_id=None,
        reason="App 1",
        expires_in_seconds=3600,
        principal=principal,
    )
    app2 = service.create_approval(
        db_session,
        run_id=run2.id,
        effect_id=effect2.id,
        logical_operation_id=effect2.logical_operation_id,
        action="approve_skip",
        expected_request_hash=None,
        target_logical_operation_id=None,
        reason="App 2",
        expires_in_seconds=3600,
        principal=principal,
    )

    bad_sup = ApprovalSupersession(
        id=uuid.uuid4(),
        run_id=run1.id,
        effect_id=effect1.id,
        approval_id=app1.id,
        superseded_by_approval_id=app2.id,
        actor_id="local-operator",
    )
    db_session.add(bad_sup)
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()


def test_append_only_supersession_and_revocation_triggers(db_session):
    run, effect = _make_run_and_effect(db_session)
    service = OperatorApprovalService()
    principal = Principal(actor_id="local-operator", role="operator")

    app1 = service.create_approval(
        db_session,
        run_id=run.id,
        effect_id=effect.id,
        logical_operation_id=effect.logical_operation_id,
        action="approve_skip",
        expected_request_hash=None,
        target_logical_operation_id=None,
        reason="First",
        expires_in_seconds=3600,
        principal=principal,
    )
    app2 = service.create_approval(
        db_session,
        run_id=run.id,
        effect_id=effect.id,
        logical_operation_id=effect.logical_operation_id,
        action="reject",
        expected_request_hash=None,
        target_logical_operation_id=None,
        reason="Second",
        expires_in_seconds=3600,
        principal=principal,
    )
    rev = service.revoke_approval(
        db_session,
        run_id=run.id,
        effect_id=effect.id,
        approval_id=app2.id,
        reason="Revoke second",
        principal=principal,
    )
    sup = db_session.query(ApprovalSupersession).filter_by(approval_id=app1.id).one()

    for table, row_id in (
        ("approval_supersessions", sup.id),
        ("approval_revocations", rev.id),
    ):
        with pytest.raises(DBAPIError):
            db_session.execute(
                text(f"UPDATE {table} SET actor_id = 'tampered' WHERE id = :id"),
                {"id": row_id},
            )
        db_session.rollback()

        with pytest.raises(DBAPIError):
            db_session.execute(
                text(f"DELETE FROM {table} WHERE id = :id"),
                {"id": row_id},
            )
        db_session.rollback()


def test_missing_operator_token_fails_closed(client, db_session, monkeypatch):
    monkeypatch.setattr(settings, "forge_operator_token", None)
    run, effect = _make_run_and_effect(db_session)

    resp = client.get(
        f"/runs/{run.id}/effects/{effect.id}/approvals/authoritative",
        headers={"Authorization": "Bearer any-token"},
    )
    assert resp.status_code == 503


def test_invalid_action_specific_payload_combinations(client, db_session, monkeypatch):
    monkeypatch.setattr(settings, "forge_operator_token", "secret-test-token")
    run, effect = _make_run_and_effect(db_session)

    # approve_skip with expected_request_hash -> 422
    resp = client.post(
        f"/runs/{run.id}/effects/{effect.id}/approvals",
        headers={"Authorization": "Bearer secret-test-token"},
        json={
            "logical_operation_id": str(effect.logical_operation_id),
            "action": "approve_skip",
            "expected_request_hash": "a" * 64,
            "reason": "Invalid skip with hash",
        },
    )
    assert resp.status_code == 422

    # approve_retry with non-hex hash -> 422
    resp = client.post(
        f"/runs/{run.id}/effects/{effect.id}/approvals",
        headers={"Authorization": "Bearer secret-test-token"},
        json={
            "logical_operation_id": str(effect.logical_operation_id),
            "action": "approve_retry",
            "expected_request_hash": "Z" * 64,
            "reason": "Invalid non-hex hash",
        },
    )
    assert resp.status_code == 422


def test_authoritative_resolution_after_revocation(client, db_session, monkeypatch):
    monkeypatch.setattr(settings, "forge_operator_token", "secret-test-token")
    run, effect = _make_run_and_effect(db_session)

    create_resp = client.post(
        f"/runs/{run.id}/effects/{effect.id}/approvals",
        headers={"Authorization": "Bearer secret-test-token"},
        json={
            "logical_operation_id": str(effect.logical_operation_id),
            "action": "approve_skip",
            "reason": "Skip",
        },
    )
    assert create_resp.status_code == 201
    approval_id = create_resp.json()["id"]

    revoke_resp = client.post(
        f"/runs/{run.id}/effects/{effect.id}/approvals/{approval_id}/revoke",
        headers={"Authorization": "Bearer secret-test-token"},
        json={"reason": "Revoke skip"},
    )
    assert revoke_resp.status_code == 200

    auth_resp = client.get(
        f"/runs/{run.id}/effects/{effect.id}/approvals/authoritative",
        headers={"Authorization": "Bearer secret-test-token"},
    )
    assert auth_resp.status_code == 200
    assert auth_resp.json() is None
