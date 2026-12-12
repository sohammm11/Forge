import uuid
from concurrent.futures import ThreadPoolExecutor

from app.models import SimResource


def test_create_resource(client) -> None:
    """Create a simulated external resource and verify returned fields."""
    resp = client.post(
        "/resources",
        json={"resource_type": "refund", "data": {"amount": 50, "currency": "USD"}},
    )
    assert resp.status_code == 201
    body = resp.json()
    assert uuid.UUID(body["id"])
    assert body["resource_type"] == "refund"
    assert body["data"] == {"amount": 50, "currency": "USD"}
    assert body["created_at"]


def test_get_resource_by_id(client) -> None:
    """Retrieve a created resource by ID and return 404 for unknown ID."""
    created = client.post(
        "/resources",
        json={"resource_type": "ticket", "data": {"subject": "help"}},
    ).json()

    resp = client.get(f"/resources/{created['id']}")
    assert resp.status_code == 200
    assert resp.json()["id"] == created["id"]
    assert resp.json()["data"] == {"subject": "help"}

    missing = client.get(f"/resources/{uuid.uuid4()}")
    assert missing.status_code == 404


def test_list_resources_and_inspect_state(client) -> None:
    """List resources and inspect ground-truth external state."""
    r1 = client.post("/resources", json={"resource_type": "item", "data": {"n": 1}})
    r2 = client.post("/resources", json={"resource_type": "item", "data": {"n": 2}})
    assert r1.status_code == 201
    assert r2.status_code == 201

    listed = client.get("/resources")
    assert listed.status_code == 200
    assert len(listed.json()) == 2

    state = client.get("/admin/state")
    assert state.status_code == 200
    assert state.json()["resource_count"] == 2
    assert state.json()["idempotency_record_count"] == 0
    assert len(state.json()["resources"]) == 2


def test_creation_without_idempotency_key_creates_separate_resources(client) -> None:
    """Repeated POSTs without Idempotency-Key create distinct resources."""
    r1 = client.post("/resources", json={"resource_type": "order", "data": {"x": 1}})
    r2 = client.post("/resources", json={"resource_type": "order", "data": {"x": 1}})
    assert r1.status_code == 201
    assert r2.status_code == 201
    assert r1.json()["id"] != r2.json()["id"]

    state = client.get("/admin/state").json()
    assert state["resource_count"] == 2


def test_repeated_request_with_same_idempotency_key(client) -> None:
    """Repeated request with same Idempotency-Key returns original resource."""
    headers = {"Idempotency-Key": "req-abc-123"}
    r1 = client.post(
        "/resources",
        json={"resource_type": "refund", "data": {"amount": 25}},
        headers=headers,
    )
    r2 = client.post(
        "/resources",
        json={"resource_type": "refund", "data": {"amount": 25}},
        headers=headers,
    )

    assert r1.status_code == 201
    assert r2.status_code == 200
    assert r2.headers.get("X-Idempotent-Replay") == "true"
    assert r1.json()["id"] == r2.json()["id"]

    state = client.get("/admin/state").json()
    assert state["resource_count"] == 1
    assert state["idempotency_record_count"] == 1


def test_concurrent_requests_with_same_idempotency_key(client) -> None:
    """Concurrent requests sharing one Idempotency-Key create exactly one resource."""
    key = f"concurrent-{uuid.uuid4()}"

    def _send_once(_i: int):
        return client.post(
            "/resources",
            json={"resource_type": "payment", "data": {"amount": 100}},
            headers={"Idempotency-Key": key},
        )

    with ThreadPoolExecutor(max_workers=5) as pool:
        responses = list(pool.map(_send_once, range(5)))

    status_codes = [r.status_code for r in responses]
    assert status_codes.count(201) == 1
    assert status_codes.count(200) == 4

    returned_ids = {r.json()["id"] for r in responses}
    assert len(returned_ids) == 1

    state = client.get("/admin/state").json()
    assert state["resource_count"] == 1
    assert state["idempotency_record_count"] == 1


