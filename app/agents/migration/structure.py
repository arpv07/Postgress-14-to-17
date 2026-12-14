"""Agent that makes sure every table exists in PG 17 with the needed columns."""

from __future__ import annotations

from typing import Any

import psycopg
from psycopg import sql

from app.agents.migration.catalog import Column, Table, read_tables
from app.agents.migration.connections import source_connection, target_connection
from app.agents.migration.planner import compare_table
from app.agents.migration.procedures import StoredProcedureAgent, prepare_schema


class TableStructureAgent:
    """Table missing -> create it. Table present -> compare, add missing columns or block."""

    @staticmethod
    def run(
        schema: str,
        deferred_routines: set[str],
        planned: dict[str, dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        planned = planned or {}
        with source_connection() as src, target_connection() as tgt:
            prepare_schema(src, tgt, schema)
            source, target = read_tables(src, schema), read_tables(tgt, schema)
            # A mapped table keeps the target's own sequences.
            mapped = {n for n, d in planned.items() if d.get("action") == "map_then_copy"}
            _create_sequences(src, tgt, schema, mapped)

            results: list[dict[str, Any]] = []
            for name, table in source.items():
                entry: dict[str, Any] = {"table": name, "columns_added": [], "blockers": []}
                results.append(entry)
                if table.unsupported:
                    entry.update(status="blocked", blockers=[table.unsupported])
                    continue
                try:
                    with tgt.transaction():  # savepoint per table
                        if name not in target:
                            _create_table(tgt, schema, table)
                            entry["status"] = "created"
                            continue
                        decision = planned.get(name, {})
                        if decision.get("action") == "skip":
                            entry.update(status="blocked", blockers=decision["blockers"])
                            continue
                        if decision.get("action") == "map_then_copy":
                            # The target keeps its structure; only unmatched source columns are added.
                            diff = {"blockers": [], "missing_columns": decision["missing_columns"]}
                        else:
                            diff = compare_table(table, target[name])
                        if diff["blockers"]:
                            entry.update(status="blocked", blockers=diff["blockers"])
                            continue
                        for column_name in diff["missing_columns"]:
                            # Added nullable and without a default so the data agent can
                            # backfill real values; ConstraintAgent applies both afterwards.
                            column = table.column(column_name)
                            tgt.execute(
                                sql.SQL("ALTER TABLE {} ADD COLUMN {} {}").format(
                                    sql.Identifier(schema, name),
                                    sql.Identifier(column.name),
                                    sql.SQL(column.type),
                                )
                            )
                            entry["columns_added"].append(column.name)
                        entry["status"] = "columns_added" if entry["columns_added"] else "matched"
                        if decision.get("action") == "map_then_copy":
                            entry["status"] = "mapped"
                except psycopg.Error as exc:
                    entry.update(
                        status="blocked",
                        columns_added=[],
                        blockers=[exc.diag.message_primary or str(exc)],
                    )

            _own_sequences(src, tgt, schema, {r["table"] for r in results if r["status"] == "mapped"})
            routines = (
                StoredProcedureAgent.apply(src, tgt, schema, only=deferred_routines, final=True)
                if deferred_routines
                else []
            )
        return {"tables": results, "retried_routines": routines}


def _column_sql(column: Column) -> sql.Composable:
    parts: list[sql.Composable] = [sql.Identifier(column.name), sql.SQL(column.type)]
    if column.collation:
        parts.append(sql.SQL("COLLATE " + column.collation))
    if column.generated:
        parts.append(sql.SQL(f"GENERATED ALWAYS AS ({column.default}) STORED"))
    elif column.identity:
        mode = "ALWAYS" if column.identity == "a" else "BY DEFAULT"
        parts.append(sql.SQL(f"GENERATED {mode} AS IDENTITY"))
    elif column.default is not None:
        parts.append(sql.SQL("DEFAULT " + column.default))
    if column.not_null:
        parts.append(sql.SQL("NOT NULL"))
    return sql.SQL(" ").join(parts)


def _create_table(tgt: psycopg.Connection, schema: str, table: Table) -> None:
    tgt.execute(
        sql.SQL("CREATE TABLE {} ({})").format(
            sql.Identifier(schema, table.name),
            sql.SQL(", ").join(_column_sql(c) for c in table.columns),
        )
    )


def _create_sequences(src: psycopg.Connection, tgt: psycopg.Connection, schema: str, skip: set[str]) -> None:
    """Standalone and serial sequences. Identity sequences come with their column."""
    rows = src.execute(
        """
        SELECT c.relname, format_type(s.seqtypid, NULL), s.seqincrement, s.seqmin, s.seqmax,
               s.seqstart, s.seqcache, s.seqcycle,
               (SELECT t.relname FROM pg_depend d JOIN pg_class t ON t.oid = d.refobjid
                WHERE d.classid = 'pg_class'::regclass AND d.objid = c.oid AND d.deptype = 'a' LIMIT 1)
        FROM pg_sequence s
        JOIN pg_class c ON c.oid = s.seqrelid
        JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname = %s
          AND NOT EXISTS (SELECT 1 FROM pg_depend d
                          WHERE d.classid = 'pg_class'::regclass AND d.objid = c.oid AND d.deptype IN ('i', 'e'))
        """,
        (schema,),
    ).fetchall()
    for name, data_type, increment, minimum, maximum, start, cache, cycle, owner in rows:
        if owner in skip:
            continue
        tgt.execute(
            sql.SQL(
                "CREATE SEQUENCE IF NOT EXISTS {} AS {} INCREMENT BY {} MINVALUE {} MAXVALUE {} "
                "START WITH {} CACHE {} {}"
            ).format(
                sql.Identifier(schema, name),
                sql.SQL(data_type),
                *map(sql.Literal, (increment, minimum, maximum, start, cache)),
                sql.SQL("CYCLE" if cycle else "NO CYCLE"),
            )
        )


def _own_sequences(src: psycopg.Connection, tgt: psycopg.Connection, schema: str, skip: set[str]) -> None:
    rows = src.execute(
        """
        SELECT s.relname, t.relname, a.attname
        FROM pg_depend d
        JOIN pg_class s ON s.oid = d.objid AND s.relkind = 'S'
        JOIN pg_class t ON t.oid = d.refobjid
        JOIN pg_attribute a ON a.attrelid = t.oid AND a.attnum = d.refobjsubid
        JOIN pg_namespace n ON n.oid = s.relnamespace
        WHERE n.nspname = %s AND d.deptype = 'a' AND d.classid = 'pg_class'::regclass
        """,
        (schema,),
    ).fetchall()
    for sequence, table, column in rows:
        if table in skip:
            continue
        try:
            with tgt.transaction():
                tgt.execute(
                    sql.SQL("ALTER SEQUENCE {} OWNED BY {}").format(
                        sql.Identifier(schema, sequence), sql.Identifier(schema, table, column)
                    )
                )
        except psycopg.Error:
            pass  # the table or column was blocked; already reported above
