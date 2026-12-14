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
    db_file = tmp_path / "test_m2.db"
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


def test_discovery_extracts_objects_into_ir(client_and_session):
    client, session_factory, artifacts_dir = client_and_session

    with session_factory() as db:
        project = MigrationProject(
            name="Discovery Test Project",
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
        "-- Dumped from database version 14.12\n"
        "CREATE SCHEMA sales;\n"
        "CREATE EXTENSION IF NOT EXISTS pg_trgm SCHEMA sales VERSION '1.6';\n"
        "CREATE TABLE sales.customers (\n"
        "  id integer NOT NULL,\n"
        "  email text NOT NULL,\n"
        "  CONSTRAINT pk_customers PRIMARY KEY (id)\n"
        ");\n"
        "CREATE INDEX idx_customers_email ON sales.customers USING btree (email);\n"
        "CREATE VIEW sales.active_customers AS SELECT id, email FROM sales.customers;\n"
        "CREATE FUNCTION sales.touch_updated() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN RETURN NEW; END; $$;\n"
        "CREATE TRIGGER trg_customers_touch AFTER INSERT ON sales.customers FOR EACH ROW EXECUTE FUNCTION sales.touch_updated();\n"
    ).encode("utf-8")

    upload_resp = client.post(
        f"/api/v1/projects/{project_id}/inputs/upload",
        files={"file": ("sales.sql", sql_dump, "application/sql")},
    )
    assert upload_resp.status_code == 201
    input_id = upload_resp.json()["input_id"]

    disc_resp = client.post(f"/api/v1/projects/{project_id}/inputs/{input_id}/discover")
    assert disc_resp.status_code == 200
    body = disc_resp.json()

    assert body["ir_version"] == "1.0.0"
    assert body["counts"]["tables"] == 1
    assert body["counts"]["views"] == 1
    assert body["counts"]["routines"] == 1
    assert body["counts"]["triggers"] == 1
    assert body["counts"]["extensions"] == 1
    assert "sales" in body["ir"]["schemas"]
    assert len(body["unknowns_and_limitations"]) >= 1
    assert Path(body["artifact_path"]).exists()
    assert str(artifacts_dir) in body["artifact_path"]