def test_different_idempotency_keys_create_different_resources(client) -> None:
    """Distinct Idempotency-Key headers create distinct resources."""
    r1 = client.post(
        "/resources",
        json={"resource_type": "refund", "data": {"amount": 10}},
        headers={"Idempotency-Key": "key-1"},
    )
    r2 = client.post(
        "/resources",
        json={"resource_type": "refund", "data": {"amount": 10}},
        headers={"Idempotency-Key": "key-2"},
    )
    assert r1.status_code == 201
    assert r2.status_code == 201
    assert r1.json()["id"] != r2.json()["id"]

    state = client.get("/admin/state").json()
    assert state["resource_count"] == 2
    assert state["idempotency_record_count"] == 2


def test_reset_clears_resources_and_idempotency_records(client) -> None:
    """POST /admin/reset requires admin header and clears all simulator state."""
    client.post(
        "/resources",
        json={"resource_type": "refund", "data": {}},
        headers={"Idempotency-Key": "key-to-clear"},
    )

    forbidden = client.post("/admin/reset")
    assert forbidden.status_code == 403

    reset = client.post("/admin/reset", headers={"X-Forge-Admin": "true"})
    assert reset.status_code == 200
    assert reset.json() == {
        "deleted_resources": 1,
        "deleted_idempotency_records": 1,
    }

    state = client.get("/admin/state").json()
    assert state["resource_count"] == 0
    assert state["idempotency_record_count"] == 0


def test_invalid_inputs_return_validation_errors(client) -> None:
    """Malformed payloads, empty keys, and invalid UUIDs return 422."""
    empty_type = client.post("/resources", json={"resource_type": "", "data": {}})
    assert empty_type.status_code == 422

    missing_type = client.post("/resources", json={"data": {}})
    assert missing_type.status_code == 422

    empty_key = client.post(
        "/resources",
        json={"resource_type": "item", "data": {}},
        headers={"Idempotency-Key": ""},
    )
    assert empty_key.status_code == 422

    bad_uuid = client.get("/resources/not-a-uuid")
    assert bad_uuid.status_code == 422


def test_persistence_across_separate_database_sessions(db_session_factory) -> None:
    """Verify simulator resources persist across independent PostgreSQL sessions."""
    with db_session_factory() as s1:
        res = SimResource(run_id=uuid.uuid4(), resource_type="invoice", data={"total": 42})
        s1.add(res)
        s1.commit()
        res_id = res.id

    with db_session_factory() as s2:
        fetched = s2.get(SimResource, res_id)
        assert fetched is not None
        assert fetched.resource_type == "invoice"
        assert fetched.data == {"total": 42}


def test_same_key_with_different_payload_returns_409_conflict(client) -> None:
    """Reusing an Idempotency-Key with a different payload returns 409 Conflict."""
    key = "conflict-key-1"
    r1 = client.post(
        "/resources",
        json={"resource_type": "refund", "data": {"amount": 50}},
        headers={"Idempotency-Key": key},
    )
    assert r1.status_code == 201

    diff_data = client.post(
        "/resources",
        json={"resource_type": "refund", "data": {"amount": 999}},
        headers={"Idempotency-Key": key},
    )
    assert diff_data.status_code == 409

    diff_type = client.post(
        "/resources",
        json={"resource_type": "payout", "data": {"amount": 50}},
        headers={"Idempotency-Key": key},
    )
    assert diff_type.status_code == 409

    state = client.get("/admin/state").json()
    assert state["resource_count"] == 1
    assert state["idempotency_record_count"] == 1


def test_concurrent_requests_with_different_keys_create_distinct_resources(client) -> None:
    """Concurrent requests with distinct Idempotency-Keys create distinct resources."""

    def _send_unique(i: int):
        return client.post(
            "/resources",
            json={"resource_type": "payment", "data": {"index": i}},
            headers={"Idempotency-Key": f"distinct-{i}-{uuid.uuid4()}"},
        )

    with ThreadPoolExecutor(max_workers=5) as pool:
        responses = list(pool.map(_send_unique, range(5)))

    assert all(r.status_code == 201 for r in responses)
    returned_ids = {r.json()["id"] for r in responses}
    assert len(returned_ids) == 5

    state = client.get("/admin/state").json()
    assert state["resource_count"] == 5
    assert state["idempotency_record_count"] == 5


