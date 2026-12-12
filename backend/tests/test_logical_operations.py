import uuid

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import IntegrityError

from app.core.config import settings
from app.database.models import Effect, EffectStatus, Experiment, Run, RunStatus
from app.execution.operations import LogicalOperationTracker
from app.journals.service import EffectJournal


def _setup_run(db) -> Run:
    exp = Experiment(name="Logical Op Exp", workload_type="scripted_create_resource")
    db.add(exp)
    db.flush()
    run = Run(experiment_id=exp.id, status=RunStatus.RUNNING.value)
    db.add(run)
    db.commit()
    db.refresh(run)
    return run


def test_new_operation_creates_attempt_1(db_session_factory) -> None:
    """First create_resource call gets a new logical_operation_id and attempt 1."""
    with db_session_factory() as db:
        run = _setup_run(db)
        tracker = LogicalOperationTracker(db, run.id, use_idempotency_key=True)
        decision = tracker.resolve_create_resource(
            resource_type="refund", data={"amount": 50}
        )
        assert decision.attempt == 1
        assert decision.is_retry is False
        assert decision.idempotency_key == f"forge-op-{decision.logical_operation_id}"


def test_unknown_followed_by_identical_args_reuses_op_and_increments_attempt(
    db_session_factory,
) -> None:
    """UNKNOWN + identical args reuses logical_operation_id, increments attempt, and keeps historical UNKNOWN."""
    with db_session_factory() as db:
        run = _setup_run(db)
        eff_journal = EffectJournal(db, run.id)
        tracker = LogicalOperationTracker(db, run.id, use_idempotency_key=True)

        d1 = tracker.resolve_create_resource(resource_type="refund", data={"amount": 50})
        eff1 = eff_journal.create_proposed(
            tool_call_id="call-1",
            operation="create_resource",
            logical_operation_id=d1.logical_operation_id,
            attempt=d1.attempt,
            idempotency_key=d1.idempotency_key,
            evidence={"canonical_args": d1.canonical_args},
        )
        eff_journal.transition(eff1, EffectStatus.SUBMITTED)
        eff_journal.transition(eff1, EffectStatus.UNKNOWN)

        d2 = tracker.resolve_create_resource(resource_type="refund", data={"amount": 50})
        assert d2.is_retry is True
        assert d2.logical_operation_id == d1.logical_operation_id
        assert d2.attempt == 2
        assert d2.idempotency_key == d1.idempotency_key

        eff2 = eff_journal.create_proposed(
            tool_call_id="call-2",
            operation="create_resource",
            logical_operation_id=d2.logical_operation_id,
            attempt=d2.attempt,
            idempotency_key=d2.idempotency_key,
        )
        eff_journal.transition(eff2, EffectStatus.SUBMITTED)
        eff_journal.transition(eff2, EffectStatus.CONFIRMED, external_resource_id="res-1")

        db.refresh(eff1)
        assert eff1.status == EffectStatus.UNKNOWN.value
        assert eff2.status == EffectStatus.CONFIRMED.value


def test_unknown_followed_by_different_args_creates_new_operation(
    db_session_factory,
) -> None:
    """UNKNOWN + different args creates a new logical_operation_id and new idempotency key."""
    with db_session_factory() as db:
        run = _setup_run(db)
        eff_journal = EffectJournal(db, run.id)
        tracker = LogicalOperationTracker(db, run.id, use_idempotency_key=True)

        d1 = tracker.resolve_create_resource(resource_type="refund", data={"amount": 50})
        eff1 = eff_journal.create_proposed(
            tool_call_id="call-1",
            operation="create_resource",
            logical_operation_id=d1.logical_operation_id,
            attempt=d1.attempt,
            idempotency_key=d1.idempotency_key,
            evidence={"canonical_args": d1.canonical_args},
        )
        eff_journal.transition(eff1, EffectStatus.SUBMITTED)
        eff_journal.transition(eff1, EffectStatus.UNKNOWN)

        d2 = tracker.resolve_create_resource(resource_type="refund", data={"amount": 75})
        assert d2.is_retry is False
        assert d2.logical_operation_id != d1.logical_operation_id
        assert d2.attempt == 1
        assert d2.idempotency_key != d1.idempotency_key


