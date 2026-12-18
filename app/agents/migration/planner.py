
"""Read-only agent: compares source and target and prepares schema remediation."""

from __future__ import annotations

import re
from typing import Any
from urllib.error import URLError

from app.agents.migration.catalog import (
    Table,
    read_routines,
    read_tables,
    server_major_version,
)
from app.agents.migration.connections import source_connection, target_connection
from app.agents.migration.data import analyse_mapping
from app.agents.migration.mapping import (
    ColumnMappingAgent,
    MappingUnavailable,
    check_proposal,
)
from app.agents.migration.planner_rules import is_safe_widening


def compare_table(source: Table, target: Table) -> dict[str, Any]:
    """
    Compare schemas and prepare target-side changes.

    Source column definitions are authoritative for columns that have
    the same name. Existing target rows are not modified by this planner.
    """
    missing: list[str] = []
    blockers: list[str] = []
    notes: list[str] = []
    schema_changes: list[dict[str, Any]] = []

    target_keys = set(target.key_columns)

    for col in source.columns:
        other = target.column(col.name)

        if other is None:
            if col.generated or col.identity:
                blockers.append(
                    f"column {col.name} is identity/generated and missing in target"
                )
            else:
                missing.append(col.name)
            continue

        if col.generated != other.generated:
            blockers.append(
                f"column {col.name}: generated in only one database"
            )
            continue

        if col.type != other.type:
            schema_changes.append(
                {
                    "kind": "alter_type",
                    "column": col.name,
                    "source_type": col.type,
                    "target_type": other.type,
                    "reason": "Align target column type with source column type",
                }
            )

        if other.not_null and not col.not_null:
            schema_changes.append(
                {
                    "kind": "drop_not_null",
                    "column": col.name,
                    "reason": "Source permits NULL values",
                }
            )

        elif col.not_null and not other.not_null:
            # Do not force NOT NULL on a target that may already contain NULLs.
            notes.append(
                f"column {col.name}: target remains nullable; "
                "NOT NULL will require a separate data-integrity check"
            )

    for col in target.columns:
        if source.column(col.name) is not None:
            continue

        if (
            col.not_null
            and col.default is None
            and not col.identity
            and not col.generated
        ):
            if col.name in target_keys:
                blockers.append(
                    f"target-only key column {col.name} has no default or "
                    "source mapping; a valid source key mapping is required"
                )
            else:
                schema_changes.append(
                    {
                        "kind": "drop_not_null",
                        "column": col.name,
                        "reason": (
                            "Column does not exist in source and has no "
                            "default; relax nullability for new migrated rows"
                        ),
                    }
                )
        else:
            notes.append(f"target has additional column {col.name}")

    return {
        "missing_columns": missing,
        "blockers": blockers,
        "notes": notes,
        "schema_changes": schema_changes,
    }


