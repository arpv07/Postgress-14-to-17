from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from app.models.agents_output import (
    ApplicationCodeReport,
    ConfigurationReport,
    ConsolidatedMigrationReport,
    ExtensionFinding,
    SqlRemediationProposal,
    StaticValidationReport,
    ValidationCheckItem,
)
from app.models.compatibility import CompatibilityReport
from app.models.ir import NormalizedDatabaseIR


class SqlMigrationAgent:
    """Produces reviewable SQL remediation proposals (never mutates a database)."""

    @staticmethod
    def _lookup_object_sql(ir: NormalizedDatabaseIR, object_name: str) -> str:
        for t in ir.tables:
            if f"{t.schema_name}.{t.name}" == object_name and t.raw_definition:
                return t.raw_definition
            for idx in t.indexes:
                if f"{t.schema_name}.{idx.name}" == object_name:
                    return idx.definition
        for v in ir.views:
            if f"{v.schema_name}.{v.name}" == object_name:
                return v.definition
        for r in ir.routines:
            if f"{r.schema_name}.{r.name}" == object_name:
                return r.definition
        return f"-- Original SQL not separately stored in IR for {object_name}"

    @classmethod
    def propose_for_report(
        cls,
        ir: NormalizedDatabaseIR,
        compat_report: CompatibilityReport,
    ) -> list[SqlRemediationProposal]:
        proposals: list[SqlRemediationProposal] = []

        for finding in compat_report.findings:
            orig_sql = cls._lookup_object_sql(ir, finding.object_name)

            if finding.rule_id == "PG17-PG-STAT-STATEMENTS-IO-COLS":
                proposed_sql = re.sub(
                    r"\bblk_read_time\b",
                    "shared_blk_read_time",
                    re.sub(r"\bblk_write_time\b", "shared_blk_write_time", orig_sql, flags=re.IGNORECASE),
                    flags=re.IGNORECASE,
                )
                proposals.append(
                    SqlRemediationProposal(
                        rule_id=finding.rule_id,
                        object_name=finding.object_name,
                        object_type=finding.object_type,
                        original_sql=orig_sql,
                        proposed_sql=proposed_sql,
                        explanation=(
                            "Proposed replacement of legacy pg_stat_statements I/O timing column "
                            "names with PostgreSQL 17 names (shared_blk_read_time / shared_blk_write_time)."
                        ),
                        risks_and_assumptions=[
                            "Proposal only; requires DBA/developer review before applying.",
                            "Assumes pg_stat_statements extension version compatible with PostgreSQL 17.",
                        ],
                    )
                )
            elif finding.rule_id == "PG17-ROUTINE-SEARCH-PATH":
                proposed_sql = (
                    f"-- Review and adapt before use:\n{orig_sql}\n"
                    f"-- Consider setting explicit search_path (e.g., SET search_path = pg_catalog, public) "
                    f"if invoked during maintenance or security-sensitive operations."
                )
                proposals.append(
                    SqlRemediationProposal(
                        rule_id=finding.rule_id,
                        object_name=finding.object_name,
                        object_type=finding.object_type,
                        original_sql=orig_sql,
                        proposed_sql=proposed_sql,
                        explanation=(
                            "Drafted a reviewable note/template to set an explicit search_path and "
                            "schema-qualify references where required."
                        ),
                        risks_and_assumptions=[
                            "Proposal only; adding SET search_path can change runtime resolution if unqualified objects exist.",
                        ],
                    )
                )
            elif finding.rule_id == "PG17-ADMINPACK-REMOVED":
                proposals.append(
                    SqlRemediationProposal(
                        rule_id=finding.rule_id,
                        object_name=finding.object_name,
                        object_type=finding.object_type,
                        original_sql=orig_sql,
                        proposed_sql=f"-- Manual removal/replacement required for {finding.object_name} (removed in PG 17)",
                        explanation=(
                            "adminpack was removed in PostgreSQL 17; no drop-in SQL rewrite is auto-applied."
                        ),
                        risks_and_assumptions=[
                            "Requires manual review of administrative scripts/tools calling adminpack functions.",
                        ],
                    )
                )
            elif finding.requires_human_review:
                proposals.append(
                    SqlRemediationProposal(
                        rule_id=finding.rule_id,
                        object_name=finding.object_name,
                        object_type=finding.object_type,
                        original_sql=orig_sql,
                        proposed_sql=f"-- Manual review required for {finding.object_name}: {finding.recommended_action}",
                        explanation=finding.issue_description,
                        risks_and_assumptions=[
                            "Proposal only; requires engineer/DBA review against PostgreSQL 17 staging environment.",
                        ],
                    )
                )

        return proposals


