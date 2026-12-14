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
    db_file = tmp_path / "test_m7.db"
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
        yield client, TestingSessionLocal

    engine.dispose()
    get_settings.cache_clear()


def test_end_to_end_assess_and_retrieve_json_and_html_reports(client_and_session):
    client, session_factory = client_and_session

    with session_factory() as db:
        project = MigrationProject(
            name="Reporting API POC",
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
        "CREATE TABLE public.accounts (id integer PRIMARY KEY, balance numeric(12, 2));\n"
        "CREATE VIEW public.io_view AS SELECT blk_read_time FROM pg_stat_statements;\n"
    ).encode("utf-8")

    up = client.post(
        f"/api/v1/projects/{project_id}/inputs/upload",
        files={"file": ("accounts.sql", sql_dump, "application/sql")},
    )
    assert up.status_code == 201
    input_id = up.json()["input_id"]

    assess = client.post(
        f"/api/v1/projects/{project_id}/inputs/{input_id}/assess",
        json={},
    )
    assert assess.status_code == 200
    assess_body = assess.json()
    assert Path(assess_body["json_report_path"]).exists()
    assert Path(assess_body["html_report_path"]).exists()

    json_resp = client.get(
        f"/api/v1/projects/{project_id}/inputs/{input_id}/report",
        params={"format": "json"},
    )
    assert json_resp.status_code == 200
    assert json_resp.json()["project_id"] == project_id
    assert json_resp.json()["input_id"] == input_id

    html_resp = client.get(
        f"/api/v1/projects/{project_id}/inputs/{input_id}/report",
        params={"format": "html"},
    )
    assert html_resp.status_code == 200
    assert "text/html" in html_resp.headers["content-type"]
    assert "PostgreSQL 14" in html_resp.text