import uuid

import pytest
from sqlalchemy.exc import IntegrityError

from app.database.models import (
    AssertionResult,
    Effect,
    EffectStatus,
    Event,
    Experiment,
    InvalidEffectTransitionError,
    Run,
    RunStatus,
)


def test_create_and_retrieve_experiment(db_session_factory) -> None:
    """Create an Experiment in PostgreSQL and retrieve it."""
    with db_session_factory() as db:
        exp = Experiment(
            name="Lost response create resource",
            workload_type="scripted_create_resource",
            workload_config={"retry_limit": 1, "use_idempotency_key": False},
            fault_config={"type": "drop_response_after_success", "on_attempt": 1},
            assertions_config={"expected_resource_count": 1},
        )
        db.add(exp)
        db.commit()
        exp_id = exp.id

    with db_session_factory() as db:
        fetched = db.get(Experiment, exp_id)
        assert fetched is not None
        assert fetched.name == "Lost response create resource"
        assert fetched.workload_type == "scripted_create_resource"
        assert fetched.fault_config["type"] == "drop_response_after_success"
        assert fetched.created_at is not None


def test_create_run_for_experiment(db_session_factory) -> None:
    """Create a Run linked to an Experiment and verify relationship."""
    with db_session_factory() as db:
        exp = Experiment(name="Exp 1", workload_type="scripted_create_resource")
        db.add(exp)
        db.flush()

        run = Run(experiment_id=exp.id, status=RunStatus.RUNNING.value)
        db.add(run)
        db.commit()
        run_id = run.id
        exp_id = exp.id

    with db_session_factory() as db:
        fetched_run = db.get(Run, run_id)
        assert fetched_run is not None
        assert fetched_run.experiment_id == exp_id
        assert fetched_run.status == RunStatus.RUNNING.value
        assert fetched_run.passed is None
        assert fetched_run.experiment.name == "Exp 1"


def test_record_events_for_run(db_session_factory) -> None:
    """Record ordered Events in the Event Journal for a Run."""
    with db_session_factory() as db:
        exp = Experiment(name="Exp Events", workload_type="scripted_create_resource")
        db.add(exp)
        db.flush()
        run = Run(experiment_id=exp.id, status=RunStatus.RUNNING.value)
        db.add(run)
        db.flush()

        db.add_all(
            [
                Event(run_id=run.id, sequence_num=1, event_type="RUN_STARTED", payload={}),
                Event(
                    run_id=run.id,
                    sequence_num=2,
                    event_type="RESPONSE_DROPPED",
                    payload={"attempt": 1},
                ),
            ]
        )
        db.commit()
        run_id = run.id

    with db_session_factory() as db:
        fetched_run = db.get(Run, run_id)
        assert fetched_run is not None
        assert [e.sequence_num for e in fetched_run.events] == [1, 2]
        assert fetched_run.events[1].event_type == "RESPONSE_DROPPED"
        assert fetched_run.events[1].payload == {"attempt": 1}


def test_record_effects_separately_from_events(db_session_factory) -> None:
    """Record Effects in the Effect Journal separately from Events."""
    with db_session_factory() as db:
        exp = Experiment(name="Exp Effects", workload_type="scripted_create_resource")
        db.add(exp)
        db.flush()
        run = Run(experiment_id=exp.id, status=RunStatus.RUNNING.value)
        db.add(run)
        db.flush()

        event = Event(
            run_id=run.id, sequence_num=1, event_type="REQUEST_SENT", payload={"attempt": 1}
        )
        effect = Effect(
            run_id=run.id,
            tool_call_id="call_1",
            operation="create_resource",
            idempotency_key="idem-123",
        )
        effect.transition_to(EffectStatus.SUBMITTED)
        effect.transition_to(EffectStatus.UNKNOWN, evidence={"reason": "timeout"})

        db.add_all([event, effect])
        db.commit()
        run_id = run.id

    with db_session_factory() as db:
        fetched_run = db.get(Run, run_id)
        assert fetched_run is not None
        assert len(fetched_run.events) == 1
        assert len(fetched_run.effects) == 1
        assert fetched_run.effects[0].status == EffectStatus.UNKNOWN.value
        assert fetched_run.effects[0].idempotency_key == "idem-123"
        assert fetched_run.effects[0].evidence == {"reason": "timeout"}