class ExtensionCompatibilityAgent:
    """Evaluates extensions present in the IR without fabricating unverified support."""

    KNOWN_PG17_NOTES: dict[str, tuple[str, str, str]] = {
        "adminpack": (
            "unsupported_in_pg17",
            "Extension 'adminpack' was removed in PostgreSQL 17.",
            "Remove adminpack usage and replace with standard PostgreSQL features/tooling.",
        ),
        "pg_trgm": (
            "supported_with_caution",
            "pg_trgm is a standard PostgreSQL contrib module; verify extension version and operator classes after upgrade.",
            "Confirm extension availability and run ALTER EXTENSION pg_trgm UPDATE if needed after testing.",
        ),
    }

    @classmethod
    def evaluate(cls, ir: NormalizedDatabaseIR) -> list[ExtensionFinding]:
        results: list[ExtensionFinding] = []
        for ext in ir.extensions:
            key = ext.name.lower()
            if key in cls.KNOWN_PG17_NOTES:
                status, note, action = cls.KNOWN_PG17_NOTES[key]
                if ext.version is None:
                    note = f"{note} (Extension version was not specified in dump.)"
                results.append(
                    ExtensionFinding(
                        extension_name=ext.name,
                        schema_name=ext.schema_name,
                        version=ext.version,
                        status=status,
                        notes=note,
                        recommended_action=action,
                    )
                )
            else:
                results.append(
                    ExtensionFinding(
                        extension_name=ext.name,
                        schema_name=ext.schema_name,
                        version=ext.version,
                        status="review_required",
                        notes=(
                            "PostgreSQL 17 compatibility for this extension is not pre-verified in static rules; "
                            "verify vendor/PGDG compatibility for PostgreSQL 17."
                        ),
                        recommended_action=(
                            f"Check upstream PostgreSQL 17 compatibility for '{ext.name}' before upgrading."
                        ),
                    )
                )
        return results


class ApplicationCodeMigrationAgent:
    """Scans optional application source directory for DB patterns or skips when absent."""

    CODE_EXTENSIONS = {".py", ".ts", ".js", ".java", ".cs", ".go", ".sql"}
    PATTERNS = (
        ("raw_sql_or_ddl", re.compile(r"\b(SELECT|INSERT|UPDATE|DELETE|CREATE\s+TABLE|ALTER\s+TABLE)\b", re.IGNORECASE)),
        ("pg_driver_or_orm", re.compile(r"\b(psycopg|asyncpg|sqlalchemy|pg_stat_statements|pg_walfile_name)\b", re.IGNORECASE)),
    )

    @classmethod
    def analyze(cls, repo_path: str | None) -> ApplicationCodeReport:
        if not repo_path:
            return ApplicationCodeReport(
                status="skipped",
                repo_path=None,
                files_scanned=0,
                findings=[],
                notes=["No application repository path provided; application code analysis skipped."],
            )

        root = Path(repo_path)
        if not root.exists() or not root.is_dir():
            return ApplicationCodeReport(
                status="skipped",
                repo_path=str(root),
                files_scanned=0,
                findings=[],
                notes=[f"Provided application repository path '{root}' does not exist or is not a directory."],
            )

        scanned = 0
        findings: list[dict[str, Any]] = []
        for file_path in root.rglob("*"):
            if not file_path.is_file() or file_path.suffix.lower() not in cls.CODE_EXTENSIONS:
                continue
            scanned += 1
            try:
                content = file_path.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue

            for tag, pattern in cls.PATTERNS:
                if pattern.search(content):
                    findings.append(
                        {
                            "file": str(file_path.relative_to(root)),
                            "pattern_type": tag,
                            "requires_review": True,
                        }
                    )

        return ApplicationCodeReport(
            status="analyzed",
            repo_path=str(root),
            files_scanned=scanned,
            findings=findings,
            notes=["Static pattern scan completed; verify application queries and drivers against PostgreSQL 17."],
        )


