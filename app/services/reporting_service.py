from __future__ import annotations

import html
import json
import re
from pathlib import Path
from typing import Any

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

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
from app.models.agents_output import ConsolidatedMigrationReport
from app.models.input_source import InputSource
from app.models.project import MigrationProject
from app.services.compatibility_service import CompatibilityService
from app.services.ir_service import IRService


class ReportingService:
    """Runs full dump assessment and generates JSON + HTML migration reports."""

    @staticmethod
    def _safe_segment(value: str) -> str:
        return re.sub(r"[^A-Za-z0-9_-]", "_", value)

    @classmethod
    def report_paths(cls, project_id: str, input_id: str, version_tag: str = "v1") -> tuple[Path, Path]:
        settings = get_settings()
        base = (
            settings.artifacts_dir
            / cls._safe_segment(project_id)
            / cls._safe_segment(input_id)
        )
        safe_ver = cls._safe_segment(version_tag)
        return (
            base / f"migration_assessment_report_{safe_ver}.json",
            base / f"migration_assessment_report_{safe_ver}.html",
        )

    @classmethod
    def render_html(cls, report: ConsolidatedMigrationReport) -> str:
        esc = html.escape
        rows_proposals = "".join(
            f"<tr>"
            f"<td>{esc(p.object_name)}</td>"
            f"<td>{esc(p.rule_id)}</td>"
            f"<td>{esc(p.explanation)}</td>"
            f"<td><pre>{esc(p.proposed_sql)}</pre></td>"
            f"<td>{'Yes' if p.requires_human_review else 'No'}</td>"
            f"</tr>"
            for p in report.sql_proposals
        ) or "<tr><td colspan='5'>No SQL remediation proposals generated.</td></tr>"

        gates_html = "".join(
            f"<li>{esc(item)}</li>" for item in report.human_interventions_required
        ) or "<li>None recorded.</li>"
        execution_html = ""
        if report.execution_summary is not None:
            execution_html = (
                "<h2>Migration execution</h2>"
                f"<pre>{esc(json.dumps(report.execution_summary, indent=2))}</pre>"
            )

        validation_notes = "".join(
            f"<li><strong>{esc(c.check_name)}</strong> ({'PASS' if c.passed else 'FAIL'}): {esc(c.detail)}</li>"
            for c in (report.validation_report.passed_checks + report.validation_report.failed_checks)
        )

        return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <title>PostgreSQL Migration Assessment Report</title>
  <style>
    body {{ font-family: Arial, sans-serif; margin: 2rem; color: #1f2937; }}
    h1, h2 {{ color: #111827; }}
    .meta {{ background: #f3f4f6; padding: 1rem; border-radius: 6px; margin-bottom: 1.5rem; }}
    table {{ width: 100%; border-collapse: collapse; margin-top: 0.75rem; }}
    th, td {{ border: 1px solid #d1d5db; padding: 0.5rem; text-align: left; vertical-align: top; }}
    th {{ background: #e5e7eb; }}
    pre {{ margin: 0; white-space: pre-wrap; font-size: 0.85rem; }}
  </style>
</head>
<body>
  <h1>PostgreSQL {esc(report.source_version)} &rarr; {esc(report.target_version)} Migration Assessment</h1>
  <div class="meta">
    <p><strong>Project ID:</strong> {esc(report.project_id)} | <strong>Input ID:</strong> {esc(report.input_id)}</p>
    <p><strong>Readiness Status:</strong> {esc(report.readiness_status)}</p>
    <p><strong>Compatibility Summary:</strong> {esc(json.dumps(report.compatibility_summary))}</p>
    <p><strong>Validation Mode:</strong> {esc(report.validation_report.validation_mode)}
       (Runtime PG17 Verified: {esc(str(report.validation_report.runtime_pg17_verified))})</p>
  </div>

  {execution_html}

  <h2>Human Interventions &amp; Dump Limitations</h2>
  <ul>{gates_html}</ul>

  <h2>Static Validation Checks</h2>
  <ul>{validation_notes}</ul>

  <h2>Reviewable SQL Remediation Proposals</h2>
  <table>
    <thead>
      <tr>
        <th>Object</th>
        <th>Rule</th>
        <th>Explanation</th>
        <th>Proposed SQL (Proposal Only)</th>
        <th>Human Review</th>
      </tr>
    </thead>
    <tbody>{rows_proposals}</tbody>
  </table>
</body>
</html>
"""

    @classmethod
    def persist_report(
        cls,
        db: Session,
        project: MigrationProject,
        input_source: InputSource,
        report: ConsolidatedMigrationReport,
        *,
        version_tag: str = "v1",
        metadata_updates: dict[str, Any] | None = None,
    ) -> tuple[Path, Path]:
        json_path, html_path = cls.report_paths(project.id, input_source.id, version_tag)
        json_path.parent.mkdir(parents=True, exist_ok=True)
        json_path.write_text(
            json.dumps(report.model_dump(mode="json"), indent=2),
            encoding="utf-8",
        )
        html_path.write_text(cls.render_html(report), encoding="utf-8")

        metadata = dict(input_source.metadata_json or {})
        metadata.update(metadata_updates or {})
        metadata["assessment_json_path"] = str(json_path)
        metadata["assessment_html_path"] = str(html_path)
        metadata["readiness_status"] = report.readiness_status
        input_source.metadata_json = metadata
        try:
            db.commit()
            db.refresh(input_source)
        except SQLAlchemyError:
            db.rollback()
            raise

        return json_path, html_path

    @classmethod
    def run_full_assessment(
        cls,
        db: Session,
        project: MigrationProject,
        input_source: InputSource,
        *,
        repo_path: str | None = None,
        version_tag: str = "v1",
    ) -> tuple[ConsolidatedMigrationReport, Path, Path]:
        meta = dict(input_source.metadata_json or {})
        stored_path_raw = meta.get("stored_path")
        validation_meta = meta.get("validation") or {}
        detected_format = validation_meta.get("detected_format")

        if not stored_path_raw or not detected_format:
            raise ValueError("Input source does not have a validated dump file available for assessment.")

        ir = DiscoveryAgent.run_on_dump_file(
            dump_path=Path(stored_path_raw),
            detected_format=detected_format,
            project_id=project.id,
            input_id=input_source.id,
            job_id=meta.get("job_id"),
            source_version=project.source_version,
            target_version=project.target_version,
        )
        ir_path = IRService.save_ir(ir, version_tag=version_tag)

        compat_report, compat_path = CompatibilityService.analyze_and_save(ir, version_tag=version_tag)
        proposals = SqlMigrationAgent.propose_for_report(ir, compat_report)
        ext_findings = ExtensionCompatibilityAgent.evaluate(ir)
        app_report = ApplicationCodeMigrationAgent.analyze(repo_path)
        config_report = ConfigurationMigrationAgent.evaluate(ir)
        validation_report = ValidationAgent.validate(ir, compat_report, proposals)

        consolidated = ReportingAgent.build_report(
            ir=ir,
            compat_report=compat_report,
            proposals=proposals,
            extension_findings=ext_findings,
            app_report=app_report,
            config_report=config_report,
            validation_report=validation_report,
        )

        meta["ir_artifact_path"] = str(ir_path)
        meta["compatibility_report_path"] = str(compat_path)
        json_path, html_path = cls.persist_report(
            db,
            project,
            input_source,
            consolidated,
            version_tag=version_tag,
            metadata_updates=meta,
        )

        return consolidated, json_path, html_path

    @classmethod
    def load_saved_json_report(cls, json_path: Path) -> dict[str, Any]:
        return json.loads(json_path.read_text(encoding="utf-8"))