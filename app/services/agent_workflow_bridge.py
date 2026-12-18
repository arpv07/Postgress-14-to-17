from __future__ import annotations

from pathlib import Path
from typing import Any

import psycopg
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agents.compatibility import CompatibilityAnalysisAgent
from app.agents.discovery import DiscoveryAgent
from app.agents.migration import (
    ConstraintAgent,
    DataMigrationAgent,
    MigrationPlannerAgent,
    PostMigrationValidationAgent,
    StoredProcedureAgent,
    TableStructureAgent,
)
from app.agents.specialized import (
    ApplicationCodeMigrationAgent,
    ConfigurationMigrationAgent,
    ExtensionCompatibilityAgent,
    ReportingAgent,
    SqlMigrationAgent,
    ValidationAgent,
)
from app.core.config import get_settings
from app.models.agents_output import ConsolidatedMigrationReport
from app.models.input_source import InputSource
from app.models.ir import IRColumn, IRRoutine, IRTable, NormalizedDatabaseIR
from app.models.orchestration import MigrationWorkflow, WorkflowTask
from app.models.project import MigrationProject
from app.orchestrator.recovery import TransientTaskError
from app.services.reporting_service import ReportingService
from app.services.llm_service import LLMService


class AgentMigrationBridge:
    """Bridges migration agents with live PG 14 -> PG 17 discovery and target execution."""

    @staticmethod
    def _get_step_output(
        db: Session,
        workflow: MigrationWorkflow,
        *task_keys: str,
    ) -> dict[str, Any]:
        checkpoint_outputs = (workflow.checkpoint_json or {}).get("task_outputs") or {}
        for key in task_keys:
            val = checkpoint_outputs.get(key)
            if isinstance(val, dict) and val:
                return val

        stmt = select(WorkflowTask).where(
            WorkflowTask.workflow_id == workflow.id,
            WorkflowTask.task_key.in_(task_keys),
        )
        for task in db.scalars(stmt).all():
            if isinstance(task.output_json, dict) and task.output_json:
                return task.output_json

        return {}

    @staticmethod
    def discover_ir(
        *,
        workflow: MigrationWorkflow,
        input_source: InputSource | None,
    ) -> NormalizedDatabaseIR:
        settings = get_settings()
        meta = getattr(input_source, "metadata_json", None) or {}
        schema_name = meta.get("schema_name") or "public"
        dump_path_raw = meta.get("stored_path") or meta.get("file_path")
        dump_format = meta.get("dump_format") or "plain_sql"

        if dump_path_raw and Path(dump_path_raw).exists():
            return DiscoveryAgent.run_on_dump_file(
                Path(dump_path_raw),
                dump_format,
                project_id=workflow.project_id,
                input_id=workflow.input_id,
                job_id=workflow.id,
                source_version=workflow.source_version,
                target_version=workflow.target_version,
            )

        if not settings.source_postgres_url or getattr(input_source, "input_type", None) != "live_database":
            return NormalizedDatabaseIR(
                project_id=workflow.project_id,
                input_id=workflow.input_id,
                job_id=workflow.id,
                schemas=[schema_name],
            )

        tables: list[IRTable] = []
        routines: list[IRRoutine] = []

        with psycopg.connect(settings.source_postgres_url) as conn, conn.cursor() as cur:
            table_names = [
                r[0]
                for r in cur.execute(
                    """
                    SELECT table_name
                    FROM information_schema.tables
                    WHERE table_schema = %s AND table_type = 'BASE TABLE'
                    ORDER BY table_name;
                    """,
                    (schema_name,),
                ).fetchall()
            ]

            for tname in table_names:
                col_rows = cur.execute(
                    """
                    SELECT column_name, data_type, is_nullable, column_default, ordinal_position
                    FROM information_schema.columns
                    WHERE table_schema = %s AND table_name = %s
                    ORDER BY ordinal_position;
                    """,
                    (schema_name, tname),
                ).fetchall()
                cols = [
                    IRColumn(
                        name=c[0],
                        data_type=c[1],
                        nullable=(c[2] == "YES"),
                        default=c[3],
                        ordinal_position=c[4],
                    )
                    for c in col_rows
                ]
                tables.append(IRTable(schema_name=schema_name, name=tname, columns=cols))

            routine_rows = cur.execute(
                """
                SELECT
                    p.proname,
                    CASE p.prokind WHEN 'p' THEN 'PROCEDURE' ELSE 'FUNCTION' END,
                    pg_get_functiondef(p.oid)
                FROM pg_proc p
                JOIN pg_namespace n ON n.oid = p.pronamespace
                WHERE n.nspname = %s AND p.prokind IN ('f', 'p')
                ORDER BY p.proname;
                """,
                (schema_name,),
            ).fetchall()

            for rname, rkind, rdef in routine_rows:
                routines.append(
                    IRRoutine(
                        schema_name=schema_name,
                        name=rname,
                        routine_type=rkind,
                        language="plpgsql",
                        definition=rdef or "",
                    )
                )

        return NormalizedDatabaseIR(
            project_id=workflow.project_id,
            input_id=workflow.input_id,
            job_id=workflow.id,
            schemas=[schema_name],
            tables=tables,
            routines=routines,
        )

    @classmethod
    def _resolve_ir(cls, db: Session, workflow: MigrationWorkflow) -> NormalizedDatabaseIR:
        disc_out = cls._get_step_output(db, workflow, "validate_and_discover", "discover_schema")
        if isinstance(disc_out.get("ir"), dict):
            return NormalizedDatabaseIR.model_validate(disc_out["ir"])
        return cls.discover_ir(workflow=workflow, input_source=db.get(InputSource, workflow.input_id))

    @classmethod
    def run_discovery_task(cls, db: Session, workflow: MigrationWorkflow) -> dict[str, Any]:
        input_source = db.get(InputSource, workflow.input_id)
        ir = cls.discover_ir(workflow=workflow, input_source=input_source)
        return {
            "ir": ir.model_dump(mode="json"),
            "counts": ir.object_counts(),
        }

    @classmethod
    def run_compatibility_task(cls, db: Session, workflow: MigrationWorkflow) -> dict[str, Any]:
        compat_out = cls._get_step_output(db, workflow, "compatibility_analysis")
        if isinstance(compat_out.get("compatibility_report"), dict):
            findings = compat_out["compatibility_report"].get("findings") or []
            return {
                "compatibility_report": compat_out["compatibility_report"],
                "findings_count": len(findings),
                "llm_advisory": compat_out.get("llm_advisory"),
            }
        ir = cls._resolve_ir(db, workflow)
        report = CompatibilityAnalysisAgent.analyze(ir)
        settings = get_settings()
        advisory = LLMService.generate_advisory(
            report,
            use_llm=settings.llm_enabled and bool(report.findings),
        )
        return {
            "compatibility_report": report.model_dump(mode="json"),
            "findings_count": len(report.findings),
            "llm_advisory": advisory.model_dump(mode="json"),
        }

    @classmethod
    def run_remediation_task(cls, db: Session, workflow: MigrationWorkflow) -> dict[str, Any]:
        ir = cls._resolve_ir(db, workflow)
        compat = CompatibilityAnalysisAgent.analyze(ir)
        proposals = SqlMigrationAgent.propose_for_report(ir, compat)
        return {
            "proposals": [p.model_dump(mode="json") for p in proposals],
            "proposal_count": len(proposals),
        }

    @classmethod
    def run_migration_step(
        cls,
        db: Session,
        workflow: MigrationWorkflow,
        task_key: str,
    ) -> dict[str, Any]:
        """Hand one migration task to its agent. Dump inputs are assessment-only."""
        input_source = db.get(InputSource, workflow.input_id)
        if input_source is None or input_source.input_type != "live_database":
            return {"skipped": True, "reason": "Only live_database inputs are migrated."}

        schema = (input_source.metadata_json or {}).get("schema_name") or "public"
        versions = {
            "source_version": workflow.source_version,
            "target_version": workflow.target_version,
        }

        def previous(key: str) -> dict[str, Any]:
            return cls._get_step_output(db, workflow, key)

        planned = {t["table"]: t for t in previous("migration_plan").get("tables", [])}
        approved = {n: t for n, t in planned.items() if t["action"] == "map_then_copy"}

        try:
            if task_key == "migration_plan":
                return MigrationPlannerAgent.plan(schema, **versions)
            if task_key == "migrate_stored_procedures":
                return StoredProcedureAgent.run(schema)
            if task_key == "migrate_table_structure":
                deferred = {
                    r["routine"]
                    for r in previous("migrate_stored_procedures").get("routines", [])
                    if r["status"] == "deferred"
                }
                return TableStructureAgent.run(schema, deferred, planned)

            structure = previous("migrate_table_structure").get("tables", [])
            if task_key == "migrate_table_data":
                return DataMigrationAgent.run(schema, structure, approved)
            if task_key == "migrate_constraints":
                return ConstraintAgent.run(schema, structure)
            if task_key == "post_migration_validation":
                result = PostMigrationValidationAgent.run(
                    schema,
                    data=previous("migrate_table_data").get("tables", []),
                    constraint_failures=previous("migrate_constraints").get("failed", []),
                    approved=approved,
                    **versions,
                )
                return result
        except psycopg.OperationalError as exc:
            # Dropped connection or a Neon compute waking up: safe to retry, agents are idempotent.
            raise TransientTaskError(f"Database connection problem: {exc}") from exc

        raise ValueError(f"Unknown migration task '{task_key}'.")

    @classmethod
    def run_validation_and_report_task(cls, db: Session, workflow: MigrationWorkflow) -> dict[str, Any]:
        ir = cls._resolve_ir(db, workflow)
        compat = CompatibilityAnalysisAgent.analyze(ir)
        proposals = SqlMigrationAgent.propose_for_report(ir, compat)
        ext_findings = ExtensionCompatibilityAgent.evaluate(ir)
        app_report = ApplicationCodeMigrationAgent.analyze(None)
        cfg_report = ConfigurationMigrationAgent.evaluate(ir)
        val_report = ValidationAgent.validate(ir, compat, proposals)
        consolidated = ReportingAgent.build_report(
            ir=ir,
            compat_report=compat,
            proposals=proposals,
            extension_findings=ext_findings,
            app_report=app_report,
            config_report=cfg_report,
            validation_report=val_report,
        )
        return {
            "validation": val_report.model_dump(mode="json"),
            "report": consolidated.model_dump(mode="json"),
        }

    @classmethod
    def run_readiness_report_task(cls, db: Session, workflow: MigrationWorkflow) -> dict[str, Any]:
        """Generate and persist the final workflow report and migration results."""
        assessment = cls.run_validation_and_report_task(db, workflow)
        report = ConsolidatedMigrationReport.model_validate(assessment["report"])

        outputs = (workflow.checkpoint_json or {}).get("task_outputs") or {}
        migration_tables = (outputs.get("migrate_table_data") or {}).get("tables") or []
        validation = outputs.get("post_migration_validation") or {}
        validated_tables = validation.get("tables") or []
        execution_summary = {
            "workflow_id": workflow.id,
            "migration_status": "verified" if validation.get("passed") else "completed_with_issues",
            "tables_total": len(validated_tables),
            "tables_verified": sum(1 for table in validated_tables if table.get("ok")),
            "rows_inserted": sum(
                row.get("rows_inserted", 0)
                for row in migration_tables
                if isinstance(row.get("rows_inserted", 0), int)
            ),
            "routines_verified": validation.get("routines_verified", 0),
            "routines_total": validation.get("routines_total", 0),
            "issues": validation.get("issues", []),
        }
        report = report.model_copy(update={"execution_summary": execution_summary})

        project = db.get(MigrationProject, workflow.project_id)
        input_source = db.get(InputSource, workflow.input_id)
        if project is None or input_source is None:
            raise ValueError("Cannot persist the workflow report: project or input source was not found.")

        json_path, html_path = ReportingService.persist_report(
            db,
            project,
            input_source,
            report,
            metadata_updates={"workflow_id": workflow.id},
        )
        return {
            "report_status": "generated",
            "report": report.model_dump(mode="json"),
            "json_report_path": str(json_path),
            "html_report_path": str(html_path),
        }