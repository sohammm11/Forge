import uuid

import httpx
import pytest
from sqlalchemy import text

from app.adapters.simulator_adapter import SimulatorAdapter
from app.core.config import settings
from app.database.models import EffectStatus, Experiment, RunStatus
from app.database.session import engine as dev_engine
from app.execution.runner import ExecutionRunner


def test_happy_path_no_fault_passes(client) -> None:
    """Creating a resource without faults completes and passes exact_resource_count."""
    exp_resp = client.post(
        "/experiments",
        json={
            "name": "Happy path create resource",
            "workload_type": "scripted_create_resource",
            "workload_config": {"retry_limit": 1, "use_idempotency_key": False},
            "fault_config": {"type": "none", "on_attempt": 1},
            "assertions_config": {"expected_resource_count": 1},
        },
    )
    assert exp_resp.status_code == 201
    exp_id = exp_resp.json()["id"]

    run_resp = client.post(f"/experiments/{exp_id}/runs")
    assert run_resp.status_code == 201
    run = run_resp.json()
    assert run["status"] == RunStatus.COMPLETED.value
    assert run["passed"] is True
    assert run["error_message"] is None

    effects = client.get(f"/runs/{run['id']}/effects").json()
    assert len(effects) == 1
    assert effects[0]["status"] == EffectStatus.CONFIRMED.value
    assert effects[0]["external_resource_id"] is not None

    assertions = client.get(f"/runs/{run['id']}/assertions").json()
    assert len(assertions) == 1
    assert assertions[0]["passed"] is True
    assert assertions[0]["actual"]["resource_count"] == 1


def test_target_scenario_post_commit_suppression_detects_duplicate(client) -> None:
    """Target scenario: drop_response_after_success + naive retry -> 2 resources, FAILED."""
    exp_resp = client.post(
        "/experiments",
        json={
            "name": "Lost response after commit without idempotency",
            "workload_type": "scripted_create_resource",
            "workload_config": {
                "retry_limit": 1,
                "use_idempotency_key": False,
                "resource_type": "refund",
                "resource_data": {"amount": 50},
            },
            "fault_config": {"type": "drop_response_after_success", "on_attempt": 1},
            "assertions_config": {"expected_resource_count": 1},
        },
    )
    assert exp_resp.status_code == 201
    exp_id = exp_resp.json()["id"]

    run_resp = client.post(f"/experiments/{exp_id}/runs")
    assert run_resp.status_code == 201
    run = run_resp.json()

    # Execution completed normally, but correctness assertion failed
    assert run["status"] == RunStatus.COMPLETED.value
    assert run["passed"] is False
    assert run["error_message"] is None
    run_id = run["id"]

    # Ordered Event Journal
    events = client.get(f"/runs/{run_id}/events").json()
    assert [e["sequence_num"] for e in events] == list(range(1, len(events) + 1))
    event_types = [e["event_type"] for e in events]
    assert event_types == [
        "RUN_STARTED",
        "TOOL_CALL_REQUESTED",
        "HTTP_REQUEST_SUBMITTED",
        "HTTP_RESPONSE_DROPPED_TIMEOUT",
        "TOOL_RETRY_SCHEDULED",
        "TOOL_CALL_REQUESTED",
        "HTTP_REQUEST_SUBMITTED",
        "HTTP_RESPONSE_RECEIVED",
        "ASSERTION_EVALUATED",
        "RUN_COMPLETED",
    ]

    # Separate Effect Journal: 2 distinct attempts, 2 distinct Effect rows
    effects = client.get(f"/runs/{run_id}/effects").json()
    assert len(effects) == 2
    assert effects[0]["tool_call_id"] == "call-1"
    assert effects[0]["status"] == EffectStatus.UNKNOWN.value
    assert effects[0]["external_resource_id"] is None
    assert effects[0]["idempotency_key"] is None
    assert effects[0]["evidence"]["post_commit_response_suppressed"] is True

    assert effects[1]["tool_call_id"] == "call-2"
    assert effects[1]["status"] == EffectStatus.CONFIRMED.value
    assert effects[1]["external_resource_id"] is not None
    assert effects[1]["idempotency_key"] is None

    # Correctness Engine assertion result
    assertions = client.get(f"/runs/{run_id}/assertions").json()
    assert len(assertions) == 1
    assertion = assertions[0]
    assert assertion["assertion_name"] == "exact_resource_count"
    assert assertion["passed"] is False
    assert assertion["expected"] == {"count": 1}
    assert assertion["actual"]["resource_count"] == 2
    assert len(assertion["evidence"]["unknown_effect_ids"]) == 1
    assert len(assertion["evidence"]["confirmed_effect_ids"]) == 1
    assert len(assertion["evidence"]["actual_resource_ids"]) == 2
    assert len(assertion["evidence"]["confirmed_resource_ids"]) == 1
    assert len(assertion["evidence"]["unclaimed_resource_ids"]) == 1
    assert (
        assertion["evidence"]["unclaimed_resource_ids"][0]
        not in assertion["evidence"]["confirmed_resource_ids"]
    )

    # Confirm actual simulator state via direct HTTP
    sim_state = httpx.get(
        f"{settings.simulator_base_url}/admin/state",
        headers={"X-Forge-Run-Id": run_id},
        timeout=2.0,
    ).json()
    assert sim_state["resource_count"] == 2


