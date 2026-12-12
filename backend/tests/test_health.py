from fastapi.testclient import TestClient

from app.database.session import check_database_connection
from app.main import app


def test_database_connectivity() -> None:
    """Verify SQLAlchemy can execute SELECT 1 against the configured PostgreSQL database."""
    check_database_connection()


def test_health_endpoint() -> None:
    """Verify GET /health returns 200 OK when PostgreSQL is reachable."""
    client = TestClient(app)
    response = client.get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok", "database": "connected"}
