"""Agent that migrates stored procedures and functions."""

from __future__ import annotations

from typing import Any

import psycopg
from psycopg import sql

from app.agents.migration.catalog import read_routines
from app.agents.migration.connections import source_connection, target_connection


class StoredProcedureAgent:
    """Creates or replaces routines in PG 17. One failing routine does not stop the rest.

    It runs before the table agents so column defaults can call these functions.
    A routine that needs a table to exist first is reported as "deferred" and
    retried by TableStructureAgent.
    """

    @classmethod
    def run(cls, schema: str) -> dict[str, Any]:
        with source_connection() as src, target_connection() as tgt:
            prepare_schema(src, tgt, schema)
            results = cls.apply(src, tgt, schema, only=None, final=False)
        return {"routines": results}

    @staticmethod
    def apply(
        src: psycopg.Connection,
        tgt: psycopg.Connection,
        schema: str,
        *,
        only: set[str] | None,
        final: bool,
    ) -> list[dict[str, Any]]:
        source = read_routines(src, schema)
        existing = read_routines(tgt, schema)
        tgt.execute("SET LOCAL check_function_bodies = off")

        results: list[dict[str, Any]] = []
        pending = []
        for signature, routine in source.items():
            if only is not None and signature not in only:
                continue
            if signature in existing and existing[signature].definition == routine.definition:
                results.append({"routine": signature, "kind": routine.kind, "status": "unchanged"})
            else:
                pending.append(routine)

        # Repeat while progress is made, so routines that depend on each other resolve.
        errors: dict[str, str] = {}
        while pending:
            still_pending = []
            for routine in pending:
                try:
                    with tgt.transaction():  # savepoint
                        tgt.execute(routine.definition.encode())
                except psycopg.Error as exc:
                    errors[routine.signature] = exc.diag.message_primary or str(exc)
                    still_pending.append(routine)
                    continue
                status = "replaced" if routine.signature in existing else "created"
                results.append({"routine": routine.signature, "kind": routine.kind, "status": status})
            if len(still_pending) == len(pending):
                break
            pending = still_pending

        for routine in pending:
            results.append(
                {
                    "routine": routine.signature,
                    "kind": routine.kind,
                    "status": "failed" if final else "deferred",
                    "error": errors[routine.signature],
                }
            )
        return results


def prepare_schema(src: psycopg.Connection, tgt: psycopg.Connection, schema: str) -> None:
    """Schema, extensions, enum and domain types that routines and tables rely on."""
    tgt.execute(sql.SQL("CREATE SCHEMA IF NOT EXISTS {}").format(sql.Identifier(schema)))

    for name, ext_schema in src.execute(
        "SELECT e.extname, n.nspname FROM pg_extension e "
        "JOIN pg_namespace n ON n.oid = e.extnamespace WHERE e.extname <> 'plpgsql'"
    ).fetchall():
        tgt.execute(sql.SQL("CREATE SCHEMA IF NOT EXISTS {}").format(sql.Identifier(ext_schema)))
        tgt.execute(
            sql.SQL("CREATE EXTENSION IF NOT EXISTS {} SCHEMA {}").format(
                sql.Identifier(name), sql.Identifier(ext_schema)
            )
        )

    existing = {
        r[0]
        for r in tgt.execute(
            "SELECT t.typname FROM pg_type t JOIN pg_namespace n ON n.oid = t.typnamespace WHERE n.nspname = %s",
            (schema,),
        ).fetchall()
    }

    for name, labels in src.execute(
        "SELECT t.typname, array_agg(e.enumlabel::text ORDER BY e.enumsortorder) "
        "FROM pg_type t JOIN pg_enum e ON e.enumtypid = t.oid "
        "JOIN pg_namespace n ON n.oid = t.typnamespace WHERE n.nspname = %s GROUP BY t.typname",
        (schema,),
    ).fetchall():
        if name not in existing:
            tgt.execute(
                sql.SQL("CREATE TYPE {} AS ENUM ({})").format(
                    sql.Identifier(schema, name), sql.SQL(", ").join(map(sql.Literal, labels))
                )
            )

    for name, base, not_null, default, checks in src.execute(
        "SELECT t.typname, format_type(t.typbasetype, t.typtypmod), t.typnotnull, t.typdefault, "
        "ARRAY(SELECT pg_get_constraintdef(c.oid) FROM pg_constraint c "
        "      WHERE c.contypid = t.oid AND c.contype = 'c') "
        "FROM pg_type t JOIN pg_namespace n ON n.oid = t.typnamespace "
        "WHERE n.nspname = %s AND t.typtype = 'd' ORDER BY t.oid",
        (schema,),
    ).fetchall():
        if name in existing:
            continue
        parts = [f"AS {base}"]
        if default is not None:
            parts.append(f"DEFAULT {default}")
        if not_null:
            parts.append("NOT NULL")
        parts.extend(checks)
        tgt.execute(
            sql.SQL("CREATE DOMAIN {} {}").format(sql.Identifier(schema, name), sql.SQL(" ".join(parts)))
        )
