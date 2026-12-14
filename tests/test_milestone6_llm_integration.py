import json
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
from app.services.llm_service import LLMService


@pytest.fixture()
def client_and_session(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    db_file = tmp_path / "test_m6.db"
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


class _FakeProvider:
    name = "fake_provider"
    model = "fake-model-v1"

    def __init__(self, raw_response: str) -> None:
        self._raw = raw_response

    def generate_json(self, system_prompt: str, user_prompt: str) -> str:
        return self._raw


def test_llm_service_validates_structured_output_and_falls_back_on_malformed_json(client_and_session):
    client, session_factory = client_and_session

    with session_factory() as db:
        project = MigrationProject(
            name="LLM POC",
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
        "CREATE TABLE public.orders (id integer PRIMARY KEY);\n"
    ).encode("utf-8")

    up = client.post(
        f"/api/v1/projects/{project_id}/inputs/upload",
        files={"file": ("orders.sql", sql_dump, "application/sql")},
    )
    input_id = up.json()["input_id"]
    disc = client.post(f"/api/v1/projects/{project_id}/inputs/{input_id}/discover")
    assert disc.status_code == 200

    from app.services.compatibility_service import CompatibilityService
    from app.services.ir_service import IRService

    ir = IRService.load_ir(Path(disc.json()["artifact_path"]))
    compat, _ = CompatibilityService.analyze_and_save(ir)

    valid_json = json.dumps(
        {
            "overall_guidance": "Review adminpack removal before upgrading.",
            "items": [
                {
                    "object_name": "adminpack",
                    "rule_id": "PG17-ADMINPACK-REMOVED",
                    "explanation": "Removed in PG 17.",
                    "suggested_sql_idea": "-- Replace adminpack calls",
                    "migration_recommendation": "Audit scripts using adminpack.",
                    "proposal_only": False,
                    "requires_human_review": False,
                }
            ],
        }
    )
    res_ok = LLMService.generate_advisory(compat, use_llm=True, provider=_FakeProvider(valid_json))
    assert res_ok.validation_passed is True
    assert res_ok.llm_invoked is True
    # Enforced safety invariants
    assert res_ok.items[0].proposal_only is True
    assert res_ok.items[0].requires_human_review is True

    # Malformed output falls back safely
    res_bad = LLMService.generate_advisory(compat, use_llm=True, provider=_FakeProvider("not-json"))
    assert res_bad.llm_invoked is True
    assert res_bad.validation_passed is False
    assert res_bad.fallback_reason is not None

    with patch("app.services.llm_service.get_settings", return_value=get_settings()):
        api_res = client.post(
            f"/api/v1/projects/{project_id}/inputs/{input_id}/llm-advisory",
            json={"use_llm": False},
        )
    assert api_res.status_code == 200
    assert api_res.json()["advisory"]["llm_invoked"] is False 