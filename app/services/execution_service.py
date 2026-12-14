from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.adapters import (
    CloudMigrationServiceAdapter,
    LogicalReplicationAdapter,
    MigrationExecutionAdapter,
    PgDumpRestoreAdapter,
    PgUpgradeAdapter,
)
from app.core.config import get_settings
from app.models.execution import (
    ExecutionPlanRequest,
    ExecutionPlanResponse,
    ExecutionRunRequest,
    ExecutionRunResponse,
    MigrationStrategy,
)
from app.models.input_source import InputSource
from app.models.project import MigrationProject


class ExecutionAuthorizationError(PermissionError):
    """Raised when execution is attempted without explicit human approval."""


class ExecutionService:
    """Recommends migration strategies and enforces human approval before execution."""

    ADAPTERS: dict[MigrationStrategy, MigrationExecutionAdapter] = {
        MigrationStrategy.PG_UPGRADE: PgUpgradeAdapter(),
        MigrationStrategy.PG_DUMP_RESTORE: PgDumpRestoreAdapter(),
        MigrationStrategy.LOGICAL_REPLICATION: LogicalReplicationAdapter(),
        MigrationStrategy.CLOUD_MIGRATION_SERVICE: CloudMigrationServiceAdapter(),
    }

    @staticmethod
    def _safe_segment(value: str) -> str:
        return re.sub(r"[^A-Za-z0-9_-]", "_", value)

    @classmethod
    def recommend_strategy(
        cls,
        *,
        max_downtime_minutes: int | None = None,
        target_is_cloud: bool = False,
        file_size_bytes: int = 0,
    ) -> tuple[MigrationStrategy, str]:
        if target_is_cloud:
            return (
                MigrationStrategy.CLOUD_MIGRATION_SERVICE,
                "Target is a managed cloud environment; cloud migration service workflow is recommended for evaluation.",
            )
        if max_downtime_minutes is not None and max_downtime_minutes <= 15:
            return (
                MigrationStrategy.LOGICAL_REPLICATION,
                "Low downtime window requested (<= 15 minutes); logical replication with controlled cutover is recommended.",
            )
        if file_size_bytes >= 100 * 1024 * 1024:
            return (
                MigrationStrategy.PG_UPGRADE,
                "Larger dump/dataset size with flexible maintenance window; pg_upgrade is recommended to avoid full dump/reload.",
            )
        return (
            MigrationStrategy.PG_DUMP_RESTORE,
            "Standard POC/moderate dataset with acceptable maintenance window; pg_dump and pg_restore is recommended.",
        )

    @classmethod
    def build_execution_plan(
        cls,
        project: MigrationProject,
        input_source: InputSource,
        req: ExecutionPlanRequest,
    ) -> ExecutionPlanResponse:
        meta = input_source.metadata_json or {}
        validation_meta = meta.get("validation") or {}
        file_size = int(validation_meta.get("file_size_bytes") or 0)

        recommended, rationale = cls.recommend_strategy(
            max_downtime_minutes=req.max_downtime_minutes,
            target_is_cloud=req.target_is_cloud,
            file_size_bytes=file_size,
        )
        selected = req.strategy or recommended
        adapter = cls.ADAPTERS[selected]
        plan_data = adapter.build_plan(
            project_id=project.id,
            input_id=input_source.id,
            source_version=project.source_version,
            target_version=project.target_version,
            context=meta,
        )

        return ExecutionPlanResponse(
            project_id=project.id,
            input_id=input_source.id,
            source_version=project.source_version,
            target_version=project.target_version,
            recommended_strategy=recommended,
            selected_strategy=selected,
            selection_rationale=rationale,
            steps=list(plan_data.get("steps") or []),
            prechecks=list(plan_data.get("prechecks") or []),
            caveats=list(plan_data.get("caveats") or []),
            requires_explicit_human_approval=True,
        )

    @classmethod
    def execute_controlled(
        cls,
        db: Session,
        project: MigrationProject,
        input_source: InputSource,
        req: ExecutionRunRequest,
    ) -> ExecutionRunResponse:
        meta = dict(input_source.metadata_json or {})
        validation_meta = meta.get("validation") or {}
        file_size = int(validation_meta.get("file_size_bytes") or 0)

        recommended, _ = cls.recommend_strategy(file_size_bytes=file_size)
        selected = req.strategy or recommended

        if not req.human_approved or not (req.approved_by and req.approved_by.strip()):
            raise ExecutionAuthorizationError(
                "Explicit human approval ('human_approved=true' and non-empty 'approved_by') "
                "is required before any migration execution action."
            )

        adapter = cls.ADAPTERS[selected]
        details = adapter.execute_controlled(
            project_id=project.id,
            input_id=input_source.id,
            source_version=project.source_version,
            target_version=project.target_version,
            approved_by=req.approved_by.strip(),
            approval_notes=req.approval_notes,
            simulate_only=req.simulate_only,
            context=meta,
        )

        response = ExecutionRunResponse(
            project_id=project.id,
            input_id=input_source.id,
            strategy=selected,
            execution_status="completed_simulated" if req.simulate_only else "authorized_recorded",
            authorized_by=req.approved_by.strip(),
            details=details,
        )

        settings = get_settings()
        audit_path = (
            settings.artifacts_dir
            / cls._safe_segment(project.id)
            / cls._safe_segment(input_source.id)
            / "execution_audit.json"
        )
        audit_path.parent.mkdir(parents=True, exist_ok=True)
        audit_path.write_text(json.dumps(response.model_dump(mode="json"), indent=2), encoding="utf-8")

        meta["last_execution_audit_path"] = str(audit_path)
        meta["last_execution_status"] = response.execution_status
        input_source.metadata_json = meta
        try:
            db.commit()
            db.refresh(input_source)
        except SQLAlchemyError:
            db.rollback()
            raise

        return response