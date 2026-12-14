from __future__ import annotations

import json
import re
from pathlib import Path

from app.agents.compatibility import CompatibilityAnalysisAgent
from app.core.config import get_settings
from app.models.compatibility import CompatibilityReport
from app.models.ir import NormalizedDatabaseIR


class CompatibilityService:
    """Runs and persists deterministic PostgreSQL compatibility reports."""

    @staticmethod
    def _safe_segment(value: str) -> str:
        return re.sub(r"[^A-Za-z0-9_-]", "_", value)

    @classmethod
    def report_path(cls, project_id: str, input_id: str, version_tag: str = "v1") -> Path:
        settings = get_settings()
        return (
            settings.artifacts_dir
            / cls._safe_segment(project_id)
            / cls._safe_segment(input_id)
            / f"compatibility_report_{cls._safe_segment(version_tag)}.json"
        )

    @classmethod
    def analyze_and_save(
        cls,
        ir: NormalizedDatabaseIR,
        version_tag: str = "v1",
    ) -> tuple[CompatibilityReport, Path]:
        report = CompatibilityAnalysisAgent.analyze(ir)
        target = cls.report_path(ir.project_id, ir.input_id, version_tag=version_tag)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(
            json.dumps(report.model_dump(mode="json"), indent=2),
            encoding="utf-8",
        )
        return report, target