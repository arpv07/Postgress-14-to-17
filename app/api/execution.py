from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.models.execution import (
    ExecutionPlanRequest,
    ExecutionPlanResponse,
    ExecutionRunRequest,
    ExecutionRunResponse,
)
from app.models.input_source import InputSource
from app.models.project import MigrationProject
from app.services.execution_service import (
    ExecutionAuthorizationError,
    ExecutionService,
)
from app.services.input_service import InputService


router = APIRouter(
    prefix="/projects/{project_id}/inputs/{input_id}",
    tags=["Controlled Execution"],
)


def _get_project_and_input(
    db: Session,
    project_id: str,
    input_id: str,
) -> tuple[MigrationProject, InputSource]:
    project = db.get(MigrationProject, project_id)
    if project is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Migration project not found.",
        )

    input_source = InputService.get_input(db, project_id, input_id)
    if input_source is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Input source not found in this project.",
        )

    return project, input_source


@router.post(
    "/execution-plan",
    response_model=ExecutionPlanResponse,
    status_code=status.HTTP_200_OK,
)
def create_execution_plan(
    project_id: str,
    input_id: str,
    payload: ExecutionPlanRequest | None = None,
    db: Session = Depends(get_db),
) -> ExecutionPlanResponse:
    """Recommend and build a non-mutating migration execution plan."""
    project, input_source = _get_project_and_input(db, project_id, input_id)
    req = payload if payload is not None else ExecutionPlanRequest()
    return ExecutionService.build_execution_plan(project, input_source, req)


@router.post(
    "/execute",
    response_model=ExecutionRunResponse,
    status_code=status.HTTP_200_OK,
)
def run_controlled_execution(
    project_id: str,
    input_id: str,
    payload: ExecutionRunRequest,
    db: Session = Depends(get_db),
) -> ExecutionRunResponse:
    """
    Execute a controlled migration action only after explicit human approval
    is provided. Blocks unapproved requests with 403 Forbidden.
    """
    project, input_source = _get_project_and_input(db, project_id, input_id)
    try:
        return ExecutionService.execute_controlled(db, project, input_source, payload)
    except ExecutionAuthorizationError as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=str(exc),
        ) from exc