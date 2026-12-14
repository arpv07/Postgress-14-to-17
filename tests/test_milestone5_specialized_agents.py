from pathlib import Path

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
    db_file = tmp_path / "test_m5.db"
    dump_dir = tmp_path / "dumps"
    artifacts_dir = tmp_path / "artifacts"

    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db_file}")
    monkeypatch.setenv("DUMP_STORAGE_DIR", str(dump_dir))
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
        yield client, TestingSessionLocal, tmp_path

    engine.dispose()
    get_settings.cache_clear()


def test_run_specialized_agents_skips_missing_repo_and_flags_dump_limits(client_and_session):
    client, session_factory, _ = client_and_session

    with session_factory() as db:
        project = MigrationProject(
            name="Specialized Agents POC",
            source_version="14",
            target_version="17",
            status="created",
        )
        db.add(project)
        db.commit()
        db.refresh(project)
        project_id = project.id

    sql_dump = (
        "-- PostgreSQL database dump\n"
        "CREATE EXTENSION adminpack;\n"
        "CREATE TABLE public.items (id integer PRIMARY KEY, name text);\n"
    ).encode("utf-8")

    up = client.post(
        f"/api/v1/projects/{project_id}/inputs/upload",
        files={"file": ("items.sql", sql_dump, "application/sql")},
    )
    assert up.status_code == 201
    input_id = up.json()["input_id"]

    disc = client.post(f"/api/v1/projects/{project_id}/inputs/{input_id}/discover")
    assert disc.status_code == 200

    res = client.post(f"/api/v1/projects/{project_id}/inputs/{input_id}/run-agents", json={})
    assert res.status_code == 200
    body = res.json()
    report = body["report"]

    assert report["application_report"]["status"] == "skipped"
    assert report["configuration_report"]["status"] == "partial_dump_only"
    assert report["validation_report"]["validation_mode"] == "static_only_no_sandbox"
    assert report["validation_report"]["runtime_pg17_verified"] is False
    assert all(p["requires_human_review"] and p["proposal_only"] for p in report["sql_proposals"])
    assert Path(body["report_path"]).exists()