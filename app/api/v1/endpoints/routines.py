from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from app.core.config import get_settings
from app.services.routine_migration_service import (
    apply_routine_ddl_to_postgres,
    extract_routines_from_postgres,
)

router = APIRouter(prefix="/routines", tags=["routines"])


class RoutineItem(BaseModel):
    schema_name: str
    routine_name: str
    routine_kind: str
    identity_args: str
    ddl_sql: str


class RoutineExtractResponse(BaseModel):
    schema_name: str
    count: int
    routines: list[RoutineItem]


class RoutineApplyRequest(BaseModel):
    ddl_statements: list[str] = Field(..., min_length=1)
    approved: bool = False


class RoutineApplyResponse(BaseModel):
    applied_count: int
    status: str


def _require_url(url: str | None, setting_name: str) -> str:
    if not url or not url.strip():
        raise HTTPException(
            status_code=400,
            detail=f"{setting_name} is not configured in environment or .env.",
        )
    return url.strip()


@router.get("/extract", response_model=RoutineExtractResponse)
def extract_routines(schema_name: str = Query(default="public", min_length=1)):
    """Extract functions and stored procedures from the source PostgreSQL database."""
    settings = get_settings()
    source_url = _require_url(settings.source_postgres_url, "SOURCE_POSTGRES_URL")

    try:
        extracted = extract_routines_from_postgres(source_url, schema_name=schema_name)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Failed to extract routines: {exc}") from exc

    items = [
        RoutineItem(
            schema_name=r.schema_name,
            routine_name=r.routine_name,
            routine_kind=r.routine_kind,
            identity_args=r.identity_args,
            ddl_sql=r.ddl_sql,
        )
        for r in extracted
    ]
    return RoutineExtractResponse(schema_name=schema_name, count=len(items), routines=items)


@router.post("/apply", response_model=RoutineApplyResponse)
def apply_routines(payload: RoutineApplyRequest):
    """Apply human-approved routine DDL statements to the target PostgreSQL database."""
    if not payload.approved:
        raise HTTPException(
            status_code=403,
            detail="Human approval is required before applying DDL (set approved=true).",
        )

    settings = get_settings()
    target_url = _require_url(settings.target_postgres_url, "TARGET_POSTGRES_URL")

    try:
        result = apply_routine_ddl_to_postgres(
            target_postgres_url=target_url,
            ddl_statements=payload.ddl_statements,
            approved=True,
        )
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Failed to apply routine DDL: {exc}") from exc

    return RoutineApplyResponse(
        applied_count=result["applied_count"],
        status=result["status"],
    )