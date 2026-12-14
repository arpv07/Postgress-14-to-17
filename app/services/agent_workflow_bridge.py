from __future__ import annotations

from pathlib import Path
from typing import Any

import psycopg
from psycopg import sql
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agents.compatibility import CompatibilityAnalysisAgent
from app.agents.discovery import DiscoveryAgent
from app.agents.specialized import (
    ApplicationCodeMigrationAgent,
    ConfigurationMigrationAgent,
    ExtensionCompatibilityAgent,
    ReportingAgent,
    SqlMigrationAgent,
    ValidationAgent,
)
from app.core.config import get_settings
from app.models.input_source import InputSource
from app.models.ir import IRColumn, IRRoutine, IRTable, NormalizedDatabaseIR
from app.models.orchestration import MigrationWorkflow, WorkflowTask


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
        schema_name: str = "public",
    ) -> NormalizedDatabaseIR:
        settings = get_settings()
        meta = (
            getattr(input_source, "metadata_json", None)
            or getattr(input_source, "metadata", None)
            or {}
        )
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

        if not settings.source_postgres_url:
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
            }
        ir = cls._resolve_ir(db, workflow)
        report = CompatibilityAnalysisAgent.analyze(ir)
        return {
            "compatibility_report": report.model_dump(mode="json"),
            "findings_count": len(report.findings),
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
    def run_live_migration_task(
        cls,
        db: Session,
        workflow: MigrationWorkflow,
        *,
        schema_name: str = "public",
        sync_missing_columns: bool = True,
    ) -> dict[str, Any]:
        settings = get_settings()
        if not settings.source_postgres_url or not settings.target_postgres_url:
            raise ValueError("SOURCE_POSTGRES_URL and TARGET_POSTGRES_URL must both be set.")

        table_results: list[dict[str, Any]] = []
        routine_results: list[dict[str, Any]] = []
        q_schema = sql.Identifier(schema_name)

        with (
            psycopg.connect(settings.source_postgres_url) as src_conn,
            psycopg.connect(settings.target_postgres_url, autocommit=True) as tgt_conn,
            src_conn.cursor() as src_cur,
            tgt_conn.cursor() as tgt_cur,
        ):
            src_tables = [
                r[0]
                for r in src_cur.execute(
                    """
                    SELECT table_name
                    FROM information_schema.tables
                    WHERE table_schema = %s AND table_type = 'BASE TABLE'
                    ORDER BY table_name;
                    """,
                    (schema_name,),
                ).fetchall()
            ]
            tgt_tables = {
                r[0]
                for r in tgt_cur.execute(
                    """
                    SELECT table_name
                    FROM information_schema.tables
                    WHERE table_schema = %s AND table_type = 'BASE TABLE'
                    ORDER BY table_name;
                    """,
                    (schema_name,),
                ).fetchall()
            }

            for table in src_tables:
                src_cols = src_cur.execute(
                    """
                    SELECT column_name, data_type, is_nullable
                    FROM information_schema.columns
                    WHERE table_schema = %s AND table_name = %s
                    ORDER BY ordinal_position;
                    """,
                    (schema_name, table),
                ).fetchall()
                src_col_names = [c[0] for c in src_cols]
                q_table = sql.Identifier(table)
                q_cols = sql.SQL(", ").join(sql.Identifier(c) for c in src_col_names)
                q_ph = sql.SQL(", ").join(sql.Placeholder() for _ in src_col_names)

                if table not in tgt_tables:
                    col_defs = [
                        sql.SQL("{} {}{}").format(
                            sql.Identifier(cname),
                            sql.SQL(dtype),
                            sql.SQL(" NOT NULL") if null == "NO" else sql.SQL(""),
                        )
                        for cname, dtype, null in src_cols
                    ]
                    if col_defs:
                        tgt_cur.execute(
                            sql.SQL("CREATE TABLE IF NOT EXISTS {}.{} ({});").format(
                                q_schema, q_table, sql.SQL(", ").join(col_defs)
                            )
                        )
                    rows = src_cur.execute(
                        sql.SQL("SELECT {} FROM {}.{};").format(q_cols, q_schema, q_table)
                    ).fetchall()
                    if rows and src_col_names:
                        tgt_cur.executemany(
                            sql.SQL("INSERT INTO {}.{} ({}) VALUES ({});").format(
                                q_schema, q_table, q_cols, q_ph
                            ),
                            rows,
                        )
                    table_results.append(
                        {
                            "table": f"{schema_name}.{table}",
                            "action": "created_and_migrated",
                            "rows_migrated": len(rows),
                        }
                    )
                else:
                    tgt_cols = tgt_cur.execute(
                        """
                        SELECT column_name, data_type
                        FROM information_schema.columns
                        WHERE table_schema = %s AND table_name = %s
                        ORDER BY ordinal_position;
                        """,
                        (schema_name, table),
                    ).fetchall()
                    tgt_map = {c[0]: c[1] for c in tgt_cols}
                    added_cols: list[str] = []

                    for cname, dtype, _ in src_cols:
                        if cname not in tgt_map and sync_missing_columns:
                            tgt_cur.execute(
                                sql.SQL("ALTER TABLE {}.{} ADD COLUMN {} {};").format(
                                    q_schema, q_table, sql.Identifier(cname), sql.SQL(dtype)
                                )
                            )
                            added_cols.append(cname)

                    refreshed_tgt = {
                        r[0]
                        for r in tgt_cur.execute(
                            """
                            SELECT column_name
                            FROM information_schema.columns
                            WHERE table_schema = %s AND table_name = %s;
                            """,
                            (schema_name, table),
                        ).fetchall()
                    }
                    common_cols = [c for c in src_col_names if c in refreshed_tgt]
                    q_common = sql.SQL(", ").join(sql.Identifier(c) for c in common_cols)
                    q_common_ph = sql.SQL(", ").join(sql.Placeholder() for _ in common_cols)

                    rows = src_cur.execute(
                        sql.SQL("SELECT {} FROM {}.{};").format(q_common, q_schema, q_table)
                    ).fetchall()
                    if rows and common_cols:
                        tgt_cur.executemany(
                            sql.SQL(
                                "INSERT INTO {}.{} ({}) VALUES ({}) ON CONFLICT DO NOTHING;"
                            ).format(q_schema, q_table, q_common, q_common_ph),
                            rows,
                        )

                    table_results.append(
                        {
                            "table": f"{schema_name}.{table}",
                            "action": "checked_structure_and_synced",
                            "columns_added": added_cols,
                            "rows_migrated": len(rows),
                        }
                    )

            routine_rows = src_cur.execute(
                """
                SELECT
                    p.proname,
                    pg_get_functiondef(p.oid)
                FROM pg_proc p
                JOIN pg_namespace n ON n.oid = p.pronamespace
                WHERE n.nspname = %s AND p.prokind IN ('f', 'p')
                ORDER BY p.proname;
                """,
                (schema_name,),
            ).fetchall()

            for rname, rdef in routine_rows:
                if rdef and rdef.strip():
                    tgt_cur.execute(rdef)
                    routine_results.append({"routine": f"{schema_name}.{rname}", "status": "applied"})

        return {
            "status": "migrated",
            "schema_name": schema_name,
            "tables": table_results,
            "routines": routine_results,
        }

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