class MigrationPlannerAgent:
    """Checks versions, compares tables and prepares migration decisions."""

    @staticmethod
    def plan(
        schema: str,
        *,
        source_version: str = "14",
        target_version: str = "17",
        approved: dict[str, dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        with source_connection() as src, target_connection() as tgt:
            found = (
                server_major_version(src),
                server_major_version(tgt),
            )

            expected = (
                int(source_version.split(".")[0]),
                int(target_version.split(".")[0]),
            )

            if found != expected:
                raise ValueError(
                    f"Expected PostgreSQL {expected[0]} -> {expected[1]}, "
                    f"but connected servers are {found[0]} -> {found[1]}."
                )

            src_tables = read_tables(src, schema)
            tgt_tables = read_tables(tgt, schema)

            src_routines = read_routines(src, schema)
            tgt_routines = read_routines(tgt, schema)

            tables: list[dict[str, Any]] = []

            for name, table in src_tables.items():
                entry: dict[str, Any] = {
                    "table": name,
                    "exists_in_target": name in tgt_tables,
                    "source_rows": _count(src, schema, name),
                    "target_rows": (
                        _count(tgt, schema, name)
                        if name in tgt_tables
                        else 0
                    ),
                    "has_key": bool(table.key_columns),
                    "missing_columns": [],
                    "blockers": [],
                    "notes": [],
                    "schema_changes": [],
                }

                if table.unsupported:
                    entry["action"] = "skip"
                    entry["blockers"] = [table.unsupported]

                elif name not in tgt_tables:
                    entry["action"] = "create_and_copy"

                else:
                    other = tgt_tables[name]
                    diff = compare_table(table, other)
                    entry.update(diff)

                    if entry["blockers"]:
                        entry["action"] = "skip"

                    elif entry["missing_columns"] or entry["schema_changes"]:
                        entry["action"] = "remediate_schema_then_copy"

                    else:
                        entry["action"] = "copy_new_rows"

                    target_only_columns = [
                        c.name
                        for c in other.columns
                        if table.column(c.name) is None
                    ]

                    # Ask AI to identify renamed columns only when the
                    # source and target structures indicate a possible rename.
                    renamed = bool(
                        entry["missing_columns"] and target_only_columns
                    )

                    if approved is not None:
                        mapping = approved.get(name)
                    elif entry["blockers"] or renamed:
                        mapping = _ask_ai(table, other, entry)
                    else:
                        mapping = None

                    if mapping:
                        _apply_mapping(
                            src,
                            tgt,
                            schema,
                            table,
                            other,
                            mapping,
                            entry,
                        )

                tables.append(entry)

            routines = []

            for signature, routine in src_routines.items():
                if signature not in tgt_routines:
                    action = "create"
                elif (
                    tgt_routines[signature].definition
                    == routine.definition
                ):
                    action = "unchanged"
                else:
                    action = "replace"

                routines.append(
                    {
                        "routine": signature,
                        "kind": routine.kind,
                        "action": action,
                    }
                )

            # Identify routines that may reference renamed columns.
            for entry in tables:
                for pair in entry.get("mapping", []):
                    if pair["source"] == pair["target"]:
                        continue

                    for signature, routine in src_routines.items():
                        definition = routine.definition

                        if (
                            re.search(
                                rf"\b{re.escape(entry['table'])}\b",
                                definition,
                            )
                            and re.search(
                                rf"\b{re.escape(pair['source'])}\b",
                                definition,
                            )
                        ):
                            entry["notes"].append(
                                f"{signature} references source column "
                                f"{pair['source']}, mapped to "
                                f"{pair['target']} in target; review routine"
                            )

            views = [
                row[0]
                for row in src.execute(
                    """
                    SELECT c.relname
                    FROM pg_catalog.pg_class c
                    JOIN pg_catalog.pg_namespace n
                      ON n.oid = c.relnamespace
                    WHERE n.nspname = %s
                      AND c.relkind IN ('v', 'm')
                    ORDER BY 1
                    """,
                    (schema,),
                )
            ]

        return {
            "schema_name": schema,
            "source_server_version": found[0],
            "target_server_version": found[1],
            "tables": tables,
            "routines": routines,
            "not_migrated": (
                [f"view {v}" for v in views]
                + ["grants, ownership, comments, row-level security"]
            ),
        }


def _ask_ai(
    source: Table,
    target: Table,
    entry: dict[str, Any],
) -> dict[str, Any] | None:
    try:
        proposal = ColumnMappingAgent.propose(source, target)
        return check_proposal(source, target, proposal)

    except MappingUnavailable as exc:
        entry["notes"].append(str(exc))

    except (
        URLError,
        OSError,
        ValueError,
        KeyError,
        TypeError,
    ) as exc:
        entry["notes"].append(
            f"AI mapping failed; review the mapping before migration: {exc}"
        )

    return None


def _apply_mapping(
    src,
    tgt,
    schema,
    source,
    target,
    mapping,
    entry,
) -> None:
    blockers = list(mapping["blockers"])

    preview = {
        "rows_to_insert": 0,
        "rows_already_present": 0,
        "conflicting_rows": 0,
    }

    if not blockers:
        preview = analyse_mapping(
            src,
            tgt,
            schema,
            source,
            target,
            mapping,
        )
        blockers = preview.pop("blockers")

    # Preserve earlier planner notes and schema remediation proposals.
    existing_notes = list(entry.get("notes", []))

    entry.update(
        mapping=mapping["mapping"],
        add_columns=mapping["add_columns"],
        match_on=mapping["match_on"],
        missing_columns=[
            c
            for c in mapping["add_columns"]
            if target.column(c) is None
        ],
        blockers=blockers,
        notes=existing_notes,
        action="skip" if blockers else "map_then_copy",
        **preview,
    )


def _count(conn, schema: str, table: str) -> int:
    from psycopg import sql

    query = sql.SQL(
        "SELECT count(*) FROM {}"
    ).format(
        sql.Identifier(schema, table)
    )

    return conn.execute(query).fetchone()[0]