def test_run_isolation_between_runs_and_reset_isolation(client) -> None:
    """Run A and Run B have isolated resources, lookups, state, and resets."""
    run_a = {"X-Forge-Run-Id": str(uuid.uuid4())}
    run_b = {"X-Forge-Run-Id": str(uuid.uuid4())}

    res_a = client.post(
        "/resources",
        json={"resource_type": "refund", "data": {"amount": 10}},
        headers=run_a,
    )
    assert res_a.status_code == 201
    res_a_id = res_a.json()["id"]

    # Run B cannot see Run A's resource in list, get, or /admin/state
    assert client.get("/resources", headers=run_b).json() == []
    assert client.get(f"/resources/{res_a_id}", headers=run_b).status_code == 404
    assert client.get("/admin/state", headers=run_b).json()["resource_count"] == 0

    # Run B creates its own resource and resets Run B; Run A is untouched
    res_b = client.post(
        "/resources",
        json={"resource_type": "refund", "data": {"amount": 20}},
        headers=run_b,
    )
    assert res_b.status_code == 201
    reset_b = client.post(
        "/admin/reset",
        headers={**run_b, "X-Forge-Admin": "true"},
    )
    assert reset_b.status_code == 200
    assert reset_b.json()["deleted_resources"] == 1

    assert len(client.get("/resources", headers=run_a).json()) == 1
    assert client.get(f"/resources/{res_a_id}", headers=run_a).status_code == 200


def test_same_idempotency_key_independent_across_runs(client) -> None:
    """Two different runs can use the same Idempotency-Key independently."""
    run_a = {"X-Forge-Run-Id": str(uuid.uuid4()), "Idempotency-Key": "shared-key"}
    run_b = {"X-Forge-Run-Id": str(uuid.uuid4()), "Idempotency-Key": "shared-key"}

    ra = client.post(
        "/resources",
        json={"resource_type": "refund", "data": {"amount": 100}},
        headers=run_a,
    )
    rb = client.post(
        "/resources",
        json={"resource_type": "refund", "data": {"amount": 200}},
        headers=run_b,
    )
    assert ra.status_code == 201
    assert rb.status_code == 201
    assert ra.json()["id"] != rb.json()["id"]


def test_missing_and_malformed_run_id_header_rejected(client) -> None:
    """Missing or malformed X-Forge-Run-Id headers are rejected with 400/422."""
    from fastapi.testclient import TestClient
    from app.main import app

    with TestClient(app) as bare_client:
        missing = bare_client.get("/resources")
        assert missing.status_code == 400
        assert "Missing X-Forge-Run-Id" in missing.json()["detail"]

        malformed = bare_client.get(
            "/resources", headers={"X-Forge-Run-Id": "not-a-uuid"}
        )
        assert malformed.status_code == 422
        assert "Malformed X-Forge-Run-Id" in malformed.json()["detail"]


def test_sentinel_records_preserved_across_run_resets(client, db_session_factory) -> None:
    """Pre-existing sentinel records (00000000-...) are preserved when a run resets."""
    sentinel_run_id = uuid.UUID("00000000-0000-0000-0000-000000000000")
    with db_session_factory() as db:
        db.add(
            SimResource(
                run_id=sentinel_run_id,
                resource_type="legacy",
                data={"from": "migration"},
            )
        )
        db.commit()

    run_x = {"X-Forge-Run-Id": str(uuid.uuid4()), "X-Forge-Admin": "true"}
    client.post("/admin/reset", headers=run_x)

    sentinel_list = client.get(
        "/resources", headers={"X-Forge-Run-Id": str(sentinel_run_id)}
    )
    assert sentinel_list.status_code == 200
    assert len(sentinel_list.json()) == 1
    assert sentinel_list.json()[0]["resource_type"] == "legacy"


