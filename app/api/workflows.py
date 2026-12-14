from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.models.input_source import InputSource
from app.models.orchestration import MigrationWorkflow, WorkflowTask
from app.models.project import MigrationProject
from app.orchestrator.workflow import WorkflowOrchestrator


router = APIRouter(
    prefix="/projects/{project_id}/workflows",
    tags=["Workflows"],
)


class StartWorkflowRequest(BaseModel):
    input_id: str
    auto_run: bool = True


class ApprovalDecisionRequest(BaseModel):
    approved: bool
    reviewer_note: str | None = None


class TaskSummary(BaseModel):
    task_key: str
    agent_name: str
    skill_name: str
    wave: int
    depends_on: list[str]
    status: str
    retry_count: int
    requires_human_approval: bool
    approval_status: str
    error_message: str | None = None
    output: dict[str, Any]


class WorkflowStatusResponse(BaseModel):
    workflow_id: str
    project_id: str
    input_id: str
    status: str
    current_wave: int
    checkpoint: dict[str, Any]
    last_error: str | None = None
    tasks: list[TaskSummary]


def _serialize_workflow(db: Session, workflow: MigrationWorkflow) -> WorkflowStatusResponse:
    stmt = (
        select(WorkflowTask)
        .where(WorkflowTask.workflow_id == workflow.id)
        .order_by(WorkflowTask.wave.asc(), WorkflowTask.created_at.asc())
    )
    tasks = list(db.scalars(stmt).all())
    return WorkflowStatusResponse(
        workflow_id=workflow.id,
        project_id=workflow.project_id,
        input_id=workflow.input_id,
        status=workflow.status,
        current_wave=workflow.current_wave,
        checkpoint=workflow.checkpoint_json or {},
        last_error=workflow.last_error,
        tasks=[
            TaskSummary(
                task_key=t.task_key,
                agent_name=t.agent_name,
                skill_name=t.skill_name,
                wave=t.wave,
                depends_on=list(t.depends_on_json or []),
                status=t.status,
                retry_count=t.retry_count,
                requires_human_approval=t.requires_human_approval,
                approval_status=t.approval_status,
                error_message=t.error_message,
                output=t.output_json or {},
            )
            for t in tasks
        ],
    )


@router.post("", response_model=WorkflowStatusResponse, status_code=status.HTTP_201_CREATED)
def start_workflow(
    project_id: str,
    payload: StartWorkflowRequest,
    db: Session = Depends(get_db),
) -> WorkflowStatusResponse:
    project = db.get(MigrationProject, project_id)
    if project is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Migration project not found.")

    input_source = db.scalar(
        select(InputSource).where(
            InputSource.id == payload.input_id,
            InputSource.project_id == project_id,
        )
    )
    if input_source is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Input source not found in project.")

    orchestrator = WorkflowOrchestrator()
    workflow = orchestrator.create_workflow(db, project, input_source)
    if payload.auto_run:
        workflow = orchestrator.run_until_blocked_or_complete(db, workflow.id)

    return _serialize_workflow(db, workflow)


@router.get("/{workflow_id}", response_model=WorkflowStatusResponse)
def get_workflow(
    project_id: str,
    workflow_id: str,
    db: Session = Depends(get_db),
) -> WorkflowStatusResponse:
    workflow = db.scalar(
        select(MigrationWorkflow).where(
            MigrationWorkflow.id == workflow_id,
            MigrationWorkflow.project_id == project_id,
        )
    )
    if workflow is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Workflow not found.")
    return _serialize_workflow(db, workflow)


@router.post("/{workflow_id}/resume", response_model=WorkflowStatusResponse)
def resume_workflow(
    project_id: str,
    workflow_id: str,
    db: Session = Depends(get_db),
) -> WorkflowStatusResponse:
    workflow = db.scalar(
        select(MigrationWorkflow).where(
            MigrationWorkflow.id == workflow_id,
            MigrationWorkflow.project_id == project_id,
        )
    )
    if workflow is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Workflow not found.")

    orchestrator = WorkflowOrchestrator()
    updated = orchestrator.run_until_blocked_or_complete(db, workflow.id, recover_on_start=True)
    return _serialize_workflow(db, updated)


@router.post("/{workflow_id}/tasks/{task_key}/approval", response_model=WorkflowStatusResponse)
def decide_task_approval(
    project_id: str,
    workflow_id: str,
    task_key: str,
    payload: ApprovalDecisionRequest,
    db: Session = Depends(get_db),
) -> WorkflowStatusResponse:
    workflow = db.scalar(
        select(MigrationWorkflow).where(
            MigrationWorkflow.id == workflow_id,
            MigrationWorkflow.project_id == project_id,
        )
    )
    if workflow is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Workflow not found.")

    orchestrator = WorkflowOrchestrator()
    try:
        updated = orchestrator.resolve_human_approval(
            db,
            workflow.id,
            task_key,
            approved=payload.approved,
            reviewer_note=payload.reviewer_note,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    return _serialize_workflow(db, updated)