@pytest.mark.parametrize("terminal_status", [EffectStatus.CONFIRMED, EffectStatus.FAILED])
def test_resolved_operation_followed_by_identical_args_creates_new_op(
    db_session_factory, terminal_status: EffectStatus
) -> None:
    """CONFIRMED or FAILED followed by identical args starts a new logical operation."""
    with db_session_factory() as db:
        run = _setup_run(db)
        eff_journal = EffectJournal(db, run.id)
        tracker = LogicalOperationTracker(db, run.id, use_idempotency_key=True)

        d1 = tracker.resolve_create_resource(resource_type="refund", data={"amount": 50})
        eff1 = eff_journal.create_proposed(
            tool_call_id="call-1",
            operation="create_resource",
            logical_operation_id=d1.logical_operation_id,
            attempt=d1.attempt,
            idempotency_key=d1.idempotency_key,
            evidence={"canonical_args": d1.canonical_args},
        )
        eff_journal.transition(eff1, EffectStatus.SUBMITTED)
        eff_journal.transition(eff1, terminal_status)

        d2 = tracker.resolve_create_resource(resource_type="refund", data={"amount": 50})
        assert d2.is_retry is False
        assert d2.logical_operation_id != d1.logical_operation_id
        assert d2.attempt == 1
        assert d2.idempotency_key != d1.idempotency_key


def test_idempotency_disabled_sends_no_key(db_session_factory) -> None:
    """When use_idempotency_key=False, idempotency_key is always None."""
    with db_session_factory() as db:
        run = _setup_run(db)
        eff_journal = EffectJournal(db, run.id)
        tracker = LogicalOperationTracker(db, run.id, use_idempotency_key=False)

        d1 = tracker.resolve_create_resource(resource_type="refund", data={"amount": 50})
        assert d1.idempotency_key is None
        eff1 = eff_journal.create_proposed(
            tool_call_id="call-1",
            operation="create_resource",
            logical_operation_id=d1.logical_operation_id,
            attempt=d1.attempt,
            idempotency_key=d1.idempotency_key,
            evidence={"canonical_args": d1.canonical_args},
        )
        eff_journal.transition(eff1, EffectStatus.SUBMITTED)
        eff_journal.transition(eff1, EffectStatus.UNKNOWN)

        d2 = tracker.resolve_create_resource(resource_type="refund", data={"amount": 50})
        assert d2.is_retry is True
        assert d2.logical_operation_id == d1.logical_operation_id
        assert d2.attempt == 2
        assert d2.idempotency_key is None


def test_effect_run_op_attempt_uniqueness_constraint(db_session_factory) -> None:
    """PostgreSQL rejects duplicate (run_id, logical_operation_id, attempt)."""
    with db_session_factory() as db:
        run = _setup_run(db)
        op_id = uuid.uuid4()
        db.add(
            Effect(
                run_id=run.id,
                logical_operation_id=op_id,
                attempt=1,
                tool_call_id="call-1",
                operation="create_resource",
            )
        )
        db.commit()

        db.add(
            Effect(
                run_id=run.id,
                logical_operation_id=op_id,
                attempt=1,
                tool_call_id="call-dup",
                operation="create_resource",
            )
        )
        with pytest.raises(IntegrityError):
            db.commit()
        db.rollback()


def test_migration_backfills_populated_effects_safely(test_engine) -> None:
    """Downgrade to beec531dbee6, insert legacy Effect row, upgrade, verify backfill."""
    test_db_url = (
        make_url(settings.database_url)
        .set(database=test_engine.url.database)
        .render_as_string(hide_password=False)
    )
    alembic_cfg = Config("alembic.ini")
    original_url = settings.database_url
    settings.database_url = test_db_url
    try:
        command.downgrade(alembic_cfg, "beec531dbee6")

        exp_id = uuid.uuid4()
        run_id = uuid.uuid4()
        eff_id = uuid.uuid4()
        with test_engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO experiments (id, name, workload_type) "
                    "VALUES (:id, 'Legacy Exp', 'scripted_create_resource')"
                ),
                {"id": exp_id},
            )
            conn.execute(
                text(
                    "INSERT INTO runs (id, experiment_id, status) "
                    "VALUES (:id, :eid, 'COMPLETED')"
                ),
                {"id": run_id, "eid": exp_id},
            )
            conn.execute(
                text(
                    "INSERT INTO effects (id, run_id, tool_call_id, operation, status) "
                    "VALUES (:id, :rid, 'legacy-call', 'create_resource', 'CONFIRMED')"
                ),
                {"id": eff_id, "rid": run_id},
            )

        command.upgrade(alembic_cfg, "head")

        with test_engine.begin() as conn:
            row = conn.execute(
                text(
                    "SELECT logical_operation_id, attempt FROM effects WHERE id = :id"
                ),
                {"id": eff_id},
            ).one()
            assert row.logical_operation_id is not None
            assert row.attempt == 1
            conn.execute(
                text(
                    "TRUNCATE TABLE approval_revocations, approval_supersessions, operator_approvals, "
                    "effect_reconciliations, assertion_results, effects, events, runs, experiments RESTART IDENTITY"
                )
            )
    finally:
        settings.database_url = original_url