def test_persist_assertion_results(db_session_factory) -> None:
    """Persist AssertionResult records with expected/actual/evidence JSONB."""
    with db_session_factory() as db:
        exp = Experiment(name="Exp Assertions", workload_type="scripted_create_resource")
        db.add(exp)
        db.flush()
        run = Run(experiment_id=exp.id, status=RunStatus.COMPLETED.value, passed=False)
        db.add(run)
        db.flush()

        assertion = AssertionResult(
            run_id=run.id,
            assertion_name="exact_resource_count",
            passed=False,
            expected={"count": 1},
            actual={"count": 2, "resource_ids": ["101", "102"]},
            evidence={"violation": "duplicate_external_side_effect"},
        )
        db.add(assertion)
        db.commit()
        run_id = run.id

    with db_session_factory() as db:
        fetched_run = db.get(Run, run_id)
        assert fetched_run is not None
        assert len(fetched_run.assertion_results) == 1
        res = fetched_run.assertion_results[0]
        assert res.passed is False
        assert res.expected == {"count": 1}
        assert res.actual["count"] == 2


def test_foreign_key_constraints(db_session_factory) -> None:
    """PostgreSQL rejects child rows referencing non-existent parent IDs."""
    fake_id = uuid.uuid4()

    with db_session_factory() as db:
        db.add(Run(experiment_id=fake_id, status=RunStatus.PENDING.value))
        with pytest.raises(IntegrityError):
            db.commit()
        db.rollback()

    with db_session_factory() as db:
        db.add(Event(run_id=fake_id, sequence_num=1, event_type="RUN_STARTED"))
        with pytest.raises(IntegrityError):
            db.commit()
        db.rollback()

    with db_session_factory() as db:
        db.add(Effect(run_id=fake_id, tool_call_id="c1", operation="create_resource"))
        with pytest.raises(IntegrityError):
            db.commit()
        db.rollback()

    with db_session_factory() as db:
        db.add(
            AssertionResult(
                run_id=fake_id,
                assertion_name="exact_resource_count",
                passed=True,
                expected={"count": 1},
                actual={"count": 1},
            )
        )
        with pytest.raises(IntegrityError):
            db.commit()
        db.rollback()


def test_event_sequence_uniqueness_constraint(db_session_factory) -> None:
    """Duplicate (run_id, sequence_num) is rejected by PostgreSQL."""
    with db_session_factory() as db:
        exp = Experiment(name="Exp Unique", workload_type="scripted_create_resource")
        db.add(exp)
        db.flush()
        run1 = Run(experiment_id=exp.id)
        run2 = Run(experiment_id=exp.id)
        db.add_all([run1, run2])
        db.flush()

        db.add(Event(run_id=run1.id, sequence_num=1, event_type="RUN_STARTED"))
        db.add(Event(run_id=run2.id, sequence_num=1, event_type="RUN_STARTED"))
        db.commit()

        db.add(Event(run_id=run1.id, sequence_num=1, event_type="DUPLICATE"))
        with pytest.raises(IntegrityError):
            db.commit()
        db.rollback()