def test_idempotency_key_reused_across_retries_passes(client) -> None:
    """Enabling use_idempotency_key prevents duplicate external resources under the same fault."""
    exp_resp = client.post(
        "/experiments",
        json={
            "name": "Lost response with idempotency key",
            "workload_type": "scripted_create_resource",
            "workload_config": {"retry_limit": 1, "use_idempotency_key": True},
            "fault_config": {"type": "drop_response_after_success", "on_attempt": 1},
            "assertions_config": {"expected_resource_count": 1},
        },
    )
    assert exp_resp.status_code == 201
    exp_id = exp_resp.json()["id"]

    run = client.post(f"/experiments/{exp_id}/runs").json()
    assert run["status"] == RunStatus.COMPLETED.value
    assert run["passed"] is True

    effects = client.get(f"/runs/{run['id']}/effects").json()
    assert len(effects) == 2
    assert effects[0]["idempotency_key"] == effects[1]["idempotency_key"]
    assert effects[0]["idempotency_key"] is not None
    assert effects[0]["status"] == EffectStatus.UNKNOWN.value
    assert effects[1]["status"] == EffectStatus.CONFIRMED.value
    assert effects[1]["evidence"]["idempotent_replay"] is True

    assertions = client.get(f"/runs/{run['id']}/assertions").json()
    assert assertions[0]["passed"] is True
    assert assertions[0]["actual"]["resource_count"] == 1


def test_run_persists_in_forge_test_not_dev_db(client) -> None:
    """API runs persist in forge_test and never leak into the development forge DB."""
    exp_id = client.post(
        "/experiments",
        json={"name": "Isolation Check", "workload_type": "scripted_create_resource"},
    ).json()["id"]
    run_id = client.post(f"/experiments/{exp_id}/runs").json()["id"]

    fetched = client.get(f"/runs/{run_id}")
    assert fetched.status_code == 200
    assert fetched.json()["id"] == run_id

    with dev_engine.connect() as conn:
        found = conn.execute(
            text("SELECT 1 FROM runs WHERE id = :id"),
            {"id": uuid.UUID(run_id)},
        ).scalar()
        assert found is None