def test_admin_fence_registration_and_stale_reset_rejection(client) -> None:
    """A-D, G: /admin/fence advances generation, is idempotent for same gen, rejects lower gen and stale reset."""
    run_id = str(uuid.uuid4())
    base_headers = {"X-Forge-Run-Id": run_id, "X-Forge-Admin": "true"}

    # Register gen 2
    r1 = client.post(
        "/admin/fence", headers={**base_headers, "X-Forge-Lease-Generation": "2"}
    )
    assert r1.status_code == 200
    assert r1.json()["registered_generation"] == 2

    # Re-registering gen 2 is safe
    r2 = client.post(
        "/admin/fence", headers={**base_headers, "X-Forge-Lease-Generation": "2"}
    )
    assert r2.status_code == 200
    assert r2.json()["registered_generation"] == 2

    # Registering gen 1 after gen 2 is rejected with 409
    r3 = client.post(
        "/admin/fence", headers={**base_headers, "X-Forge-Lease-Generation": "1"}
    )
    assert r3.status_code == 409

    # Gen 1 POST /resources is rejected with 409
    r4 = client.post(
        "/resources",
        json={"resource_type": "refund", "data": {"amount": 10}},
        headers={"X-Forge-Run-Id": run_id, "X-Forge-Lease-Generation": "1"},
    )
    assert r4.status_code == 409

    # Stale gen 1 POST /admin/reset is rejected with 409
    r5 = client.post(
        "/admin/reset",
        headers={**base_headers, "X-Forge-Lease-Generation": "1"},
    )
    assert r5.status_code == 409


def test_admin_idempotency_lookup_and_paginated_state(client) -> None:
    """GET /admin/idempotency/{key} and paginated GET /admin/state return fence & records."""
    run_id = str(uuid.uuid4())
    other_run_id = str(uuid.uuid4())
    headers = {"X-Forge-Run-Id": run_id, "X-Forge-Lease-Generation": "3"}

    r1 = client.post(
        "/resources",
        json={"resource_type": "refund", "data": {"amount": 1}},
        headers={**headers, "Idempotency-Key": "k-1"},
    )
    r2 = client.post(
        "/resources",
        json={"resource_type": "refund", "data": {"amount": 2}},
        headers={**headers, "Idempotency-Key": "k-2"},
    )
    assert r1.status_code == 201
    assert r2.status_code == 201

    # Direct lookup found
    found = client.get("/admin/idempotency/k-1", headers={"X-Forge-Run-Id": run_id})
    assert found.status_code == 200
    body = found.json()
    assert body["resource_id"] == r1.json()["id"]
    assert body["resource_exists"] is True
    assert body["max_fence_generation"] == 3

    # Missing key returns 404 with max_fence_generation
    missing = client.get(
        "/admin/idempotency/no-such-key", headers={"X-Forge-Run-Id": run_id}
    )
    assert missing.status_code == 404
    assert missing.json()["detail"]["max_fence_generation"] == 3

    # Wrong run returns 404
    wrong_run = client.get(
        "/admin/idempotency/k-1", headers={"X-Forge-Run-Id": other_run_id}
    )
    assert wrong_run.status_code == 404

    # Paginated /admin/state
    p1 = client.get(
        "/admin/state?limit=1&offset=0", headers={"X-Forge-Run-Id": run_id}
    ).json()
    assert p1["total_records"] == 2
    assert p1["has_more"] is True
    assert p1["next_offset"] == 1
    assert len(p1["idempotency_records"]) == 1
    assert p1["max_fence_generation"] == 3

    p2 = client.get(
        "/admin/state?limit=1&offset=1", headers={"X-Forge-Run-Id": run_id}
    ).json()
    assert p2["has_more"] is False
    assert p2["next_offset"] is None
    assert len(p2["idempotency_records"]) == 1
