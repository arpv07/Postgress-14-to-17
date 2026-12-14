from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from typing import Any

from pydantic import BaseModel, Field


class CompatibilitySeverity(str, Enum):
    INFO = "info"
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    BLOCKER = "blocker"


class CompatibilityFinding(BaseModel):
    rule_id: str
    object_name: str
    object_type: str  # table | column | index | view | materialized_view | function | procedure | trigger | extension
    issue_description: str
    severity: CompatibilitySeverity
    recommended_action: str
    supporting_evidence: str
    requires_human_review: bool = False


class CompatibilitySummary(BaseModel):
    total_objects_evaluated: int = 0
    total_findings: int = 0
    by_severity: dict[str, int] = Field(default_factory=dict)
    human_review_count: int = 0


class CompatibilityReport(BaseModel):
    report_version: str = "1.0.0"
    project_id: str
    input_id: str
    ir_version: str
    source_version: str
    target_version: str
    generated_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    summary: CompatibilitySummary
    findings: list[CompatibilityFinding] = Field(default_factory=list)
    assumptions_and_limitations: list[str] = Field(default_factory=list)
    extra: dict[str, Any] = Field(default_factory=dict)