from __future__ import annotations

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from app.core.config import get_settings
from app.services.table_migration_service import migrate_tables_between_postgres

router = APIRouter(prefix="/tables", tags=["tables"])


class TableMigrateRequest(BaseModel):
    schema_name: str = Field(default="public", min_length=1)
    sync_missing_columns: bool = True


class TableMigrationItem(BaseModel):
    table: str
    action: str
    structure_match: bool
    columns_added: list[str]
    rows_migrated: int


class TableMigrateResponse(BaseModel):
    schema_name: str
    table_count: int
    tables: list[TableMigrationItem]


def _require_url(url: str | None, setting_name: str) -> str:
    if not url or not url.strip():
        raise HTTPException(
            status_code=400,
            detail=f"{setting_name} is not configured in environment or .env.",
        )
    return url.strip()


@router.post("/migrate", response_model=TableMigrateResponse)
def migrate_tables(payload: TableMigrateRequest) -> TableMigrateResponse:
    settings = get_settings()
    source_url = _require_url(settings.source_postgres_url, "SOURCE_POSTGRES_URL")
    target_url = _require_url(settings.target_postgres_url, "TARGET_POSTGRES_URL")

    try:
        result = migrate_tables_between_postgres(
            source_postgres_url=source_url,
            target_postgres_url=target_url,
            schema_name=payload.schema_name,
            sync_missing_columns=payload.sync_missing_columns,
        )
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Failed to migrate tables: {exc}") from exc

    return TableMigrateResponse(**result)