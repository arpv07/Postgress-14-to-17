from pathlib import Path
from typing import Any

from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    HTTPException,
    Query,
    UploadFile,
    status,
)
from pydantic import BaseModel
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.agents.discovery import DiscoveryAgent, DiscoveryError
from app.core.database import get_db
from app.models.project import MigrationProject
from app.schemas.input_source import DumpUploadResponse, InputCreate, InputRead
from app.services.compatibility_service import CompatibilityService
from app.services.dump_service import DumpUploadError
from app.services.input_service import InputService
from app.services.ir_service import IRService


router = APIRouter(
    prefix="/projects/{project_id}/inputs",
    tags=["Project Inputs"],
)


class DiscoveryResponse(BaseModel):
    project_id: str
    input_id: str
    ir_version: str
    artifact_path: str
    counts: dict[str, int]
    unknowns_and_limitations: list[str]
    ir: dict[str, Any]


class CompatibilityAnalysisResponse(BaseModel):
    project_id: str
    input_id: str
    report_version: str
    report_path: str
    summary: dict[str, Any]
    findings: list[dict[str, Any]]
    assumptions_and_limitations: list[str]

class RunAgentsRequest(BaseModel):
    repo_path: str | None = None


class RunAgentsResponse(BaseModel):
    project_id: str
    input_id: str
    report_path: str
    readiness_status: str
    report: dict[str, Any]

class LlmAdvisoryRequest(BaseModel):
    use_llm: bool = True


class LlmAdvisoryResponse(BaseModel):
    project_id: str
    input_id: str
    report_path: str
    advisory: dict[str, Any]

def verify_project_exists(db: Session, project_id: str) -> MigrationProject:
    project = db.get(MigrationProject, project_id)

    if project is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Migration project not found.",
        )

    return project

@router.post(
    "/{input_id}/run-agents",
    response_model=RunAgentsResponse,
    status_code=status.HTTP_200_OK,
)
def run_specialized_agents(
    project_id: str,
    input_id: str,
    payload: RunAgentsRequest | None = None,
    db: Session = Depends(get_db),
) -> RunAgentsResponse:
    """
    Execute SQL proposal, extension, application, configuration, validation,
    and consolidated reporting agents on discovered IR + compatibility results.
    """
    verify_project_exists(db, project_id)
    input_source = InputService.get_input(db, project_id, input_id)
    if input_source is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Input source not found in this project.",
        )

    meta = input_source.metadata_json or {}
    ir_path_raw = meta.get("ir_artifact_path")
    if not ir_path_raw or not Path(ir_path_raw).exists():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Normalized IR artifact not found. Run discovery first.",
        )

    ir = IRService.load_ir(Path(ir_path_raw))
    compat_report, _ = CompatibilityService.analyze_and_save(ir, version_tag="v1")

    from app.agents.specialized import (
        ApplicationCodeMigrationAgent,
        ConfigurationMigrationAgent,
        ExtensionCompatibilityAgent,
        ReportingAgent,
        SqlMigrationAgent,
        ValidationAgent,
    )

    proposals = SqlMigrationAgent.propose_for_report(ir, compat_report)
    ext_findings = ExtensionCompatibilityAgent.evaluate(ir)
    app_report = ApplicationCodeMigrationAgent.analyze(payload.repo_path if payload else None)
    config_report = ConfigurationMigrationAgent.evaluate(ir)
    validation_report = ValidationAgent.validate(ir, compat_report, proposals)
    consolidated = ReportingAgent.build_report(
        ir=ir,
        compat_report=compat_report,
        proposals=proposals,
        extension_findings=ext_findings,
        app_report=app_report,
        config_report=config_report,
        validation_report=validation_report,
    )

    import json

    out_path = (
        Path(ir_path_raw).parent / "consolidated_report_v1.json"
    )
    out_path.write_text(
        json.dumps(consolidated.model_dump(mode="json"), indent=2),
        encoding="utf-8",
    )

    updated_meta = dict(meta)
    updated_meta["consolidated_report_path"] = str(out_path)
    updated_meta["readiness_status"] = consolidated.readiness_status
    input_source.metadata_json = updated_meta
    try:
        db.commit()
    except SQLAlchemyError:
        db.rollback()

    return RunAgentsResponse(
        project_id=project_id,
        input_id=input_id,
        report_path=str(out_path),
        readiness_status=consolidated.readiness_status,
        report=consolidated.model_dump(mode="json"),
    )