def test_recreated_tracker_recovers_unknown_operation(db_session_factory) -> None:
    """A new LogicalOperationTracker instance recovers an unresolved UNKNOWN op from DB."""
    with db_session_factory() as db:
        run = _setup_run(db)
        run_id = run.id
        eff_journal = EffectJournal(db, run_id)
        t1 = LogicalOperationTracker(db, run_id, use_idempotency_key=True)
        d1 = t1.resolve_create_resource(resource_type="refund", data={"b": 2, "a": 1})
        eff1 = eff_journal.create_proposed(
            tool_call_id="call-1",
            operation="create_resource",
            logical_operation_id=d1.logical_operation_id,
            attempt=d1.attempt,
            idempotency_key=d1.idempotency_key,
            evidence={"canonical_args": d1.canonical_args},
        )
        eff_journal.transition(eff1, EffectStatus.SUBMITTED)
        eff_journal.transition(eff1, EffectStatus.UNKNOWN)

    # Fresh session and fresh tracker instance
    with db_session_factory() as db2:
        t2 = LogicalOperationTracker(db2, run_id, use_idempotency_key=True)
        d2 = t2.resolve_create_resource(resource_type="refund", data={"a": 1, "b": 2})
        assert d2.is_retry is True
        assert d2.logical_operation_id == d1.logical_operation_id
        assert d2.attempt == 2
        assert d2.idempotency_key == d1.idempotency_key


def test_multiple_unresolved_operations_deterministic_and_ambiguous(
    db_session_factory,
) -> None:
    """Distinct UNKNOWN ops match deterministically; duplicate UNKNOWN ops raise AmbiguousLogicalOperationError."""
    from app.execution.operations import AmbiguousLogicalOperationError

    with db_session_factory() as db:
        run = _setup_run(db)
        eff_journal = EffectJournal(db, run.id)
        tracker = LogicalOperationTracker(db, run.id, use_idempotency_key=True)

        d_a = tracker.resolve_create_resource(resource_type="refund", data={"amount": 10})
        eff_a = eff_journal.create_proposed(
            tool_call_id="c-a",
            operation="create_resource",
            logical_operation_id=d_a.logical_operation_id,
            attempt=1,
            evidence={"canonical_args": d_a.canonical_args},
        )
        eff_journal.transition(eff_a, EffectStatus.SUBMITTED)
        eff_journal.transition(eff_a, EffectStatus.UNKNOWN)

        d_b = tracker.resolve_create_resource(resource_type="refund", data={"amount": 20})
        eff_b = eff_journal.create_proposed(
            tool_call_id="c-b",
            operation="create_resource",
            logical_operation_id=d_b.logical_operation_id,
            attempt=1,
            evidence={"canonical_args": d_b.canonical_args},
        )
        eff_journal.transition(eff_b, EffectStatus.SUBMITTED)
        eff_journal.transition(eff_b, EffectStatus.UNKNOWN)

        # Deterministic match for amount=10
        retry_a = tracker.resolve_create_resource(resource_type="refund", data={"amount": 10})
        assert retry_a.logical_operation_id == d_a.logical_operation_id
        assert retry_a.attempt == 2

        # Create a second UNKNOWN op with amount=20 -> now ambiguous
        eff_b_dup = eff_journal.create_proposed(
            tool_call_id="c-b-dup",
            operation="create_resource",
            logical_operation_id=uuid.uuid4(),
            attempt=1,
            evidence={"canonical_args": d_b.canonical_args},
        )
        eff_journal.transition(eff_b_dup, EffectStatus.SUBMITTED)
        eff_journal.transition(eff_b_dup, EffectStatus.UNKNOWN)

        with pytest.raises(AmbiguousLogicalOperationError):
            tracker.resolve_create_resource(resource_type="refund", data={"amount": 20})


