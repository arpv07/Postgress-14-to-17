from __future__ import annotations

from typing import Any

from app.adapters.base import MigrationExecutionAdapter
from app.models.execution import MigrationStrategy


class PgUpgradeAdapter(MigrationExecutionAdapter):
    strategy = MigrationStrategy.PG_UPGRADE

    def build_plan(
        self,
        *,
        project_id: str,
        input_id: str,
        source_version: str,
        target_version: str,
        context: dict[str, Any],
    ) -> dict[str, Any]:
        return {
            "steps": [
                f"Run pg_upgrade --check from PostgreSQL {source_version} to {target_version}.",
                "Stop application traffic and take a full snapshot/backup prior to upgrade.",
                f"Execute pg_upgrade between old and new PostgreSQL {target_version} cluster data directories.",
                "Run vacuumdb --analyze-in-stages on the upgraded target cluster.",
            ],
            "prechecks": [
                "Verify old and new cluster binaries and data directories are on compatible storage/OS.",
                "Confirm all non-standard/removed extensions (such as adminpack) are addressed.",
            ],
            "caveats": [
                "Requires local/accessible old and new cluster data directories and maintenance window.",
                "Does not automatically replicate sequences or custom external scripts.",
            ],
        }

    def execute_controlled(
        self,
        *,
        project_id: str,
        input_id: str,
        source_version: str,
        target_version: str,
        approved_by: str,
        approval_notes: str | None,
        simulate_only: bool,
        context: dict[str, Any],
    ) -> dict[str, Any]:
        return {
            "mode": "simulated_dry_run" if simulate_only else "authorized_hook_recorded",
            "adapter": self.strategy.value,
            "approved_by": approved_by,
            "approval_notes": approval_notes,
            "message": (
                f"Controlled pg_upgrade plan ({source_version} -> {target_version}) recorded "
                f"for input '{input_id}'; no unapproved live cluster mutation performed."
            ),
        }


class PgDumpRestoreAdapter(MigrationExecutionAdapter):
    strategy = MigrationStrategy.PG_DUMP_RESTORE

    def build_plan(
        self,
        *,
        project_id: str,
        input_id: str,
        source_version: str,
        target_version: str,
        context: dict[str, Any],
    ) -> dict[str, Any]:
        return {
            "steps": [
                f"Create consistent dump from PostgreSQL {source_version} source database.",
                f"Provision empty PostgreSQL {target_version} target database and required roles/schemas.",
                "Restore schema and data using pg_restore / psql with error logging enabled.",
                "Run ANALYZE and verify row counts and object validity.",
            ],
            "prechecks": [
                "Verify dump integrity and review compatibility findings before restore.",
                "Ensure sufficient disk space and maintenance window for dump/restore duration.",
            ],
            "caveats": [
                "Downtime scales with database size and restore concurrency.",
            ],
        }

    def execute_controlled(
        self,
        *,
        project_id: str,
        input_id: str,
        source_version: str,
        target_version: str,
        approved_by: str,
        approval_notes: str | None,
        simulate_only: bool,
        context: dict[str, Any],
    ) -> dict[str, Any]:
        return {
            "mode": "simulated_dry_run" if simulate_only else "authorized_hook_recorded",
            "adapter": self.strategy.value,
            "approved_by": approved_by,
            "approval_notes": approval_notes,
            "message": (
                f"Controlled pg_dump/pg_restore plan ({source_version} -> {target_version}) recorded "
                f"for input '{input_id}'."
            ),
        }


class LogicalReplicationAdapter(MigrationExecutionAdapter):
    strategy = MigrationStrategy.LOGICAL_REPLICATION

    def build_plan(
        self,
        *,
        project_id: str,
        input_id: str,
        source_version: str,
        target_version: str,
        context: dict[str, Any],
    ) -> dict[str, Any]:
        return {
            "steps": [
                f"Prepare schema on PostgreSQL {target_version} target database.",
                "Create publication on source tables and subscription on target database.",
                "Monitor initial table synchronization and replication lag.",
                "Synchronize sequences, pause writes briefly, verify lag is zero, and cut over traffic.",
            ],
            "prechecks": [
                "Confirm wal_level = logical and appropriate max_replication_slots / max_wal_senders.",
                "Verify replica identity (primary key or unique index) on replicated tables.",
            ],
            "caveats": [
                "DDL changes are not automatically replicated and require coordinated handling.",
                "Sequence values must be synchronized at cutover.",
            ],
        }

    def execute_controlled(
        self,
        *,
        project_id: str,
        input_id: str,
        source_version: str,
        target_version: str,
        approved_by: str,
        approval_notes: str | None,
        simulate_only: bool,
        context: dict[str, Any],
    ) -> dict[str, Any]:
        return {
            "mode": "simulated_dry_run" if simulate_only else "authorized_hook_recorded",
            "adapter": self.strategy.value,
            "approved_by": approved_by,
            "approval_notes": approval_notes,
            "message": (
                f"Controlled logical replication plan ({source_version} -> {target_version}) recorded "
                f"for input '{input_id}'."
            ),
        }


class CloudMigrationServiceAdapter(MigrationExecutionAdapter):
    strategy = MigrationStrategy.CLOUD_MIGRATION_SERVICE

    def build_plan(
        self,
        *,
        project_id: str,
        input_id: str,
        source_version: str,
        target_version: str,
        context: dict[str, Any],
    ) -> dict[str, Any]:
        return {
            "steps": [
                f"Validate network connectivity, IAM/credentials, and target PostgreSQL {target_version} instance.",
                "Configure migration task/job with pre-migration assessment and schema/data options.",
                "Run initial load and ongoing change replication (if supported for workload).",
                "Perform cutover validation, post-migration checks, and decommission legacy path.",
            ],
            "prechecks": [
                "Confirm target managed PostgreSQL 17 service supports source engine/version and extensions.",
            ],
            "caveats": [
                "Specific cloud DMS features, quotas, and network/security rules depend on target cloud provider.",
            ],
        }

    def execute_controlled(
        self,
        *,
        project_id: str,
        input_id: str,
        source_version: str,
        target_version: str,
        approved_by: str,
        approval_notes: str | None,
        simulate_only: bool,
        context: dict[str, Any],
    ) -> dict[str, Any]:
        return {
            "mode": "simulated_dry_run" if simulate_only else "authorized_hook_recorded",
            "adapter": self.strategy.value,
            "approved_by": approved_by,
            "approval_notes": approval_notes,
            "message": (
                f"Controlled cloud migration service plan ({source_version} -> {target_version}) recorded "
                f"for input '{input_id}'."
            ),
        }