import uuid
from datetime import datetime, timedelta, timezone

from app.database.models import Experiment, Run, RunStatus


def test_list_endpoints_empty(client) -> None:
    """GET /experiments and GET /runs return empty paginated responses when no data exists."""
    exp_resp = client.get("/experiments")
    assert exp_resp.status_code == 200
    assert exp_resp.json() == {"items": [], "total": 0, "limit": 50, "offset": 0}

    runs_resp = client.get("/runs")
    assert runs_resp.status_code == 200
    assert runs_resp.json() == {
        "items": [],
        "total": 0,
        "passed_count": 0,
        "failed_count": 0,
        "limit": 50,
        "offset": 0,
    }


def test_list_experiments_and_runs_ordering_pagination_and_aggregations(
    client, db_session_factory
) -> None:
    """Verify ordering, limit/offset pagination, run_count, latest_run_status, and global counts."""
    base_time = datetime(2026, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
    with db_session_factory() as db:
        exp_old = Experiment(
            name="Old Experiment",
            workload_type="scripted_create_resource",
            created_at=base_time,
        )
        exp_new = Experiment(
            name="New Experiment",
            workload_type="scripted_create_resource",
            created_at=base_time + timedelta(minutes=5),
        )
        db.add_all([exp_old, exp_new])
        db.flush()

        r1 = Run(
            experiment_id=exp_old.id,
            status=RunStatus.COMPLETED.value,
            passed=True,
            started_at=base_time + timedelta(minutes=1),
        )
        r2 = Run(
            experiment_id=exp_old.id,
            status=RunStatus.ERROR.value,
            passed=False,
            started_at=base_time + timedelta(minutes=2),
        )
        r3 = Run(
            experiment_id=exp_new.id,
            status=RunStatus.COMPLETED.value,
            passed=True,
            started_at=base_time + timedelta(minutes=6),
        )
        db.add_all([r1, r2, r3])
        db.commit()
        exp_old_id = str(exp_old.id)
        exp_new_id = str(exp_new.id)

    # Experiments ordered newest first, with accurate run_count and latest_run_status
    page1 = client.get("/experiments?limit=1&offset=0").json()
    assert page1["total"] == 2
    assert len(page1["items"]) == 1
    assert page1["items"][0]["id"] == exp_new_id
    assert page1["items"][0]["run_count"] == 1
    assert page1["items"][0]["latest_run_status"] == RunStatus.COMPLETED.value

    page2 = client.get("/experiments?limit=1&offset=1").json()
    assert page2["total"] == 2
    assert len(page2["items"]) == 1
    assert page2["items"][0]["id"] == exp_old_id
    assert page2["items"][0]["run_count"] == 2
    assert page2["items"][0]["latest_run_status"] == RunStatus.ERROR.value

    # Global runs list: limit=1 still reports global total=3, passed_count=2, failed_count=1
    runs_page1 = client.get("/runs?limit=1&offset=0").json()
    assert runs_page1["total"] == 3
    assert runs_page1["passed_count"] == 2
    assert runs_page1["failed_count"] == 1
    assert len(runs_page1["items"]) == 1
    assert runs_page1["items"][0]["experiment_id"] == exp_new_id

    # Experiment-specific runs
    exp_runs = client.get(f"/experiments/{exp_old_id}/runs").json()
    assert exp_runs["total"] == 2
    assert exp_runs["passed_count"] == 1
    assert exp_runs["failed_count"] == 1
    assert exp_runs["items"][0]["status"] == RunStatus.ERROR.value


def test_list_experiment_runs_404_for_unknown_id(client) -> None:
    """GET /experiments/{unknown_id}/runs returns 404."""
    resp = client.get(f"/experiments/{uuid.uuid4()}/runs")
    assert resp.status_code == 404
    assert resp.json()["detail"] == "Experiment not found"


def test_cors_preflight_allows_vite_origin_and_blocks_unknown(client) -> None:
    """CORS preflight allows configured Vite origin and rejects unconfigured origins."""
    ok_resp = client.options(
        "/experiments",
        headers={
            "Origin": "http://localhost:5173",
            "Access-Control-Request-Method": "POST",
        },
    )
    assert ok_resp.status_code == 200
    assert ok_resp.headers.get("access-control-allow-origin") == "http://localhost:5173"

    bad_resp = client.options(
        "/experiments",
        headers={
            "Origin": "https://evil.example.com",
            "Access-Control-Request-Method": "POST",
        },
    )
    assert "access-control-allow-origin" not in bad_resp.headers
