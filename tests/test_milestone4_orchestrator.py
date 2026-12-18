from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import get_settings
from app.core.database import Base, get_db
from app.main import create_app
from app.models.input_source import InputSource
from app.models.orchestration import MigrationWorkflow, WorkflowTask
from app.models.project import MigrationProject
from app.orchestrator.recovery import TransientTaskError
from app.orchestrator.workflow import WorkflowOrchestrator, _default_executors


@pytest.fixture()
def env_and_session(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    db_file = tmp_path / "test_m4.db"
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
        yield client, TestingSessionLocal

    engine.dispose()
    get_settings.cache_clear()


def _seed_project_and_input(session_factory) -> tuple[str, str]:
    with session_factory() as db:
        project = MigrationProject(
            name="Orchestrator POC",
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
            metadata_json={},
        )
        db.add(inp)
        db.commit()
        db.refresh(project)
        db.refresh(inp)
        return project.id, inp.id


def test_workflow_pauses_at_human_gate_and_completes_after_approval(env_and_session):
    client, session_factory = env_and_session
    project_id, input_id = _seed_project_and_input(session_factory)

    create_resp = client.post(
        f"/api/v1/projects/{project_id}/workflows",
        json={"input_id": input_id, "auto_run": True},
    )
    assert create_resp.status_code == 201
    wf = create_resp.json()
    assert wf["status"] == "waiting_human_approval"
    workflow_id = wf["workflow_id"]

    tasks_by_key = {t["task_key"]: t for t in wf["tasks"]}
    assert tasks_by_key["validate_and_discover"]["status"] == "completed"
    assert tasks_by_key["compatibility_analysis"]["status"] == "completed"
    assert tasks_by_key["remediation_proposals"]["status"] == "completed"
    assert tasks_by_key["validation_and_gate"]["status"] == "waiting_human_approval"
    assert tasks_by_key["readiness_report"]["status"] == "pending"

    approve_resp = client.post(
        f"/api/v1/projects/{project_id}/workflows/{workflow_id}/tasks/validation_and_gate/approval",
        json={"approved": True, "reviewer_note": "Approved for POC readiness"},
    )
    assert approve_resp.status_code == 200
    final_wf = approve_resp.json()
    assert final_wf["status"] == "completed", final_wf["last_error"]
    final_tasks = {t["task_key"]: t for t in final_wf["tasks"]}
    assert final_tasks["validation_and_gate"]["status"] == "completed"
    assert final_tasks["readiness_report"]["status"] == "completed"
    report_output = final_tasks["readiness_report"]["output"]
    assert report_output["report_status"] == "generated"
    assert Path(report_output["json_report_path"]).exists()
    assert Path(report_output["html_report_path"]).exists()
    assert report_output["report"]["execution_summary"]["workflow_id"] == workflow_id

    json_report = client.get(
        f"/api/v1/projects/{project_id}/inputs/{input_id}/report",
        params={"format": "json"},
    )
    assert json_report.status_code == 200
    assert json_report.json()["execution_summary"]["workflow_id"] == workflow_id

    html_report = client.get(
        f"/api/v1/projects/{project_id}/inputs/{input_id}/report",
        params={"format": "html"},
    )
    assert html_report.status_code == 200
    assert "Migration execution" in html_report.text


def test_transient_retry_and_restart_recovery_preserves_completed_tasks(env_and_session):
    _, session_factory = env_and_session
    project_id, input_id = _seed_project_and_input(session_factory)

    attempts = {"compatibility_analysis": 0}
    executors = _default_executors()
    orig_compat = executors["compatibility_analysis"]

    def flaky_compat(task, ctx):
        attempts["compatibility_analysis"] += 1
        if attempts["compatibility_analysis"] == 1:
            raise TransientTaskError("Temporary timeout")
        return orig_compat(task, ctx)

    executors["compatibility_analysis"] = flaky_compat

    with session_factory() as db:
        project = db.get(MigrationProject, project_id)
        inp = db.get(InputSource, input_id)
        orch = WorkflowOrchestrator(executors=executors)
        wf = orch.create_workflow(db, project, inp)
        wf = orch.run_until_blocked_or_complete(db, wf.id)
        assert wf.status == "waiting_human_approval"

        # Simulate interrupted 'running' task before process restart
        report_task = db.scalar(
            select(WorkflowTask).where(
                WorkflowTask.workflow_id == wf.id,
                WorkflowTask.task_key == "validation_and_gate",
            )
        )
        assert report_task is not None
        report_task.status = "running"
        db.commit()

        # Approve gate and recover after restart
        resumed = orch.resolve_human_approval(db, wf.id, "validation_and_gate", approved=True)
        assert resumed.status == "completed", resumed.last_error
        assert attempts["compatibility_analysis"] == 2
        assert "validate_and_discover" in (resumed.checkpoint_json or {}).get("completed_tasks", [])