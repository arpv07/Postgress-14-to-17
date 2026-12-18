"""Agent that finishes the schema after data is loaded: keys, indexes, triggers, sequences."""

from __future__ import annotations

from typing import Any

import psycopg
from psycopg import sql

from app.agents.migration.catalog import read_tables
from app.agents.migration.connections import source_connection, target_connection


class ConstraintAgent:
    @staticmethod
    def run(schema: str, structure: list[dict[str, Any]]) -> dict[str, Any]:
        # Mapped tables keep the keys, indexes and triggers PG 17 already has.
        blocked = {t["table"] for t in structure if t["status"] in {"blocked", "mapped"}}
        added = {t["table"]: t["columns_added"] for t in structure}
        applied: list[str] = []
        failed: list[dict[str, str]] = []

        with source_connection() as src, target_connection() as tgt:
            source, target = read_tables(src, schema), read_tables(tgt, schema)

            def attempt(label: str, statement: sql.Composable | str) -> None:
                try:
                    with tgt.transaction():  # savepoint
                        tgt.execute(statement.encode() if isinstance(statement, str) else statement)
                    applied.append(label)
                except psycopg.Error as exc:
                    failed.append({"object": label, "error": exc.diag.message_primary or str(exc)})

            usable = [t for n, t in source.items() if n not in blocked and n in target]

            # Columns added to existing tables: restore default and NOT NULL.
            
            # Apply defaults, but never backfill existing target rows.
            # A NOT NULL constraint is applied only when all existing
            # target rows already satisfy it.
            for table in usable:
                for name in added.get(table.name, []):
                    column = table.column(name)

                    alter = sql.SQL(
                        "ALTER TABLE {} ALTER COLUMN {} "
                    ).format(
                        sql.Identifier(schema, table.name),
                        sql.Identifier(name),
                    )

                    if column.default is not None:
                        attempt(
                            f"default {table.name}.{name}",
                            alter + sql.SQL(
                                "SET DEFAULT " + column.default
                            ),
                        )

                    if column.not_null:
                        try:
                            null_count = tgt.execute(
                                sql.SQL(
                                    """
                                    SELECT count(*)
                                    FROM {}
                                    WHERE {} IS NULL
                                    """
                                ).format(
                                    sql.Identifier(schema, table.name),
                                    sql.Identifier(name),
                                )
                            ).fetchone()[0]

                            if null_count:
                                failed.append(
                                    {
                                        "object": (
                                            f"not null {table.name}.{name}"
                                        ),
                                        "error": (
                                            f"{null_count} existing target "
                                            "row(s) contain NULL. "
                                            "NOT NULL was not applied; "
                                            "existing rows were not modified."
                                        ),
                                    }
                                )
                            else:
                                attempt(
                                    f"not null {table.name}.{name}",
                                    alter + sql.SQL("SET NOT NULL"),
                                )

                        except psycopg.Error as exc:
                            failed.append(
                                {
                                    "object": (
                                        f"not null {table.name}.{name}"
                                    ),
                                    "error": (
                                        exc.diag.message_primary
                                        or str(exc)
                                    ),
                                }
                            )

            # Primary keys and unique constraints first, foreign keys last.
            order = {"p": 0, "u": 1, "x": 2, "c": 3, "f": 4}
            constraints = sorted(
                ((t, c) for t in usable for c in t.constraints), key=lambda pair: order[pair[1].kind]
            )
            for table, con in constraints:
                existing = target[table.name].constraints
                if any(e.definition == con.definition or e.name == con.name for e in existing):
                    continue
                attempt(
                    f"constraint {table.name}.{con.name}",
                    sql.SQL("ALTER TABLE {} ADD CONSTRAINT {} ").format(
                        sql.Identifier(schema, table.name), sql.Identifier(con.name)
                    )
                    + sql.SQL(con.definition),
                )

            _indexes(src, tgt, schema, {t.name for t in usable}, attempt)
            _sequence_values(src, tgt, schema, attempt)
            _triggers(src, tgt, schema, {t.name for t in usable}, attempt)

        return {"applied": applied, "failed": failed}


def _indexes(src, tgt, schema, tables, attempt) -> None:
    query = """
        SELECT t.relname, i.relname, pg_get_indexdef(i.oid)
        FROM pg_index x
        JOIN pg_class i ON i.oid = x.indexrelid
        JOIN pg_class t ON t.oid = x.indrelid
        JOIN pg_namespace n ON n.oid = t.relnamespace
        WHERE n.nspname = %s
          AND NOT EXISTS (SELECT 1 FROM pg_constraint c WHERE c.conindid = i.oid AND c.contype IN ('p', 'u', 'x'))
    """
    existing = {row[1] for row in tgt.execute(query, (schema,)).fetchall()}
    for table, name, definition in src.execute(query, (schema,)).fetchall():
        if table in tables and name not in existing:
            attempt(f"index {name}", definition)


def _triggers(src, tgt, schema, tables, attempt) -> None:
    query = """
        SELECT c.relname, t.tgname, pg_get_triggerdef(t.oid)
        FROM pg_trigger t
        JOIN pg_class c ON c.oid = t.tgrelid
        JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname = %s AND NOT t.tgisinternal
    """
    existing = {(row[0], row[1]) for row in tgt.execute(query, (schema,)).fetchall()}
    for table, name, definition in src.execute(query, (schema,)).fetchall():
        if table in tables and (table, name) not in existing:
            attempt(f"trigger {table}.{name}", definition)


def _sequence_values(src, tgt, schema, attempt) -> None:
    """Move target sequences forward so new inserts do not collide. Never backwards."""
    query = """
        SELECT c.relname, s.seqincrement
        FROM pg_sequence s
        JOIN pg_class c ON c.oid = s.seqrelid
        JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname = %s
    """
    existing = {row[0] for row in tgt.execute(query, (schema,)).fetchall()}
    for name, increment in src.execute(query, (schema,)).fetchall():
        if name not in existing:
            continue
        ident = sql.Identifier(schema, name)
        read = sql.SQL("SELECT last_value, is_called FROM {}").format(ident)
        source_state = src.execute(read).fetchone()
        target_state = tgt.execute(read).fetchone()
        pick = max if increment > 0 else min
        # An unused sequence still has its start value pending, so (value, is_called) orders correctly.
        value, is_called = pick(source_state, target_state, key=lambda s: (s[0], s[1] if increment > 0 else not s[1]))
        if (value, is_called) != tuple(target_state):
            attempt(
                f"sequence {name}",
                sql.SQL("SELECT pg_catalog.setval({}::pg_catalog.regclass, {}, {})").format(
                    sql.Literal(ident.as_string(tgt)), sql.Literal(value), sql.Literal(is_called)
                ),
            )
