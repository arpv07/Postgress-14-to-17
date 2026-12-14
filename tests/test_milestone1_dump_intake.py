from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import get_settings
from app.core.database import Base, get_db
from app.main import create_app
from app.models.input_source import InputSource  # noqa: F401
from app.models.project import MigrationProject  # noqa: F401


@pytest.fixture()
def client_and_session(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    db_file = tmp_path / "test_migration.db"
    dump_dir = tmp_path / "dumps"

    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db_file}")
    monkeypatch.setenv("DUMP_STORAGE_DIR", str(dump_dir))
    monkeypatch.setenv("APP_ENV", "development")
    get_settings.cache_clear()

    engine = create_engine(
        f"sqlite:///{db_file}",
        connect_args={"check_same_thread": False},
    )
    TestingSessionLocal = sessionmaker(
        bind=engine,
        class_=Session,
        autoflush=False,
        expire_on_commit=False,
    )
    Base.metadata.create_all(bind=engine)

    app = create_app(initialize_database=False)

    def override_get_db():
        db = TestingSessionLocal()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db

    with TestClient(app) as client:
        yield client, TestingSessionLocal, dump_dir

    engine.dispose()
    get_settings.cache_clear()


def _create_project(session_factory) -> str:
    with session_factory() as db:
        project = MigrationProject(
            name="PG14 to PG17 POC",
            source_version="14",
            target_version="17",
            status="created",
        )
        db.add(project)
        db.commit()
        db.refresh(project)
        return project.id


def test_upload_plain_sql_dump_succeeds_with_caveat(client_and_session):
    client, session_factory, _ = client_and_session
    project_id = _create_project(session_factory)

    sql_payload = (
        "-- PostgreSQL database dump\n"
        "CREATE SCHEMA app;\n"
        "CREATE TABLE app.orders (id integer PRIMARY KEY, amount numeric(10, 2));\n"
    ).encode("utf-8")

    response = client.post(
        f"/api/v1/projects/{project_id}/inputs/upload",
        files={"file": ("orders_backup.sql", sql_payload, "application/sql")},
        data={"display_name": "Orders Plain Dump"},
    )

    assert response.status_code == 201
    body = response.json()
    assert body["project_id"] == project_id
    assert body["status"] == "processed"
    assert body["validation"]["is_valid"] is True
    assert body["validation"]["detected_format"] == "plain_sql"
    assert body["validation"]["restore_validity_guaranteed"] is False
    assert body["job_id"]
    assert body["input_id"]


def test_upload_custom_dump_inspects_with_pg_restore(client_and_session):
    client, session_factory, _ = client_and_session
    project_id = _create_project(session_factory)

    custom_bytes = b"PGDMP\x01\x0e\x00custom-archive-fixture"

    class CompletedProc:
        returncode = 0
        stdout = "; Archive created at Mon Dec 14 2026\n1234; 1259 1247 TABLE public orders postgres\n"
        stderr = ""

    with patch("app.services.dump_service.subprocess.run", return_value=CompletedProc()) as mock_run:
        response = client.post(
            f"/api/v1/projects/{project_id}/inputs/upload",
            files={"file": ("prod.dump", custom_bytes, "application/octet-stream")},
        )

    assert response.status_code == 201
    body = response.json()
    assert body["status"] == "processed"
    assert body["validation"]["is_valid"] is True
    assert body["validation"]["detected_format"] == "custom"
    assert body["validation"]["toc_entries_count"] == 1
    assert mock_run.called


def test_upload_rejects_mismatched_or_invalid_binary_file(client_and_session):
    client, session_factory, _ = client_and_session
    project_id = _create_project(session_factory)

    invalid_bytes = b"\x00\x01\x02\x03not-a-pg-dump\xff\xfe"

    response = client.post(
        f"/api/v1/projects/{project_id}/inputs/upload",
        files={"file": ("fake.dump", invalid_bytes, "application/octet-stream")},
    )

    assert response.status_code == 201
    body = response.json()
    assert body["status"] == "failed"
    assert body["validation"]["is_valid"] is False
    assert body["validation"]["detected_format"] == "unknown"


def test_upload_nonexistent_project_returns_404(client_and_session):
    client, _, _ = client_and_session

    response = client.post(
        "/api/v1/projects/missing-project-id/inputs/upload",
        files={"file": ("test.sql", b"SELECT 1;", "text/plain")},
    )

    assert response.status_code == 404