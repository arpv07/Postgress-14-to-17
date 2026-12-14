"""Read-only agent that checks what actually landed in PG 17."""

from __future__ import annotations

from typing import Any

from app.agents.migration.planner import MigrationPlannerAgent


class PostMigrationValidationAgent:
    @staticmethod
    def run(
        schema: str,
        *,
        source_version: str,
        target_version: str,
        data: list[dict[str, Any]],
        constraint_failures: list[dict[str, str]],
        approved: dict[str, dict[str, Any]],
    ) -> dict[str, Any]:
        after = MigrationPlannerAgent.plan(
            schema, source_version=source_version, target_version=target_version, approved=approved
        )
        copied = {t["table"]: t for t in data}
        issues: list[str] = []
        tables = []

        for table in after["tables"]:
            name = table["table"]
            result = copied.get(name, {})
            conflicts = result.get("conflicting_rows", 0)
            problem = None
            if result.get("status") != "copied":
                problem = result.get("error") or "not migrated"
            elif "mapping" in table and (table["blockers"] or table["rows_to_insert"]):
                problem = "; ".join(table["blockers"]) or f"{table['rows_to_insert']} row(s) still missing"
            elif not table["exists_in_target"] or table["missing_columns"]:
                problem = "structure is still incomplete"
            elif table["target_rows"] < table["source_rows"]:
                problem = f"target has {table['target_rows']} rows, source has {table['source_rows']}"
            elif conflicts:
                problem = f"{conflicts} row(s) share a key with the source but differ; left unchanged"
            if problem:
                issues.append(f"table {name}: {problem}")
            tables.append(
                {
                    "table": name,
                    "source_rows": table["source_rows"],
                    "target_rows": table["target_rows"],
                    "ok": problem is None,
                    "problem": problem,
                }
            )

        for routine in after["routines"]:
            if routine["action"] == "create":
                issues.append(f"{routine['kind']} {routine['routine']}: missing in target")
            elif routine["action"] == "replace":
                issues.append(f"{routine['kind']} {routine['routine']}: definition differs in target")

        issues += [f"{f['object']}: {f['error']}" for f in constraint_failures]

        return {
            "passed": not issues,
            "issues": issues,
            "tables": tables,
            "routines_verified": sum(r["action"] == "unchanged" for r in after["routines"]),
            "routines_total": len(after["routines"]),
        }
