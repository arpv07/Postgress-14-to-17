from datetime import datetime
from enum import Enum
from typing import Any

from pydantic import BaseModel, Field


class InputType(str, Enum):
    LIVE_DATABASE = "live_database"
    DATABASE_DUMP = "database_dump"
    APPLICATION_REPOSITORY = "application_repository"
    CONFIGURATION_FILES = "configuration_files"


class InputStatus(str, Enum):
    REGISTERED = "registered"
    PENDING = "pending"
    PROCESSING = "processing"
    PROCESSED = "processed"
    FAILED = "failed"


class InputCreate(BaseModel):
    input_type: InputType
    display_name: str = Field(..., min_length=1, max_length=255)
    description: str | None = Field(default=None, max_length=2000)
    metadata: dict[str, Any] = Field(default_factory=dict)


class InputRead(BaseModel):
    id: str
    project_id: str
    input_type: str
    display_name: str
    status: str
    description: str | None = None
    metadata_json: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}


class DumpValidationResult(BaseModel):
    is_valid: bool
    detected_format: str  # "custom" | "plain_sql" | "unknown" | "empty"
    declared_extension: str | None = None
    file_size_bytes: int
    sha256: str
    toc_entries_count: int | None = None
    restore_validity_guaranteed: bool
    checks: list[dict[str, Any]] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    errors: list[str] = Field(default_factory=list)
    limitations_note: str


class DumpUploadResponse(BaseModel):
    job_id: str
    input_id: str
    project_id: str
    status: str
    stored_filename: str
    validation: DumpValidationResult
    input_record: InputRead