from collections.abc import Callable, Generator

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import settings
from app.database.session import get_db
from app.main import app

ALL_TABLES_TRUNCATE_SQL = (
    "TRUNCATE TABLE approval_revocations, approval_supersessions, operator_approvals, "
    "effect_reconciliations, assertion_results, effects, events, runs, experiments RESTART IDENTITY"
)


def validate_test_database_name(db_name: str | None) -> str:
    """Refuse destructive test setup unless database name ends with '_test'."""
    if not db_name or not db_name.endswith("_test"):
        raise RuntimeError(
            f"Refusing destructive test operation on non-test database: {db_name!r}. "
            "Test database name must end with '_test'."
        )
    return db_name


def _get_test_database_url() -> str:
    """Derive an isolated test database URL from settings.database_url."""
    url = make_url(settings.database_url)
    base_name = url.database or "forge"
    test_db_name = base_name if base_name.endswith("_test") else f"{base_name}_test"
    validate_test_database_name(test_db_name)
    return url.set(database=test_db_name).render_as_string(hide_password=False)


def _ensure_test_database_exists(test_db_url: str) -> None:
    """Create the isolated PostgreSQL test database if it does not exist."""
    url = make_url(test_db_url)
    test_db_name = validate_test_database_name(url.database)
    admin_url = url.set(database="postgres").render_as_string(hide_password=False)

    admin_engine = create_engine(admin_url, isolation_level="AUTOCOMMIT")
    try:
        with admin_engine.connect() as conn:
            exists = conn.execute(
                text("SELECT 1 FROM pg_database WHERE datname = :name"),
                {"name": test_db_name},
            ).scalar()
            if not exists:
                conn.execute(text(f'CREATE DATABASE "{test_db_name}"'))
    finally:
        admin_engine.dispose()


@pytest.fixture(scope="session")
def test_engine():
    """Provision the isolated PostgreSQL test DB and apply Alembic migrations."""
    test_db_url = _get_test_database_url()
    validate_test_database_name(make_url(test_db_url).database)
    _ensure_test_database_exists(test_db_url)

    # Override sqlalchemy.url during Alembic upgrade so migrations run on forge_test
    alembic_cfg = Config("alembic.ini")
    original_url = settings.database_url
    settings.database_url = test_db_url
    try:
        command.upgrade(alembic_cfg, "head")
    finally:
        settings.database_url = original_url

    engine = create_engine(test_db_url, pool_pre_ping=True)
    try:
        yield engine
    finally:
        engine.dispose()


@pytest.fixture()
def db_session_factory(
    test_engine,
) -> Generator[Callable[[], Session], None, None]:
    """Yield a factory for creating clean PostgreSQL sessions per test."""
    validate_test_database_name(test_engine.url.database)
    factory = sessionmaker(
        bind=test_engine,
        autocommit=False,
        autoflush=False,
        class_=Session,
    )

    with test_engine.begin() as conn:
        conn.execute(text(ALL_TABLES_TRUNCATE_SQL))

    try:
        yield factory
    finally:
        with test_engine.begin() as conn:
            conn.execute(text(ALL_TABLES_TRUNCATE_SQL))


@pytest.fixture()
def client(db_session_factory) -> Generator[TestClient, None, None]:
    """Provide a FastAPI TestClient whose get_db dependency uses forge_test."""

    def _override_get_db() -> Generator[Session, None, None]:
        with db_session_factory() as db:
            yield db

    app.dependency_overrides[get_db] = _override_get_db
    try:
        with TestClient(app) as test_client:
            yield test_client
    finally:
        app.dependency_overrides.clear()