def test_canonical_args_contract_and_invalid_values() -> None:
    """Canonicalization sorts keys, preserves int vs float, and rejects NaN/Infinity."""
    from app.execution.operations import canonicalize_create_resource_args

    assert canonicalize_create_resource_args("refund", {"b": 2, "a": 1}) == (
        canonicalize_create_resource_args("refund", {"a": 1, "b": 2})
    )
    assert canonicalize_create_resource_args("refund", {"amount": 1}) != (
        canonicalize_create_resource_args("refund", {"amount": 1.0})
    )

    for bad_val in (float("nan"), float("inf"), float("-inf")):
        with pytest.raises(ValueError):
            canonicalize_create_resource_args("refund", {"amount": bad_val})

    with pytest.raises(TypeError):
        canonicalize_create_resource_args("refund", {"bad": {1, 2, 3}})


def test_attempt_check_constraint_and_immutable_effect_identity(
    db_session_factory,
) -> None:
    """attempt < 1 is rejected and persisted logical_operation_id/attempt are immutable."""
    from app.database.models import ImmutableEffectIdentityError

    with pytest.raises(ValueError, match="attempt must be >= 1"):
        Effect(
            run_id=uuid.uuid4(),
            logical_operation_id=uuid.uuid4(),
            attempt=0,
            tool_call_id="c0",
            operation="create_resource",
        )

    with db_session_factory() as db:
        run = _setup_run(db)
        eff = Effect(
            run_id=run.id,
            logical_operation_id=uuid.uuid4(),
            attempt=1,
            tool_call_id="c1",
            operation="create_resource",
        )
        db.add(eff)
        db.commit()
        eff_id = eff.id

    with db_session_factory() as db:
        loaded = db.get(Effect, eff_id)
        assert loaded is not None
        with pytest.raises(ImmutableEffectIdentityError):
            loaded.logical_operation_id = uuid.uuid4()
        with pytest.raises(ImmutableEffectIdentityError):
            loaded.attempt = 2


def test_interrupted_run_with_submitted_effect_rejected(db_session_factory) -> None:
    """Resuming a run with an in-flight SUBMITTED effect raises InterruptedRunError."""
    from app.execution.operations import InterruptedRunError

    with db_session_factory() as db:
        run = _setup_run(db)
        eff_journal = EffectJournal(db, run.id)
        tracker = LogicalOperationTracker(db, run.id, use_idempotency_key=True)

        d1 = tracker.resolve_create_resource(resource_type="refund", data={"amount": 50})
        eff1 = eff_journal.create_proposed(
            tool_call_id="call-1",
            operation="create_resource",
            logical_operation_id=d1.logical_operation_id,
            attempt=d1.attempt,
            idempotency_key=d1.idempotency_key,
            canonical_args=d1.canonical_args,
        )
        eff_journal.transition(eff1, EffectStatus.SUBMITTED)

        with pytest.raises(InterruptedRunError, match="SUBMITTED"):
            tracker.resolve_create_resource(resource_type="refund", data={"amount": 50})

        db.refresh(eff1)
        assert eff1.status == EffectStatus.SUBMITTED.value


def test_direct_sql_attempt_zero_rejected_by_postgres_check_constraint(
    db_session_factory,
) -> None:
    """PostgreSQL ck_effects_attempt_positive rejects attempt=0 via direct SQL."""
    with db_session_factory() as db:
        run = _setup_run(db)
        with pytest.raises(IntegrityError, match="ck_effects_attempt_positive"):
            db.execute(
                text(
                    "INSERT INTO effects "
                    "(id, run_id, logical_operation_id, attempt, tool_call_id, operation, status) "
                    "VALUES (:id, :rid, :opid, 0, 'sql-c0', 'create_resource', 'PROPOSED')"
                ),
                {"id": uuid.uuid4(), "rid": run.id, "opid": uuid.uuid4()},
            )
            db.commit()
        db.rollback()