def test_simulator_unavailable_marks_error_and_preserves_history(db_session_factory) -> None:
    """When simulator is unreachable, Run is marked ERROR and RUN_STARTED/RUN_ERROR persist."""
    with db_session_factory() as db:
        exp = Experiment(
            name="Unreachable Simulator",
            workload_type="scripted_create_resource",
            workload_config={"retry_limit": 1, "use_idempotency_key": False},
            fault_config={"type": "none", "on_attempt": 1},
            assertions_config={"expected_resource_count": 1},
        )
        db.add(exp)
        db.commit()
        db.refresh(exp)

        bad_adapter = SimulatorAdapter("http://127.0.0.1:59999", timeout_seconds=0.5)
        runner = ExecutionRunner(adapter=bad_adapter)
        try:
            run = runner.run_experiment(db, exp)
        finally:
            bad_adapter.close()

        assert run.status == RunStatus.ERROR.value
        assert run.passed is None
        assert run.error_message is not None
        assert len(run.events) == 2
        assert [e.event_type for e in run.events] == ["RUN_STARTED", "RUN_ERROR"]


def test_api_validation_and_404_responses(client) -> None:
    """Invalid payloads return 422 and missing resources return 404."""
    bad = client.post(
        "/experiments",
        json={
            "name": "Bad Fault",
            "workload_type": "scripted_create_resource",
            "fault_config": {"type": "unsupported_fault"},
        },
    )
    assert bad.status_code == 422

    missing_id = uuid.uuid4()
    assert client.get(f"/experiments/{missing_id}").status_code == 404
    assert client.post(f"/experiments/{missing_id}/runs").status_code == 404
    assert client.get(f"/runs/{missing_id}").status_code == 404
    assert client.get(f"/runs/{missing_id}/events").status_code == 404


def test_retry_limit_zero_after_response_suppression_shows_unclaimed_resource(client) -> None:
    """With retry_limit=0 and suppressed response, 1 resource exists and is unclaimed."""
    exp_id = client.post(
        "/experiments",
        json={
            "name": "No retry after suppressed response",
            "workload_type": "scripted_create_resource",
            "workload_config": {"retry_limit": 0, "use_idempotency_key": False},
            "fault_config": {"type": "drop_response_after_success", "on_attempt": 1},
            "assertions_config": {"expected_resource_count": 1},
        },
    ).json()["id"]

    run = client.post(f"/experiments/{exp_id}/runs").json()
    assert run["status"] == RunStatus.COMPLETED.value
    assert run["passed"] is True

    effects = client.get(f"/runs/{run['id']}/effects").json()
    assert len(effects) == 1
    assert effects[0]["status"] == EffectStatus.UNKNOWN.value
    assert effects[0]["external_resource_id"] is None

    assertions = client.get(f"/runs/{run['id']}/assertions").json()
    ev = assertions[0]["evidence"]
    assert len(ev["actual_resource_ids"]) == 1
    assert ev["confirmed_resource_ids"] == []
    assert ev["unclaimed_resource_ids"] == ev["actual_resource_ids"]
    assert ev["unknown_effect_ids"] == [effects[0]["id"]]


def test_409_conflict_transitions_effect_to_failed(db_session_factory) -> None:
    """Real simulator 409 Conflict transitions Effect to FAILED and raises ToolClientError."""
    import pytest
    from app.adapters.simulator_adapter import ToolClientError
    from app.database.models import Run
    from app.journals.service import EffectJournal, EventJournal

    adapter = SimulatorAdapter(settings.simulator_base_url, run_id=uuid.uuid4())
    try:
        adapter.reset_simulator()
        with db_session_factory() as db:
            exp = Experiment(name="409 Test", workload_type="scripted_create_resource")
            db.add(exp)
            db.flush()
            run = Run(experiment_id=exp.id, status=RunStatus.RUNNING.value)
            db.add(run)
            db.commit()
            db.refresh(run)

            ej = EventJournal(db, run.id)
            effj = EffectJournal(db, run.id)

            # First call succeeds with key-409
            adapter.create_resource(
                event_journal=ej,
                effect_journal=effj,
                tool_call_id="call-1",
                attempt=1,
                resource_type="refund",
                data={"amount": 50},
                idempotency_key="key-409",
            )

            # Second call reuses key-409 with different payload -> real 409 from simulator
            with pytest.raises(ToolClientError) as exc_info:
                adapter.create_resource(
                    event_journal=ej,
                    effect_journal=effj,
                    tool_call_id="call-2",
                    attempt=2,
                    resource_type="refund",
                    data={"amount": 999},
                    idempotency_key="key-409",
                )
            assert exc_info.value.status_code == 409

            db.refresh(run)
            assert len(run.effects) == 2
            eff_by_call = {e.tool_call_id: e for e in run.effects}
            assert eff_by_call["call-2"].status == EffectStatus.FAILED.value
            assert eff_by_call["call-2"].evidence["status_code"] == 409
            assert run.events[-1].event_type == "HTTP_RESPONSE_RECEIVED"
            assert run.events[-1].payload["status_code"] == 409
    finally:
        adapter.close()


