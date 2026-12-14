from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from typing import Any

from pydantic import BaseModel, Field


class MigrationStrategy(str, Enum):
    PG_UPGRADE = "pg_upgrade"
    PG_DUMP_RESTORE = "pg_dump_restore"
    LOGICAL_REPLICATION = "logical_replication"
    CLOUD_MIGRATION_SERVICE = "cloud_migration_service"


class ExecutionPlanRequest(BaseModel):
    strategy: MigrationStrategy | None = None
    max_downtime_minutes: int | None = Field(default=None, ge=0)
    target_is_cloud: bool = False
    dry_run_only: bool = True


class ExecutionPlanResponse(BaseModel):
    project_id: str
    input_id: str
    source_version: str
    target_version: str
    recommended_strategy: MigrationStrategy
    selected_strategy: MigrationStrategy
    selection_rationale: str
    steps: list[str] = Field(default_factory=list)
    prechecks: list[str] = Field(default_factory=list)
    caveats: list[str] = Field(default_factory=list)
    requires_explicit_human_approval: bool = True


class ExecutionRunRequest(BaseModel):
    strategy: MigrationStrategy | None = None
    human_approved: bool = False
    approved_by: str | None = None
    approval_notes: str | None = None
    simulate_only: bool = True


class ExecutionRunResponse(BaseModel):
    project_id: str
    input_id: str
    strategy: MigrationStrategy
    execution_status: str  # blocked_missing_approval | completed_simulated | authorized_recorded
    authorized_by: str | None = None
    executed_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    details: dict[str, Any] = Field(default_factory=dict)