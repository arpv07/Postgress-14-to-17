"""Read-only agent: compares source and target and says what will happen."""

from __future__ import annotations

import re
from typing import Any
from urllib.error import URLError

from app.agents.migration.catalog import Table, read_routines, read_tables, server_major_version
from app.agents.migration.connections import source_connection, target_connection
from app.agents.migration.data import analyse_mapping
from app.agents.migration.mapping import ColumnMappingAgent, MappingUnavailable, check_proposal
from app.agents.migration.planner_rules import is_safe_widening

def compare_table(source: Table, target: Table) -> dict[str, list[str]]:
    """Structure differences for a table that already exists in the target."""
    missing: list[str] = []
    blockers: list[str] = []
    notes: list[str] = []

    for col in source.columns:
        other = target.column(col.name)
        if other is None:
            if col.generated or col.identity:
                blockers.append(f"column {col.name} is identity/generated and missing in target")
            else:
                missing.append(col.name)
        elif col.generated != other.generated:
            blockers.append(f"column {col.name}: generated in only one database")
        elif not is_safe_widening(col.type, other.type):
            blockers.append(f"column {col.name}: source is {col.type}, target is {other.type}")
        elif other.not_null and not col.not_null:
            blockers.append(f"column {col.name}: NOT NULL in target but nullable in source")
        elif col.type != other.type:
            notes.append(f"column {col.name}: {col.type} widens to {other.type}")

    for col in target.columns:
        if source.column(col.name) is None:
            if col.not_null and col.default is None and not col.identity and not col.generated:
                blockers.append(f"target-only column {col.name} is NOT NULL with no default")
            else:
                notes.append(f"target has extra column {col.name}")

    return {"missing_columns": missing, "blockers": blockers, "notes": notes}


class MigrationPlannerAgent:
    """Checks versions, whether each table already exists in PG 17, and routine differences."""

    @staticmethod
    def plan(
        schema: str,
        *,
        source_version: str = "14",
        target_version: str = "17",
        approved: dict[str, dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """`approved` holds the mappings a human accepted; when given, the AI is not asked again."""
        with source_connection() as src, target_connection() as tgt:
            found = (server_major_version(src), server_major_version(tgt))
            expected = (int(source_version.split(".")[0]), int(target_version.split(".")[0]))
            if found != expected:
                raise ValueError(
                    f"Expected PostgreSQL {expected[0]} -> {expected[1]}, "
                    f"but the connected servers are {found[0]} -> {found[1]}."
                )

            src_tables, tgt_tables = read_tables(src, schema), read_tables(tgt, schema)
            src_routines, tgt_routines = read_routines(src, schema), read_routines(tgt, schema)

            tables = []
            for name, table in src_tables.items():
                entry: dict[str, Any] = {
                    "table": name,
                    "exists_in_target": name in tgt_tables,
                    "source_rows": _count(src, schema, name),
                    "target_rows": _count(tgt, schema, name) if name in tgt_tables else 0,
                    "has_key": bool(table.key_columns),
                    "missing_columns": [],
                    "blockers": [],
                    "notes": [],
                }
                if table.unsupported:
                    entry["action"] = "skip"
                    entry["blockers"] = [table.unsupported]
                elif name not in tgt_tables:
                    entry["action"] = "create_and_copy"
                else:
                    entry.update(compare_table(table, tgt_tables[name]))
                    if entry["blockers"]:
                        entry["action"] = "skip"
                    elif entry["missing_columns"]:
                        entry["action"] = "add_columns_then_copy"
                    else:
                        entry["action"] = "copy_new_rows"

                    other = tgt_tables[name]
                    renamed = entry["missing_columns"] and any(table.column(c.name) is None for c in other.columns)
                    if approved is not None:
                        mapping = approved.get(name)
                    elif entry["blockers"] or renamed:
                        mapping = _ask_ai(table, other, entry)
                    else:
                        mapping = None
                    if mapping:
                        _apply_mapping(src, tgt, schema, table, other, mapping, entry)
                tables.append(entry)

            routines = []
            for signature, routine in src_routines.items():
                if signature not in tgt_routines:
                    action = "create"
                elif tgt_routines[signature].definition == routine.definition:
                    action = "unchanged"
                else:
                    action = "replace"
                routines.append({"routine": signature, "kind": routine.kind, "action": action})

            # Copied procedures still use PG 14 column names.
            for entry in tables:
                for pair in entry.get("mapping", []):
                    if pair["source"] == pair["target"]:
                        continue
                    for signature, routine in src_routines.items():
                        text = routine.definition
                        if re.search(rf"\b{re.escape(entry['table'])}\b", text) and re.search(
                            rf"\b{re.escape(pair['source'])}\b", text
                        ):
                            entry["notes"].append(
                                f"{signature} mentions {pair['source']}, which is {pair['target']} in 17: "
                                "review it"
                            )

            views = [
                r[0]
                for r in src.execute(
                    "SELECT c.relname FROM pg_catalog.pg_class c "
                    "JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace "
                    "WHERE n.nspname = %s AND c.relkind IN ('v', 'm') ORDER BY 1",
                    (schema,),
                )
            ]

        return {
            "schema_name": schema,
            "source_server_version": found[0],
            "target_server_version": found[1],
            "tables": tables,
            "routines": routines,
            "not_migrated": [f"view {v}" for v in views] + ["grants, ownership, comments, row-level security"],
        }


def _ask_ai(source: Table, target: Table, entry: dict[str, Any]) -> dict[str, Any] | None:
    try:
        return check_proposal(source, target, ColumnMappingAgent.propose(source, target))
    except MappingUnavailable as exc:
        entry["notes"].append(str(exc))
    except (URLError, OSError, ValueError, KeyError, TypeError) as exc:
        entry["notes"].append(f"AI mapping failed, click Analyse to retry: {exc}")
    return None


def _apply_mapping(src, tgt, schema, source, target, mapping, entry) -> None:
    blockers = list(mapping["blockers"])
    preview = {"rows_to_insert": 0, "rows_already_present": 0, "conflicting_rows": 0}
    if not blockers:
        preview = analyse_mapping(src, tgt, schema, source, target, mapping)
        blockers = preview.pop("blockers")
    entry.update(
        mapping=mapping["mapping"],
        add_columns=mapping["add_columns"],
        match_on=mapping["match_on"],
        missing_columns=[c for c in mapping["add_columns"] if target.column(c) is None],
        blockers=blockers,
        notes=[],
        action="skip" if blockers else "map_then_copy",
        **preview,
    )


def _count(conn, schema: str, table: str) -> int:
    from psycopg import sql

    query = sql.SQL("SELECT count(*) FROM {}").format(sql.Identifier(schema, table))
    return conn.execute(query).fetchone()[0]
