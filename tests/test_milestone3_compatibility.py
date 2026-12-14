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
    db_file = tmp_path / "test_m3.db"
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
        yield client, TestingSessionLocal, artifacts_dir

    engine.dispose()
    get_settings.cache_clear()


def test_compatibility_analysis_detects_pg14_to_pg17_issues(client_and_session):
    client, session_factory, artifacts_dir = client_and_session

    with session_factory() as db:
        project = MigrationProject(
            name="PG14-17 Compatibility Project",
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
        "CREATE TABLE public.users (id integer PRIMARY KEY, email text);\n"
        "CREATE VIEW public.io_stats AS "
        "SELECT blk_read_time, blk_write_time FROM pg_stat_statements;\n"
        "CREATE FUNCTION public.wal_check() RETURNS text LANGUAGE sql AS "
        "'SELECT pg_walfile_name(pg_current_wal_lsn());';\n"
    ).encode("utf-8")

    upload_resp = client.post(
        f"/api/v1/projects/{project_id}/inputs/upload",
        files={"file": ("app.sql", sql_dump, "application/sql")},
    )
    assert upload_resp.status_code == 201
    input_id = upload_resp.json()["input_id"]

    disc_resp = client.post(f"/api/v1/projects/{project_id}/inputs/{input_id}/discover")
    assert disc_resp.status_code == 200

    compat_resp = client.post(
        f"/api/v1/projects/{project_id}/inputs/{input_id}/analyze-compatibility"
    )
    assert compat_resp.status_code == 200
    body = compat_resp.json()

    rule_ids = {f["rule_id"] for f in body["findings"]}
    assert "PG17-ADMINPACK-REMOVED" in rule_ids
    assert "PG17-PG-STAT-STATEMENTS-IO-COLS" in rule_ids
    assert "PG17-WALFILE-BOUNDARY" in rule_ids
    assert body["summary"]["total_findings"] >= 3
    assert Path(body["report_path"]).exists()
    assert str(artifacts_dir) in body["report_path"]