class ConfigurationMigrationAgent:
    """Evaluates configuration context and explicitly reports dump-only blind spots."""

    @staticmethod
    def evaluate(ir: NormalizedDatabaseIR) -> ConfigurationReport:
        missing: list[str] = []
        recommendations: list[str] = []

        if ir.metadata.source_type == "database_dump":
            missing.append("postgresql.conf / live runtime GUC settings are not included in a database dump.")
            missing.append("Cluster-wide roles, authentication rules (pg_hba.conf), and tablespaces may be incomplete.")
            recommendations.append(
                "Export live PostgreSQL configuration settings (SHOW ALL / pg_settings) and review deprecated or "
                "changed PostgreSQL 17 parameters prior to cutover."
            )

        if ir.metadata.encoding is None:
            missing.append("Explicit client_encoding / database encoding was not detected in dump header.")

        return ConfigurationReport(
            status="partial_dump_only" if missing else "assessed",
            missing_sources=missing,
            recommendations=recommendations,
        )


class ValidationAgent:
    """Performs static validation over IR, findings, and proposals without a sandbox DB."""

    @staticmethod
    def validate(
        ir: NormalizedDatabaseIR,
        compat_report: CompatibilityReport,
        proposals: list[SqlRemediationProposal],
    ) -> StaticValidationReport:
        passed: list[ValidationCheckItem] = []
        failed: list[ValidationCheckItem] = []
        unresolved: list[str] = []

        has_version_meta = bool(ir.metadata.source_version and ir.metadata.target_version)
        check_meta = ValidationCheckItem(
            check_name="ir_version_metadata_present",
            passed=has_version_meta,
            detail=f"source_version={ir.metadata.source_version}, target_version={ir.metadata.target_version}",
        )
        (passed if has_version_meta else failed).append(check_meta)

        missing_evidence = [
            f.object_name for f in compat_report.findings if not f.supporting_evidence.strip()
        ]
        check_ev = ValidationCheckItem(
            check_name="compatibility_findings_have_evidence",
            passed=len(missing_evidence) == 0,
            detail=(
                "All compatibility findings include supporting evidence."
                if not missing_evidence
                else f"Missing evidence on: {', '.join(missing_evidence)}"
            ),
        )
        (passed if not missing_evidence else failed).append(check_ev)

        unlabeled_proposals = [
            p.object_name for p in proposals if not p.requires_human_review or not p.proposal_only
        ]
        check_prop = ValidationCheckItem(
            check_name="sql_proposals_marked_for_review",
            passed=len(unlabeled_proposals) == 0,
            detail=(
                "All SQL remediation proposals are explicitly marked as reviewable proposals."
                if not unlabeled_proposals
                else f"Unmarked proposals: {', '.join(unlabeled_proposals)}"
            ),
        )
        (passed if not unlabeled_proposals else failed).append(check_prop)

        for f in compat_report.findings:
            if f.requires_human_review:
                unresolved.append(f"{f.rule_id} on {f.object_name} ({f.severity.value})")

        return StaticValidationReport(
            validation_mode="static_only_no_sandbox",
            runtime_pg17_verified=False,
            passed_checks=passed,
            failed_checks=failed,
            unresolved_items=unresolved,
        )


class ReportingAgent:
    """Consolidates specialized agent outputs into a structured migration assessment report."""

    @staticmethod
    def build_report(
        *,
        ir: NormalizedDatabaseIR,
        compat_report: CompatibilityReport,
        proposals: list[SqlRemediationProposal],
        extension_findings: list[ExtensionFinding],
        app_report: ApplicationCodeReport,
        config_report: ConfigurationReport,
        validation_report: StaticValidationReport,
    ) -> ConsolidatedMigrationReport:
        human_gates = [
            f"{f.object_name}: {f.issue_description}"
            for f in compat_report.findings
            if f.requires_human_review
        ]
        if config_report.missing_sources:
            human_gates.extend(config_report.missing_sources)

        has_blockers = (compat_report.summary.by_severity.get("blocker", 0) > 0) or (
            len(validation_report.failed_checks) > 0
        )

        return ConsolidatedMigrationReport(
            project_id=ir.project_id,
            input_id=ir.input_id,
            source_version=ir.metadata.source_version,
            target_version=ir.metadata.target_version,
            ir_counts=ir.object_counts(),
            compatibility_summary=compat_report.summary.model_dump(),
            sql_proposals=proposals,
            extension_findings=extension_findings,
            application_report=app_report,
            configuration_report=config_report,
            validation_report=validation_report,
            human_interventions_required=human_gates,
            readiness_status="blocked_or_needs_attention" if has_blockers else "ready_with_review",
        )