def test_effect_state_transitions() -> None:
    """Valid transitions succeed; invalid transitions raise InvalidEffectTransitionError."""
    # Valid: PROPOSED -> SUBMITTED -> CONFIRMED
    eff_ok = Effect(run_id=uuid.uuid4(), tool_call_id="c1", operation="create_resource")
    assert eff_ok.status == EffectStatus.PROPOSED.value
    eff_ok.transition_to(EffectStatus.SUBMITTED)
    eff_ok.transition_to(EffectStatus.CONFIRMED, external_resource_id="101")
    assert eff_ok.status == EffectStatus.CONFIRMED.value
    assert eff_ok.external_resource_id == "101"

    # Invalid: PROPOSED -> CONFIRMED (skipped SUBMITTED)
    eff_skip = Effect(run_id=uuid.uuid4(), tool_call_id="c2", operation="create_resource")
    with pytest.raises(InvalidEffectTransitionError):
        eff_skip.transition_to(EffectStatus.CONFIRMED)

    # Invalid: UNKNOWN -> CONFIRMED (terminal in Alpha)
    eff_unknown = Effect(run_id=uuid.uuid4(), tool_call_id="c3", operation="create_resource")
    eff_unknown.transition_to(EffectStatus.SUBMITTED)
    eff_unknown.transition_to(EffectStatus.UNKNOWN)
    with pytest.raises(InvalidEffectTransitionError):
        eff_unknown.transition_to(EffectStatus.CONFIRMED)

    # Invalid: direct assignment of invalid status string
    with pytest.raises(InvalidEffectTransitionError):
        eff_unknown.status = "BOGUS_STATUS"


def test_persistence_across_separate_sessions(db_session_factory) -> None:
    """Verify all five models persist across independent PostgreSQL sessions."""
    with db_session_factory() as session_one:
        exp = Experiment(name="Cross-session test", workload_type="scripted_create_resource")
        session_one.add(exp)
        session_one.flush()

        run = Run(experiment_id=exp.id, status=RunStatus.COMPLETED.value, passed=True)
        session_one.add(run)
        session_one.flush()

        session_one.add(Event(run_id=run.id, sequence_num=1, event_type="RUN_STARTED"))
        eff = Effect(run_id=run.id, tool_call_id="c1", operation="create_resource")
        eff.transition_to(EffectStatus.SUBMITTED)
        eff.transition_to(EffectStatus.CONFIRMED, external_resource_id="101")
        session_one.add(eff)

        session_one.add(
            AssertionResult(
                run_id=run.id,
                assertion_name="exact_resource_count",
                passed=True,
                expected={"count": 1},
                actual={"count": 1},
            )
        )
        session_one.commit()
        exp_id = exp.id

    with db_session_factory() as session_two:
        persisted_exp = session_two.get(Experiment, exp_id)
        assert persisted_exp is not None
        assert len(persisted_exp.runs) == 1
        persisted_run = persisted_exp.runs[0]
        assert persisted_run.passed is True
        assert len(persisted_run.events) == 1
        assert len(persisted_run.effects) == 1
        assert persisted_run.effects[0].external_resource_id == "101"
        assert len(persisted_run.assertion_results) == 1
        assert persisted_run.assertion_results[0].passed is True


def test_delete_experiment_with_runs_restricted(db_session_factory) -> None:
    """Deleting an Experiment with existing Runs fails safely (RESTRICT)."""
    from sqlalchemy import text

    with db_session_factory() as db:
        exp = Experiment(name="Protected Exp", workload_type="scripted_create_resource")
        db.add(exp)
        db.flush()
        run = Run(experiment_id=exp.id, status=RunStatus.COMPLETED.value, passed=True)
        db.add(run)
        db.commit()
        exp_id = exp.id

    with db_session_factory() as db:
        fetched = db.get(Experiment, exp_id)
        assert fetched is not None
        db.delete(fetched)
        with pytest.raises(IntegrityError):
            db.commit()
        db.rollback()

    # Verify the experiment and run are still intact in PostgreSQL
    with db_session_factory() as db:
        count = db.execute(
            text("SELECT count(*) FROM runs WHERE experiment_id = :eid"),
            {"eid": exp_id},
        ).scalar()
        assert count == 1