def test_422_validation_error_transitions_effect_to_failed(db_session_factory) -> None:
    """Real simulator 422 error transitions Effect to FAILED and raises ToolClientError."""
    import pytest
    from app.adapters.simulator_adapter import ToolClientError
    from app.database.models import Run
    from app.journals.service import EffectJournal, EventJournal

    adapter = SimulatorAdapter(settings.simulator_base_url, run_id=uuid.uuid4())
    try:
        adapter.reset_simulator()
        with db_session_factory() as db:
            exp = Experiment(name="422 Test", workload_type="scripted_create_resource")
            db.add(exp)
            db.flush()
            run = Run(experiment_id=exp.id, status=RunStatus.RUNNING.value)
            db.add(run)
            db.commit()
            db.refresh(run)

            with pytest.raises(ToolClientError) as exc_info:
                adapter.create_resource(
                    event_journal=EventJournal(db, run.id),
                    effect_journal=EffectJournal(db, run.id),
                    tool_call_id="call-1",
                    attempt=1,
                    resource_type="",
                    data={},
                )
            assert exc_info.value.status_code == 422

            db.refresh(run)
            assert len(run.effects) == 1
            assert run.effects[0].status == EffectStatus.FAILED.value
            assert run.effects[0].evidence["status_code"] == 422
            assert run.events[-1].event_type == "HTTP_RESPONSE_RECEIVED"
            assert run.events[-1].payload["status_code"] == 422
    finally:
        adapter.close()