@router.post(
    "",
    response_model=InputRead,
    status_code=status.HTTP_201_CREATED,
)
def create_input(
    project_id: str,
    payload: InputCreate,
    db: Session = Depends(get_db),
) -> InputRead:

    verify_project_exists(db, project_id)

    try:
        return InputService.create_input(db, project_id, payload)

    except SQLAlchemyError as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Unable to register input source.",
        ) from exc


@router.post(
    "/upload",
    response_model=DumpUploadResponse,
    status_code=status.HTTP_201_CREATED,
)
async def upload_database_dump(
    project_id: str,
    file: UploadFile = File(...),
    display_name: str | None = Form(default=None),
    description: str | None = Form(default=None),
    db: Session = Depends(get_db),
) -> DumpUploadResponse:
    """
    Upload a PostgreSQL custom (.dump) or plain SQL (.sql) dump file,
    inspect its content/integrity safely, and record intake status.
    """
    verify_project_exists(db, project_id)

    if not file.filename:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="A non-empty filename is required.",
        )

    try:
        return await InputService.create_dump_upload(
            db=db,
            project_id=project_id,
            upload=file,
            display_name=display_name,
            description=description,
        )
    except DumpUploadError as exc:
        raise HTTPException(
            status_code=exc.status_code,
            detail=exc.message,
        ) from exc
    except SQLAlchemyError as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Unable to persist uploaded dump metadata.",
        ) from exc


@router.post(
    "/{input_id}/discover",
    response_model=DiscoveryResponse,
    status_code=status.HTTP_200_OK,
)
def discover_input_objects(
    project_id: str,
    input_id: str,
    db: Session = Depends(get_db),
) -> DiscoveryResponse:
    """
    Extract database objects from a stored dump input into a normalized IR artifact.
    """
    project = verify_project_exists(db, project_id)
    input_source = InputService.get_input(db, project_id, input_id)

    if input_source is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Input source not found in this project.",
        )

    meta = input_source.metadata_json or {}
    stored_path_raw = meta.get("stored_path")
    validation_meta = meta.get("validation") or {}
    detected_format = validation_meta.get("detected_format")

    if not stored_path_raw or not detected_format:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Input source does not have a validated stored dump file ready for discovery.",
        )

    try:
        ir = DiscoveryAgent.run_on_dump_file(
            dump_path=Path(stored_path_raw),
            detected_format=detected_format,
            project_id=project_id,
            input_id=input_id,
            job_id=meta.get("job_id"),
            source_version=project.source_version,
            target_version=project.target_version,
        )
        artifact_file = IRService.save_ir(ir, version_tag="v1")
    except DiscoveryError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
        ) from exc

    updated_meta = dict(meta)
    updated_meta["ir_artifact_path"] = str(artifact_file)
    updated_meta["ir_version"] = ir.ir_version
    updated_meta["ir_counts"] = ir.object_counts()
    input_source.metadata_json = updated_meta
    try:
        db.commit()
    except SQLAlchemyError:
        db.rollback()

    return DiscoveryResponse(
        project_id=project_id,
        input_id=input_id,
        ir_version=ir.ir_version,
        artifact_path=str(artifact_file),
        counts=ir.object_counts(),
        unknowns_and_limitations=ir.unknowns_and_limitations,
        ir=ir.model_dump(mode="json"),
    )