def test_event_immutability_orm(db_session_factory) -> None:
    """ORM updates and deletes on Event raise ImmutableEventError."""
    from app.database.models import ImmutableEventError

    with db_session_factory() as db:
        exp = Experiment(name="Immutable Events", workload_type="scripted_create_resource")
        db.add(exp)
        db.flush()
        run = Run(experiment_id=exp.id, status=RunStatus.RUNNING.value)
        db.add(run)
        db.flush()
        ev = Event(run_id=run.id, sequence_num=1, event_type="RUN_STARTED", payload={})
        db.add(ev)
        db.commit()
        ev_id = ev.id

    with db_session_factory() as db:
        loaded = db.get(Event, ev_id)
        assert loaded is not None
        loaded.event_type = "TAMPERED"
        with pytest.raises(ImmutableEventError):
            db.flush()
        db.rollback()

    with db_session_factory() as db:
        loaded = db.get(Event, ev_id)
        assert loaded is not None
        db.delete(loaded)
        with pytest.raises(ImmutableEventError):
            db.flush()
        db.rollback()


@pytest.mark.parametrize(
    "bad_status",
    [
        EffectStatus.SUBMITTED.value,
        EffectStatus.CONFIRMED.value,
        EffectStatus.FAILED.value,
        EffectStatus.UNKNOWN.value,
        "BOGUS",
    ],
)
def test_effect_constructor_rejects_non_proposed_status(bad_status: str) -> None:
    """Newly constructed Effects must begin in PROPOSED."""
    with pytest.raises(InvalidEffectTransitionError):
        Effect(
            run_id=uuid.uuid4(),
            tool_call_id="c1",
            operation="create_resource",
            status=bad_status,
        )


def test_effect_idempotency_key_non_unique_and_indexed(db_session_factory) -> None:
    """Two Effects in the same Run can share an idempotency_key, and index exists."""
    from sqlalchemy import inspect

    with db_session_factory() as db:
        exp = Experiment(name="Idemp Index", workload_type="scripted_create_resource")
        db.add(exp)
        db.flush()
        run = Run(experiment_id=exp.id, status=RunStatus.RUNNING.value)
        db.add(run)
        db.flush()

        eff1 = Effect(
            run_id=run.id,
            tool_call_id="call_1",
            operation="create_resource",
            idempotency_key="shared-retry-key",
        )
        eff2 = Effect(
            run_id=run.id,
            tool_call_id="call_2",
            operation="create_resource",
            idempotency_key="shared-retry-key",
        )
        db.add_all([eff1, eff2])
        db.commit()

        indexes = inspect(db.bind).get_indexes("effects")
        index_names = {idx["name"] for idx in indexes}
        assert "ix_effects_run_id_idempotency_key" in index_names


def test_test_client_uses_forge_test_not_dev_db(client) -> None:
    """Verify TestClient get_db override writes to forge_test and not forge."""
    from sqlalchemy import text

    from app.database.session import engine as dev_engine, get_db
    from app.main import app

    assert get_db in app.dependency_overrides
    override_gen = app.dependency_overrides[get_db]()
    test_db = next(override_gen)
    try:
        current_db = test_db.execute(text("SELECT current_database()")).scalar()
        assert current_db == "forge_test"

        exp = Experiment(name="TestClient Isolation Check", workload_type="scripted")
        test_db.add(exp)
        test_db.commit()
        exp_id = exp.id
    finally:
        override_gen.close()

    # Confirm the record is NOT in the development database
    with dev_engine.connect() as dev_conn:
        dev_db_name = dev_conn.execute(text("SELECT current_database()")).scalar()
        assert dev_db_name == "forge"
        found_in_dev = dev_conn.execute(
            text("SELECT 1 FROM experiments WHERE id = :id"),
            {"id": exp_id},
        ).scalar()
        assert found_in_dev is None

    response = client.get("/health")
    assert response.status_code == 200


def test_destructive_setup_refuses_non_test_database() -> None:
    """Safety check: refuse destructive test setup on DBs not ending with '_test'."""
    from tests.conftest import _ensure_test_database_exists, validate_test_database_name

    for invalid_name in ("forge", "production", "postgres", "", None):
        with pytest.raises(RuntimeError, match="_test"):
            validate_test_database_name(invalid_name)

    with pytest.raises(RuntimeError, match="_test"):
        _ensure_test_database_exists("postgresql+psycopg://forge:pass@localhost:5432/forge")