def test_timeout_exception_classified_as_unknown(db_session_factory) -> None:
    """httpx.TimeoutException transitions Effect to UNKNOWN and raises ToolTimeoutError."""
    import pytest
    from app.adapters.simulator_adapter import ToolTimeoutError
    from app.database.models import Run
    from app.journals.service import EffectJournal, EventJournal

    def _raise_timeout(_request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("simulated socket read timeout")

    mock_client = httpx.Client(
        base_url="http://localhost:8001",
        transport=httpx.MockTransport(_raise_timeout),
    )
    adapter = SimulatorAdapter("http://localhost:8001", run_id=uuid.uuid4(), http_client=mock_client)
    try:
        with db_session_factory() as db:
            exp = Experiment(name="Timeout Test", workload_type="scripted_create_resource")
            db.add(exp)
            db.flush()
            run = Run(experiment_id=exp.id, status=RunStatus.RUNNING.value)
            db.add(run)
            db.commit()
            db.refresh(run)

            with pytest.raises(ToolTimeoutError):
                adapter.create_resource(
                    event_journal=EventJournal(db, run.id),
                    effect_journal=EffectJournal(db, run.id),
                    tool_call_id="call-1",
                    attempt=1,
                    resource_type="refund",
                    data={"amount": 10},
                )

            db.refresh(run)
            assert run.effects[0].status == EffectStatus.UNKNOWN.value
            assert run.effects[0].evidence["observed_outcome"] == "network_timeout"
            assert run.events[-1].event_type == "HTTP_RESPONSE_DROPPED_TIMEOUT"
    finally:
        mock_client.close()


def test_remote_protocol_and_read_error_classified_as_unknown(db_session_factory) -> None:
    """RemoteProtocolError and ReadError transition Effect to UNKNOWN, never FAILED."""
    import pytest
    from app.adapters.simulator_adapter import SimulatorUnavailableError
    from app.database.models import Run
    from app.journals.service import EffectJournal, EventJournal

    for exc_cls in (httpx.RemoteProtocolError, httpx.ReadError):
        def _raise_transport(request: httpx.Request, cls=exc_cls) -> httpx.Response:
            raise cls("connection broken mid-stream", request=request)

        mock_client = httpx.Client(
            base_url="http://localhost:8001",
            transport=httpx.MockTransport(_raise_transport),
        )
        adapter = SimulatorAdapter("http://localhost:8001", run_id=uuid.uuid4(), http_client=mock_client)
        try:
            with db_session_factory() as db:
                exp = Experiment(name=f"Transport {exc_cls.__name__}", workload_type="scripted_create_resource")
                db.add(exp)
                db.flush()
                run = Run(experiment_id=exp.id, status=RunStatus.RUNNING.value)
                db.add(run)
                db.commit()
                db.refresh(run)

                with pytest.raises(SimulatorUnavailableError):
                    adapter.create_resource(
                        event_journal=EventJournal(db, run.id),
                        effect_journal=EffectJournal(db, run.id),
                        tool_call_id="call-1",
                        attempt=1,
                        resource_type="refund",
                        data={"amount": 10},
                    )

                db.refresh(run)
                assert run.effects[0].status == EffectStatus.UNKNOWN.value
                assert run.effects[0].evidence["observed_outcome"] == "protocol_or_read_error"
                assert run.events[-1].event_type == "HTTP_RESPONSE_UNCERTAIN"
        finally:
            mock_client.close()


def test_failed_transaction_recovery_preserves_history(db_session_factory) -> None:
    """A DB failure during execution rolls back cleanly and persists ERROR + prior history."""
    from sqlalchemy.exc import IntegrityError
    from app.database.models import Event

    class _BrokenWorkload:
        def execute(
            self,
            *,
            db,
            run,
            adapter,
            event_journal,
            effect_journal,
            workload_config,
            fault_config,
        ) -> None:
            # Record one valid event first (committed incrementally)
            event_journal.record("TOOL_CALL_REQUESTED", {"attempt": 1})
            # Force a PostgreSQL UniqueViolation (duplicate sequence_num=1) on the session
            db = event_journal._db
            db.add(Event(run_id=run.id, sequence_num=1, event_type="DUPLICATE"))
            db.commit()

    from app.execution import runner as runner_mod

    original_workload = runner_mod.WORKLOAD_REGISTRY["scripted_create_resource"]
    runner_mod.WORKLOAD_REGISTRY["scripted_create_resource"] = _BrokenWorkload()
    try:
        with db_session_factory() as db:
            exp = Experiment(name="DB Recovery", workload_type="scripted_create_resource")
            db.add(exp)
            db.commit()
            db.refresh(exp)

            run = ExecutionRunner().run_experiment(db, exp)
            assert run.status == RunStatus.ERROR.value
            assert run.passed is None
            assert run.error_message is not None

            # Verify previously committed RUN_STARTED, TOOL_CALL_REQUESTED, and RUN_ERROR are intact
            event_types = [e.event_type for e in run.events]
            assert event_types == ["RUN_STARTED", "TOOL_CALL_REQUESTED", "RUN_ERROR"]
    finally:
        runner_mod.WORKLOAD_REGISTRY["scripted_create_resource"] = original_workload


def test_201_malformed_json_transitions_effect_to_unknown(db_session_factory) -> None:
    """HTTP 201 with malformed JSON transitions Effect to UNKNOWN and records HTTP_RESPONSE_UNCERTAIN."""
    import pytest
    from app.adapters.simulator_adapter import SimulatorUnavailableError
    from app.database.models import Run
    from app.journals.service import EffectJournal, EventJournal

    def _malformed_201(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(201, content=b"not-valid-json")

    mock_client = httpx.Client(
        base_url="http://localhost:8001",
        transport=httpx.MockTransport(_malformed_201),
    )
    adapter = SimulatorAdapter("http://localhost:8001", run_id=uuid.uuid4(), http_client=mock_client)
    try:
        with db_session_factory() as db:
            exp = Experiment(name="Malformed 201", workload_type="scripted_create_resource")
            db.add(exp)
            db.flush()
            run = Run(experiment_id=exp.id, status=RunStatus.RUNNING.value)
            db.add(run)
            db.commit()
            db.refresh(run)

            with pytest.raises(SimulatorUnavailableError, match="malformed JSON"):
                adapter.create_resource(
                    event_journal=EventJournal(db, run.id),
                    effect_journal=EffectJournal(db, run.id),
                    tool_call_id="call-1",
                    attempt=1,
                    resource_type="refund",
                    data={"amount": 10},
                )

            db.refresh(run)
            assert run.effects[0].status == EffectStatus.UNKNOWN.value
            assert run.effects[0].evidence["status_code"] == 201
            assert run.effects[0].evidence["observed_outcome"] == "malformed_response_after_success"
            assert run.events[-1].event_type == "HTTP_RESPONSE_UNCERTAIN"
            assert run.events[-1].payload["reason"] == "malformed_json"
    finally:
        mock_client.close()


def test_201_missing_id_transitions_effect_to_unknown(db_session_factory) -> None:
    """HTTP 201 missing 'id' transitions Effect to UNKNOWN and records HTTP_RESPONSE_UNCERTAIN."""
    import pytest
    from app.adapters.simulator_adapter import SimulatorUnavailableError
    from app.database.models import Run
    from app.journals.service import EffectJournal, EventJournal

    def _missing_id_201(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(201, json={"resource_type": "refund", "data": {"amount": 10}})

    mock_client = httpx.Client(
        base_url="http://localhost:8001",
        transport=httpx.MockTransport(_missing_id_201),
    )
    adapter = SimulatorAdapter("http://localhost:8001", run_id=uuid.uuid4(), http_client=mock_client)
    try:
        with db_session_factory() as db:
            exp = Experiment(name="Missing ID 201", workload_type="scripted_create_resource")
            db.add(exp)
            db.flush()
            run = Run(experiment_id=exp.id, status=RunStatus.RUNNING.value)
            db.add(run)
            db.commit()
            db.refresh(run)

            with pytest.raises(SimulatorUnavailableError, match="without a valid resource id"):
                adapter.create_resource(
                    event_journal=EventJournal(db, run.id),
                    effect_journal=EffectJournal(db, run.id),
                    tool_call_id="call-1",
                    attempt=1,
                    resource_type="refund",
                    data={"amount": 10},
                )

            db.refresh(run)
            assert run.effects[0].status == EffectStatus.UNKNOWN.value
            assert run.effects[0].evidence["status_code"] == 201
            assert run.effects[0].evidence["observed_outcome"] == "invalid_response_payload"
            assert run.events[-1].event_type == "HTTP_RESPONSE_UNCERTAIN"
            assert run.events[-1].payload["reason"] == "missing_resource_id"
    finally:
        mock_client.close()


def test_302_redirect_and_non_string_id_transition_effect_to_unknown(
    db_session_factory,
) -> None:
    """Unexpected 3xx status and non-string resource IDs transition Effect to UNKNOWN."""
    import pytest
    from app.adapters.simulator_adapter import SimulatorUnavailableError
    from app.database.models import Run
    from app.journals.service import EffectJournal, EventJournal

    for resp_obj in (
        httpx.Response(302, headers={"Location": "http://localhost:8001/other"}),
        httpx.Response(201, json={"id": 12345, "resource_type": "refund"}),
    ):
        mock_client = httpx.Client(
            base_url="http://localhost:8001",
            transport=httpx.MockTransport(lambda _req, r=resp_obj: r),
        )
        adapter = SimulatorAdapter("http://localhost:8001", run_id=uuid.uuid4(), http_client=mock_client)
        try:
            with db_session_factory() as db:
                exp = Experiment(name="Unexpected Resp", workload_type="scripted_create_resource")
                db.add(exp)
                db.flush()
                run = Run(experiment_id=exp.id, status=RunStatus.RUNNING.value)
                db.add(run)
                db.commit()
                db.refresh(run)

                with pytest.raises(SimulatorUnavailableError):
                    adapter.create_resource(
                        event_journal=EventJournal(db, run.id),
                        effect_journal=EffectJournal(db, run.id),
                        tool_call_id="call-1",
                        attempt=1,
                        resource_type="refund",
                        data={"amount": 10},
                    )

                db.refresh(run)
                assert run.effects[0].status == EffectStatus.UNKNOWN.value
                assert run.events[-1].event_type == "HTTP_RESPONSE_UNCERTAIN"
        finally:
            mock_client.close()


def test_scripted_workload_reuses_logical_operation_and_increments_attempt(
    client,
) -> None:
    """Scripted retries share one logical_operation_id and increment attempt 1 -> 2."""
    exp_id = client.post(
        "/experiments",
        json={
            "name": "Scripted Logical Op Continuity",
            "workload_type": "scripted_create_resource",
            "workload_config": {"retry_limit": 1, "use_idempotency_key": True},
            "fault_config": {"type": "drop_response_after_success", "on_attempt": 1},
            "assertions_config": {"expected_resource_count": 1},
        },
    ).json()["id"]

    run = client.post(f"/experiments/{exp_id}/runs").json()
    assert run["status"] == RunStatus.COMPLETED.value
    assert run["passed"] is True

    effects = client.get(f"/runs/{run['id']}/effects").json()
    assert len(effects) == 2
    assert effects[0]["tool_call_id"] == "call-1"
    assert effects[1]["tool_call_id"] == "call-2"
    assert effects[0]["logical_operation_id"] == effects[1]["logical_operation_id"]
    assert effects[0]["attempt"] == 1
    assert effects[1]["attempt"] == 2
    assert effects[0]["idempotency_key"] == effects[1]["idempotency_key"]
    assert effects[0]["idempotency_key"] is not None


@pytest.mark.parametrize("status_code", [500, 503])
def test_5xx_responses_transition_effect_to_unknown(
    db_session_factory, status_code: int
) -> None:
    """HTTP 500 and 503 transition Effect to UNKNOWN (never FAILED) and record evidence."""
    from app.adapters.simulator_adapter import SimulatorUnavailableError
    from app.database.models import Run
    from app.journals.service import EffectJournal, EventJournal

    mock_client = httpx.Client(
        base_url="http://localhost:8001",
        transport=httpx.MockTransport(
            lambda _req: httpx.Response(status_code, json={"detail": "server error"})
        ),
    )
    adapter = SimulatorAdapter("http://localhost:8001", run_id=uuid.uuid4(), http_client=mock_client)
    try:
        with db_session_factory() as db:
            exp = Experiment(name=f"HTTP {status_code}", workload_type="scripted_create_resource")
            db.add(exp)
            db.flush()
            run = Run(experiment_id=exp.id, status=RunStatus.RUNNING.value)
            db.add(run)
            db.commit()
            db.refresh(run)

            with pytest.raises(SimulatorUnavailableError, match=str(status_code)):
                adapter.create_resource(
                    event_journal=EventJournal(db, run.id),
                    effect_journal=EffectJournal(db, run.id),
                    tool_call_id="call-1",
                    attempt=1,
                    resource_type="refund",
                    data={"amount": 10},
                )

            db.refresh(run)
            assert run.effects[0].status == EffectStatus.UNKNOWN.value
            assert run.effects[0].evidence["status_code"] == status_code
            assert run.effects[0].evidence["observed_outcome"] == "server_error"
            assert run.events[-1].event_type == "HTTP_RESPONSE_RECEIVED"
            assert run.events[-1].payload["status_code"] == status_code
    finally:
        mock_client.close()


def test_concurrent_run_lock_contention_returns_409_and_releases_on_error(
    client, db_session_factory
) -> None:
    """Two overlapping run requests: second gets 409 without mutating simulator, lock releases."""
    import threading
    from app.core.config import settings
    from app.execution import runner as runner_mod

    simulator_url = settings.simulator_base_url

    started = threading.Event()
    proceed = threading.Event()
    first_result: dict[str, Any] = {}

    orig_workload = runner_mod.WORKLOAD_REGISTRY["scripted_create_resource"]

    class _PausingWorkload:
        def execute(
            self,
            *,
            db,
            run,
            adapter,
            event_journal,
            effect_journal,
            workload_config,
            fault_config,
        ) -> None:
            orig_workload.execute(
                db=db,
                run=run,
                adapter=adapter,
                event_journal=event_journal,
                effect_journal=effect_journal,
                workload_config=workload_config,
                fault_config=fault_config,
            )
            first_result["run_id"] = str(run.id)
            started.set()
            assert proceed.wait(timeout=10), "Timed out waiting for test to release first run"

    runner_mod.WORKLOAD_REGISTRY["scripted_create_resource"] = _PausingWorkload()  # type: ignore[assignment]
    try:
        exp_id = client.post(
            "/experiments",
            json={
                "name": "Lock Contention",
                "workload_type": "scripted_create_resource",
                "assertions_config": {"expected_resource_count": 1},
            },
        ).json()["id"]

        def _run_first() -> None:
            resp = client.post(f"/experiments/{exp_id}/runs")
            first_result["status_code"] = resp.status_code
            first_result["body"] = resp.json()

        t = threading.Thread(target=_run_first, daemon=True)
        t.start()
        try:
            assert started.wait(timeout=10), "First run did not reach pause point"

            # Simulator has 1 resource from the in-progress first run
            run_headers = {"X-Forge-Run-Id": first_result["run_id"]}
            before_state = httpx.get(
                f"{simulator_url}/resources", headers=run_headers, timeout=5.0
            ).json()
            assert len(before_state) == 1

            # Second overlapping request must be rejected with HTTP 409
            second_resp = client.post(f"/experiments/{exp_id}/runs")
            assert second_resp.status_code == 409
            assert "Concurrent runs are not supported" in second_resp.json()["detail"]

            # Rejected request must not reset or mutate simulator state
            after_state = httpx.get(
                f"{simulator_url}/resources", headers=run_headers, timeout=5.0
            ).json()
            assert after_state == before_state
        finally:
            proceed.set()
            t.join(timeout=10)

        assert not t.is_alive()
        assert first_result["status_code"] == 201
        assert first_result["body"]["status"] == RunStatus.COMPLETED.value
        assert not runner_mod._ACTIVE_RUN_LOCK.locked()
    finally:
        runner_mod.WORKLOAD_REGISTRY["scripted_create_resource"] = orig_workload

    # Verify lock is released even after an error path
    with db_session_factory() as db:
        exp = db.get(Experiment, uuid.UUID(exp_id))
        assert exp is not None
        bad_adapter = SimulatorAdapter("http://127.0.0.1:59999", timeout_seconds=0.5)
        try:
            err_run = ExecutionRunner(adapter=bad_adapter).run_experiment(db, exp)
            assert err_run.status == RunStatus.ERROR.value
        finally:
            bad_adapter.close()
    assert not runner_mod._ACTIVE_RUN_LOCK.locked()

    # Subsequent run acquires the lock cleanly and succeeds
    ok_exp_id = client.post(
        "/experiments",
        json={"name": "Post-Error Run", "workload_type": "scripted_create_resource"},
    ).json()["id"]
    ok_resp = client.post(f"/experiments/{ok_exp_id}/runs")
    assert ok_resp.status_code == 201
    assert ok_resp.json()["status"] == RunStatus.COMPLETED.value
