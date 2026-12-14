from __future__ import annotations

from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.agents.discovery import DiscoveryError
from app.core.database import get_db
from app.models.input_source import InputSource
from app.models.project import MigrationProject
from app.services.input_service import InputService
from app.services.reporting_service import ReportingService


router = APIRouter(
    prefix="/projects/{project_id}/inputs/{input_id}",
    tags=["Assessment & Reports"],
)


class AssessRequest(BaseModel):
    repo_path: str | None = None


class AssessResponse(BaseModel):
    project_id: str
    input_id: str
    readiness_status: str
    json_report_path: str
    html_report_path: str
    report: dict[str, Any]


def _load_project_and_input(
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


@router.post("/assess", response_model=AssessResponse, status_code=status.HTTP_200_OK)
def run_assessment(
    project_id: str,
    input_id: str,
    payload: AssessRequest | None = None,
    db: Session = Depends(get_db),
) -> AssessResponse:
    """
    Run end-to-end discovery, compatibility analysis, and specialized agent
    reporting on a dump input and persist JSON + HTML reports.
    """
    project, input_source = _load_project_and_input(db, project_id, input_id)
    repo_path = payload.repo_path if payload is not None else None

    try:
        report, json_path, html_path = ReportingService.run_full_assessment(
            db=db,
            project=project,
            input_source=input_source,
            repo_path=repo_path,
            version_tag="v1",
        )
    except (ValueError, DiscoveryError) as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
        ) from exc

    return AssessResponse(
        project_id=project_id,
        input_id=input_id,
        readiness_status=report.readiness_status,
        json_report_path=str(json_path),
        html_report_path=str(html_path),
        report=report.model_dump(mode="json"),
    )


@router.get("/report")
def get_report(
    project_id: str,
    input_id: str,
    output_format: Literal["json", "html"] = Query(default="json", alias="format"),
    db: Session = Depends(get_db),
):
    """Retrieve the generated migration assessment report in JSON or HTML format."""
    _, input_source = _load_project_and_input(db, project_id, input_id)
    meta = input_source.metadata_json or {}
    json_path_default, html_path_default = ReportingService.report_paths(project_id, input_id, "v1")

    if output_format == "html":
        html_path = Path(meta.get("assessment_html_path") or html_path_default)
        if not html_path.exists():
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="HTML report not yet generated. Run /assess first.",
            )
        return HTMLResponse(content=html_path.read_text(encoding="utf-8"), status_code=status.HTTP_200_OK)

    json_path = Path(meta.get("assessment_json_path") or json_path_default)
    if not json_path.exists():
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="JSON report not yet generated. Run /assess first.",
        )
    return JSONResponse(content=ReportingService.load_saved_json_report(json_path), status_code=status.HTTP_200_OK)