from __future__ import annotations

import re
from typing import Callable

from app.models.compatibility import (
    CompatibilityFinding,
    CompatibilityReport,
    CompatibilitySeverity,
    CompatibilitySummary,
)
from app.models.ir import NormalizedDatabaseIR


class CompatibilityAnalysisAgent:
    """
    Deterministic compatibility analyzer for migrating PostgreSQL 14
    schemas/objects toward PostgreSQL 17.
    """

    @staticmethod
    def _has_explicit_search_path(definition: str) -> bool:
        return bool(re.search(r"\bSET\s+search_path\b", definition, re.IGNORECASE))

    @classmethod
    def _check_routines(cls, ir: NormalizedDatabaseIR) -> list[CompatibilityFinding]:
        findings: list[CompatibilityFinding] = []

        for routine in ir.routines:
            fq_name = f"{routine.schema_name}.{routine.name}"
            obj_type = routine.routine_type.lower()  # function | procedure
            defn = routine.definition or ""

            # PostgreSQL 17 enforces safe search_path during maintenance operations
            # (e.g., index/materialized view builds/refreshes)
            if not cls._has_explicit_search_path(defn):
                findings.append(
                    CompatibilityFinding(
                        rule_id="PG17-ROUTINE-SEARCH-PATH",
                        object_name=fq_name,
                        object_type=obj_type,
                        issue_description=(
                            f"{routine.routine_type.title()} '{fq_name}' does not set an explicit "
                            "search_path. In PostgreSQL 17, maintenance operations restrict or harden "
                            "search_path behavior, which can affect functions invoked during index or "
                            "materialized view maintenance."
                        ),
                        severity=CompatibilitySeverity.MEDIUM,
                        recommended_action=(
                            f"Review whether '{fq_name}' is used in expression indexes, materialized views, "
                            "or maintenance workflows, and consider adding an explicit SET search_path clause "
                            "with schema-qualified object references."
                        ),
                        supporting_evidence=(
                            f"Routine definition ({routine.routine_type}, language={routine.language or 'unknown'}) "
                            "omits 'SET search_path'."
                        ),
                        requires_human_review=True,
                    )
                )

            if re.search(r"\bpg_walfile_name(?:_offset)?\s*\(", defn, re.IGNORECASE):
                findings.append(
                    CompatibilityFinding(
                        rule_id="PG17-WALFILE-BOUNDARY",
                        object_name=fq_name,
                        object_type=obj_type,
                        issue_description=(
                            f"'{fq_name}' calls pg_walfile_name() or pg_walfile_name_offset(), whose "
                            "WAL segment boundary behavior changed in PostgreSQL 17 when LSN falls on "
                            "a segment boundary."
                        ),
                        severity=CompatibilitySeverity.HIGH,
                        recommended_action=(
                            "Verify boundary handling logic in callers and test against PostgreSQL 17 "
                            "WAL segment boundary LSNs."
                        ),
                        supporting_evidence="Matched call to pg_walfile_name() or pg_walfile_name_offset() in routine definition.",
                        requires_human_review=True,
                    )
                )

            if re.search(r"\bjson_exists\s*\([^;]*\breturning\b", defn, re.IGNORECASE):
                findings.append(
                    CompatibilityFinding(
                        rule_id="PG17-JSON-EXISTS-RETURNING",
                        object_name=fq_name,
                        object_type=obj_type,
                        issue_description=(
                            f"'{fq_name}' uses JSON_EXISTS() with a RETURNING clause, which is not "
                            "supported per SQL/JSON predicate semantics in PostgreSQL 17."
                        ),
                        severity=CompatibilitySeverity.BLOCKER,
                        recommended_action=(
                            "Remove the RETURNING clause from JSON_EXISTS() and adjust caller logic to "
                            "expect boolean/SQL/JSON truth values."
                        ),
                        supporting_evidence="Matched JSON_EXISTS(... RETURNING ...) construct in routine definition.",
                        requires_human_review=True,
                    )
                )

        return findings

    @classmethod
    def _check_views(cls, ir: NormalizedDatabaseIR) -> list[CompatibilityFinding]:
        findings: list[CompatibilityFinding] = []

        for view in ir.views:
            fq_name = f"{view.schema_name}.{view.name}"
            obj_type = "materialized_view" if view.materialized else "view"
            defn = view.definition or ""

            if re.search(r"\bpg_stat_statements\b", defn, re.IGNORECASE) and re.search(
                r"\b(blk_read_time|blk_write_time)\b", defn, re.IGNORECASE
            ):
                findings.append(
                    CompatibilityFinding(
                        rule_id="PG17-PG-STAT-STATEMENTS-IO-COLS",
                        object_name=fq_name,
                        object_type=obj_type,
                        issue_description=(
                            f"View '{fq_name}' references blk_read_time or blk_write_time from "
                            "pg_stat_statements; PostgreSQL 17 renames these columns to "
                            "shared_blk_read_time and shared_blk_write_time."
                        ),
                        severity=CompatibilitySeverity.HIGH,
                        recommended_action=(
                            "Update view column references from blk_read_time / blk_write_time to "
                            "shared_blk_read_time / shared_blk_write_time."
                        ),
                        supporting_evidence="View definition references pg_stat_statements with blk_read_time or blk_write_time.",
                        requires_human_review=True,
                    )
                )

            if re.search(r"\bjson_exists\s*\([^;]*\breturning\b", defn, re.IGNORECASE):
                findings.append(
                    CompatibilityFinding(
                        rule_id="PG17-JSON-EXISTS-RETURNING",
                        object_name=fq_name,
                        object_type=obj_type,
                        issue_description=(
                            f"'{fq_name}' uses JSON_EXISTS() with a RETURNING clause, which is "
                            "incompatible with PostgreSQL 17."
                        ),
                        severity=CompatibilitySeverity.BLOCKER,
                        recommended_action="Remove RETURNING from JSON_EXISTS() in the view query.",
                        supporting_evidence="Matched JSON_EXISTS(... RETURNING ...) inside view definition.",
                        requires_human_review=True,
                    )
                )

        return findings

    @classmethod
    def _check_extensions(cls, ir: NormalizedDatabaseIR) -> list[CompatibilityFinding]:
        findings: list[CompatibilityFinding] = []

        for ext in ir.extensions:
            ext_lower = ext.name.lower()
            loc_name = f"{ext.schema_name}.{ext.name}" if ext.schema_name else ext.name

            if ext_lower == "adminpack":
                findings.append(
                    CompatibilityFinding(
                        rule_id="PG17-ADMINPACK-REMOVED",
                        object_name=loc_name,
                        object_type="extension",
                        issue_description=(
                            "The 'adminpack' contrib extension was removed in PostgreSQL 17."
                        ),
                        severity=CompatibilitySeverity.BLOCKER,
                        recommended_action=(
                            "Remove dependency on 'adminpack' and migrate any administrative workflows "
                            "to supported PostgreSQL management tooling or SQL functions."
                        ),
                        supporting_evidence=f"Extension '{ext.name}' present in discovered IR.",
                        requires_human_review=True,
                    )
                )

        return findings

    @classmethod
    def _check_tables_and_indexes(cls, ir: NormalizedDatabaseIR) -> list[CompatibilityFinding]:
        findings: list[CompatibilityFinding] = []

        for tbl in ir.tables:
            fq_table = f"{tbl.schema_name}.{tbl.name}"

            for idx in tbl.indexes:
                idx_type = (idx.index_type or "").lower()
                defn = idx.definition or ""
                # Detect expression indexes (e.g., lower(email) or func_name(col))
                has_expression = bool(
                    re.search(r"\(\s*[A-Za-z_][A-Za-z0-9_.]*\s*\(", defn)
                )
                if has_expression and idx_type in {"btree", "gin", "gist", "hash", "brin", ""}:
                    findings.append(
                        CompatibilityFinding(
                            rule_id="PG17-EXPR-INDEX-SEARCH-PATH",
                            object_name=f"{tbl.schema_name}.{idx.name}",
                            object_type="index",
                            issue_description=(
                                f"Expression index '{idx.name}' on table '{fq_table}' invokes a "
                                "function/expression; PostgreSQL 17 hardens search_path during "
                                "index operations and reindex/maintenance tasks."
                            ),
                            severity=CompatibilitySeverity.LOW,
                            recommended_action=(
                                "Ensure any function referenced by the expression index has an explicit, "
                                "safe search_path and validate index rebuilds during upgrade testing."
                            ),
                            supporting_evidence=f"Index definition: {defn}",
                            requires_human_review=False,
                        )
                    )

        return findings

    @classmethod
    def analyze(cls, ir: NormalizedDatabaseIR) -> CompatibilityReport:
        rule_checks: list[Callable[[NormalizedDatabaseIR], list[CompatibilityFinding]]] = [
            cls._check_routines,
            cls._check_views,
            cls._check_extensions,
            cls._check_tables_and_indexes,
        ]

        findings: list[CompatibilityFinding] = []
        for check_fn in rule_checks:
            findings.extend(check_fn(ir))

        severity_counts: dict[str, int] = {sev.value: 0 for sev in CompatibilitySeverity}
        for f in findings:
            severity_counts[f.severity.value] = severity_counts.get(f.severity.value, 0) + 1

        total_objects = (
            len(ir.tables)
            + len(ir.views)
            + len(ir.routines)
            + len(ir.triggers)
            + len(ir.extensions)
        )

        summary = CompatibilitySummary(
            total_objects_evaluated=total_objects,
            total_findings=len(findings),
            by_severity=severity_counts,
            human_review_count=sum(1 for f in findings if f.requires_human_review),
        )

        assumptions = [
            "Findings are generated deterministically from static IR metadata and PostgreSQL 14-to-17 compatibility rules.",
            "Objects without a matching compatibility rule are not flagged as requiring modification.",
            "Runtime behavior, live GUC settings, and cluster-level roles/extensions outside the IR are not evaluated here.",
        ]

        return CompatibilityReport(
            project_id=ir.project_id,
            input_id=ir.input_id,
            ir_version=ir.ir_version,
            source_version=ir.metadata.source_version,
            target_version=ir.metadata.target_version,
            summary=summary,
            findings=findings,
            assumptions_and_limitations=assumptions,
        )