@router.post(
    "/{input_id}/analyze-compatibility",
    response_model=CompatibilityAnalysisResponse,
    status_code=status.HTTP_200_OK,
)
def analyze_input_compatibility(
    project_id: str,
    input_id: str,
    db: Session = Depends(get_db),
) -> CompatibilityAnalysisResponse:
    """
    Run deterministic PostgreSQL 14-to-17 compatibility analysis on the input's IR artifact.
    """
    verify_project_exists(db, project_id)
    input_source = InputService.get_input(db, project_id, input_id)

    if input_source is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Input source not found in this project.",
        )

    meta = input_source.metadata_json or {}
    ir_path_raw = meta.get("ir_artifact_path")
    if not ir_path_raw or not Path(ir_path_raw).exists():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Normalized IR artifact not found. Run discovery before compatibility analysis.",
        )

    ir = IRService.load_ir(Path(ir_path_raw))
    report, report_file = CompatibilityService.analyze_and_save(ir, version_tag="v1")

    updated_meta = dict(meta)
    updated_meta["compatibility_report_path"] = str(report_file)
    updated_meta["compatibility_summary"] = report.summary.model_dump()
    input_source.metadata_json = updated_meta
    try:
        db.commit()
    except SQLAlchemyError:
        db.rollback()

    return CompatibilityAnalysisResponse(
        project_id=project_id,
        input_id=input_id,
        report_version=report.report_version,
        report_path=str(report_file),
        summary=report.summary.model_dump(),
        findings=[f.model_dump(mode="json") for f in report.findings],
        assumptions_and_limitations=report.assumptions_and_limitations,
    )


@router.get("", response_model=list[InputRead])
def list_inputs(
    project_id: str,
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=100),
    db: Session = Depends(get_db),
) -> list[InputRead]:

    verify_project_exists(db, project_id)

    return InputService.list_inputs(
        db, project_id, offset, limit
    )


@router.get("/{input_id}", response_model=InputRead)
def get_input(
    project_id: str,
    input_id: str,
    db: Session = Depends(get_db),
) -> InputRead:

    verify_project_exists(db, project_id)

    input_source = InputService.get_input(
        db, project_id, input_id
    )

    if input_source is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Input source not found in this project.",
        )

    return input_source

@router.post(
    "/{input_id}/llm-advisory",
    response_model=LlmAdvisoryResponse,
    status_code=status.HTTP_200_OK,
)
def generate_llm_advisory(
    project_id: str,
    input_id: str,
    payload: LlmAdvisoryRequest | None = None,
    db: Session = Depends(get_db),
) -> LlmAdvisoryResponse:
    """
    Generate structured, review-only LLM migration guidance on top of
    deterministic compatibility analysis, falling back safely if unconfigured
    or invalid.
    """
    verify_project_exists(db, project_id)
    input_source = InputService.get_input(db, project_id, input_id)
    if input_source is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Input source not found in this project.",
        )

    meta = input_source.metadata_json or {}
    ir_path_raw = meta.get("ir_artifact_path")
    if not ir_path_raw or not Path(ir_path_raw).exists():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Normalized IR artifact not found. Run discovery first.",
        )

    ir = IRService.load_ir(Path(ir_path_raw))
    compat_report, _ = CompatibilityService.analyze_and_save(ir, version_tag="v1")

    from app.services.llm_service import LLMService

    use_llm = payload.use_llm if payload is not None else True
    advisory = LLMService.generate_advisory(compat_report, use_llm=use_llm)

    import json

    out_path = Path(ir_path_raw).parent / "llm_advisory_v1.json"
    out_path.write_text(
        json.dumps(advisory.model_dump(mode="json"), indent=2),
        encoding="utf-8",
    )

    updated_meta = dict(meta)
    updated_meta["llm_advisory_path"] = str(out_path)
    input_source.metadata_json = updated_meta
    try:
        db.commit()
    except SQLAlchemyError:
        db.rollback()

    return LlmAdvisoryResponse(
        project_id=project_id,
        input_id=input_id,
        report_path=str(out_path),
        advisory=advisory.model_dump(mode="json"),
    )