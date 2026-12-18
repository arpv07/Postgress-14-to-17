from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from pydantic import BaseModel, Field


class SqlRemediationProposal(BaseModel):
    rule_id: str
    object_name: str
    object_type: str
    original_sql: str
    proposed_sql: str
    explanation: str
    risks_and_assumptions: list[str] = Field(default_factory=list)
    requires_human_review: bool = True
    proposal_only: bool = True


class ExtensionFinding(BaseModel):
    extension_name: str
    schema_name: str | None = None
    version: str | None = None
    status: str  # supported_with_caution | review_required | unsupported_in_pg17
    notes: str
    recommended_action: str


class ApplicationCodeReport(BaseModel):
    status: str  # skipped | analyzed
    repo_path: str | None = None
    files_scanned: int = 0
    findings: list[dict[str, Any]] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)


class ConfigurationReport(BaseModel):
    status: str  # partial_dump_only | assessed
    missing_sources: list[str] = Field(default_factory=list)
    recommendations: list[str] = Field(default_factory=list)


class ValidationCheckItem(BaseModel):
    check_name: str
    passed: bool
    detail: str


class StaticValidationReport(BaseModel):
    validation_mode: str = "static_only_no_sandbox"
    runtime_pg17_verified: bool = False
    passed_checks: list[ValidationCheckItem] = Field(default_factory=list)
    failed_checks: list[ValidationCheckItem] = Field(default_factory=list)
    unresolved_items: list[str] = Field(default_factory=list)


class ConsolidatedMigrationReport(BaseModel):
    report_version: str = "1.0.0"
    project_id: str
    input_id: str
    source_version: str
    target_version: str
    generated_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    ir_counts: dict[str, int] = Field(default_factory=dict)
    compatibility_summary: dict[str, Any] = Field(default_factory=dict)
    sql_proposals: list[SqlRemediationProposal] = Field(default_factory=list)
    extension_findings: list[ExtensionFinding] = Field(default_factory=list)
    application_report: ApplicationCodeReport
    configuration_report: ConfigurationReport
    validation_report: StaticValidationReport
    human_interventions_required: list[str] = Field(default_factory=list)
    execution_summary: dict[str, Any] | None = None
    readiness_status: str  # ready_with_review | blocked_or_needs_attention