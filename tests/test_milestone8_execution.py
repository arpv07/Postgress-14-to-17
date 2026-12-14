from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import get_settings
from app.core.database import Base, get_db
from app.main import create_app
from app.models.input_source import InputSource
from app.models.project import MigrationProject


@pytest.fixture()
def client_and_session(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    db_file = tmp_path / "test_m8.db"
    artifacts_dir = tmp_path / "artifacts"

    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db_file}")
    monkeypatch.setenv("ARTIFACTS_DIR", str(artifacts_dir))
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
        yield client, TestingSessionLocal, artifacts_dir

    engine.dispose()
    get_settings.cache_clear()


def _seed_project_and_input(session_factory) -> tuple[str, str]:
    with session_factory() as db:
        project = MigrationProject(
            name="Execution POC",
            source_version="14",
            target_version="17",
            status="created",
        )
        db.add(project)
        db.flush()

        inp = InputSource(
            project_id=project.id,
            input_type="database_dump",
            display_name="dump.sql",
            status="processed",
            metadata_json={"validation": {"file_size_bytes": 2048}},
        )
        db.add(inp)
        db.commit()
        db.refresh(project)
        db.refresh(inp)
        return project.id, inp.id


def test_execution_plan_and_human_authorization_gate(client_and_session):
    client, session_factory, artifacts_dir = client_and_session
    project_id, input_id = _seed_project_and_input(session_factory)

    plan_resp = client.post(
        f"/api/v1/projects/{project_id}/inputs/{input_id}/execution-plan",
        json={"max_downtime_minutes": 10},
    )
    assert plan_resp.status_code == 200
    plan_body = plan_resp.json()
    assert plan_body["recommended_strategy"] == "logical_replication"
    assert plan_body["requires_explicit_human_approval"] is True

    # Unapproved execution must be blocked with 403
    blocked_resp = client.post(
        f"/api/v1/projects/{project_id}/inputs/{input_id}/execute",
        json={"strategy": "logical_replication", "human_approved": False},
    )
    assert blocked_resp.status_code == 403

    # Explicitly approved execution succeeds and writes audit artifact
    ok_resp = client.post(
        f"/api/v1/projects/{project_id}/inputs/{input_id}/execute",
        json={
            "strategy": "logical_replication",
            "human_approved": True,
            "approved_by": "arpit@computacenter.example",
            "simulate_only": True,
        },
    )
    assert ok_resp.status_code == 200
    ok_body = ok_resp.json()
    assert ok_body["execution_status"] == "completed_simulated"
    assert ok_body["authorized_by"] == "arpit@computacenter.example"
    assert (artifacts_dir / project_id / input_id / "execution_audit.json").exists()