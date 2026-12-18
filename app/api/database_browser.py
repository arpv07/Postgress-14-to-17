from __future__ import annotations

from typing import Any, Literal

import psycopg
from fastapi import APIRouter, HTTPException, Query, status
from psycopg import sql

from app.agents.migration.catalog import read_routines
from app.agents.migration.connections import source_connection, target_connection


router = APIRouter(prefix="/database-browser", tags=["Database Browser"])


def _snapshot(conn: psycopg.Connection, schema_name: str) -> dict[str, Any]:
    database_name, server_version = conn.execute(
        "SELECT current_database(), current_setting('server_version')"
    ).fetchone()
    schema_exists = conn.execute(
        "SELECT EXISTS (SELECT 1 FROM pg_catalog.pg_namespace WHERE nspname = %s)",
        (schema_name,),
    ).fetchone()[0]

    tables: dict[str, dict[str, Any]] = {}
    views: list[dict[str, Any]] = []

    relations = conn.execute(
        """
        SELECT c.oid, c.relname, c.relkind,
               GREATEST(COALESCE(s.n_live_tup, 0), COALESCE(c.reltuples, 0))::bigint
        FROM pg_catalog.pg_class c
        JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
        LEFT JOIN pg_catalog.pg_stat_all_tables s ON s.relid = c.oid
        WHERE n.nspname = %s AND c.relkind IN ('r', 'p', 'v', 'm')
          AND NOT c.relispartition
        ORDER BY c.relkind, c.relname
        """,
        (schema_name,),
    ).fetchall()
    table_oids = [row[0] for row in relations if row[2] in {"r", "p"}]

    for oid, name, kind, estimated_rows in relations:
        if kind in {"r", "p"}:
            tables[name] = {
                "name": name,
                "kind": "partitioned table" if kind == "p" else "table",
                "estimated_rows": int(estimated_rows),
                "columns": [],
            }
        else:
            views.append(
                {
                    "name": name,
                    "kind": "materialized view" if kind == "m" else "view",
                    "definition": conn.execute(
                        "SELECT pg_catalog.pg_get_viewdef(%s, true)",
                        (oid,),
                    ).fetchone()[0],
                }
            )

    if table_oids:
        column_rows = conn.execute(
            """
            SELECT c.relname, a.attname,
                   pg_catalog.format_type(a.atttypid, a.atttypmod),
                   NOT a.attnotnull,
                   pg_catalog.pg_get_expr(d.adbin, d.adrelid),
                   EXISTS (
                       SELECT 1
                       FROM pg_catalog.pg_constraint con
                       WHERE con.conrelid = c.oid
                         AND con.contype = 'p'
                         AND a.attnum = ANY(con.conkey)
                   )
            FROM pg_catalog.pg_attribute a
            JOIN pg_catalog.pg_class c ON c.oid = a.attrelid
            JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
            LEFT JOIN pg_catalog.pg_attrdef d
              ON d.adrelid = c.oid AND d.adnum = a.attnum
            WHERE n.nspname = %s AND c.oid = ANY(%s)
              AND a.attnum > 0 AND NOT a.attisdropped
            ORDER BY c.relname, a.attnum
            """,
            (schema_name, table_oids),
        ).fetchall()
        for table_name, name, type_name, nullable, default, primary_key in column_rows:
            tables[table_name]["columns"].append(
                {
                    "name": name,
                    "type": type_name,
                    "nullable": nullable,
                    "default": default,
                    "primary_key": primary_key,
                }
            )

    routines = [
        {
            "signature": routine.signature,
            "kind": routine.kind,
            "definition": routine.definition,
        }
        for routine in read_routines(conn, schema_name).values()
    ]

    constraints = [
        {"table": table, "name": name, "kind": kind, "definition": definition}
        for table, name, kind, definition in conn.execute(
            """
            SELECT c.relname, con.conname, con.contype::text,
                   pg_catalog.pg_get_constraintdef(con.oid)
            FROM pg_catalog.pg_constraint con
            JOIN pg_catalog.pg_class c ON c.oid = con.conrelid
            JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
            WHERE n.nspname = %s
            ORDER BY c.relname, con.conname
            """,
            (schema_name,),
        ).fetchall()
    ]
    indexes = [
        {"table": table, "name": name, "definition": definition}
        for table, name, definition in conn.execute(
            """
            SELECT t.relname, i.relname, pg_catalog.pg_get_indexdef(i.oid)
            FROM pg_catalog.pg_index x
            JOIN pg_catalog.pg_class i ON i.oid = x.indexrelid
            JOIN pg_catalog.pg_class t ON t.oid = x.indrelid
            JOIN pg_catalog.pg_namespace n ON n.oid = t.relnamespace
            WHERE n.nspname = %s
            ORDER BY t.relname, i.relname
            """,
            (schema_name,),
        ).fetchall()
    ]
    triggers = [
        {"table": table, "name": name, "definition": definition}
        for table, name, definition in conn.execute(
            """
            SELECT c.relname, t.tgname, pg_catalog.pg_get_triggerdef(t.oid)
            FROM pg_catalog.pg_trigger t
            JOIN pg_catalog.pg_class c ON c.oid = t.tgrelid
            JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
            WHERE n.nspname = %s AND NOT t.tgisinternal
            ORDER BY c.relname, t.tgname
            """,
            (schema_name,),
        ).fetchall()
    ]
    sequences = [
        row[0]
        for row in conn.execute(
            """
            SELECT c.relname
            FROM pg_catalog.pg_class c
            JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
            WHERE n.nspname = %s AND c.relkind = 'S'
            ORDER BY c.relname
            """,
            (schema_name,),
        ).fetchall()
    ]
    types = [
        {"name": name, "kind": "enum" if kind == "e" else "domain"}
        for name, kind in conn.execute(
            """
            SELECT t.typname, t.typtype::text
            FROM pg_catalog.pg_type t
            JOIN pg_catalog.pg_namespace n ON n.oid = t.typnamespace
            WHERE n.nspname = %s AND t.typtype IN ('e', 'd')
            ORDER BY t.typname
            """,
            (schema_name,),
        ).fetchall()
    ]
    extensions = [
        {"name": name, "version": version}
        for name, version in conn.execute(
            """
            SELECT e.extname, e.extversion
            FROM pg_catalog.pg_extension e
            JOIN pg_catalog.pg_namespace n ON n.oid = e.extnamespace
            WHERE n.nspname = %s
            ORDER BY e.extname
            """,
            (schema_name,),
        ).fetchall()
    ]

    return {
        "database_name": database_name,
        "server_version": server_version,
        "schema_name": schema_name,
        "schema_exists": schema_exists,
        "tables": list(tables.values()),
        "views": views,
        "routines": routines,
        "constraints": constraints,
        "indexes": indexes,
        "triggers": triggers,
        "sequences": sequences,
        "types": types,
        "extensions": extensions,
    }


@router.get("/overview")
def get_database_overview(
    schema_name: str = Query(default="public", min_length=1, max_length=63),
) -> dict[str, Any]:
    """Return read-only object inventories for both configured PostgreSQL databases."""
    try:
        with source_connection() as source, target_connection(read_only=True) as target:
            return {
                "schema_name": schema_name,
                "source": _snapshot(source, schema_name),
                "target": _snapshot(target, schema_name),
            }
    except (psycopg.Error, ValueError) as exc:
        detail = (
            getattr(getattr(exc, "diag", None), "message_primary", None)
            if isinstance(exc, psycopg.Error)
            else str(exc)
        )
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=f"Unable to inspect configured databases: {detail or exc}",
        ) from exc


@router.get("/rows")
def get_table_rows(
    side: Literal["source", "target"],
    schema_name: str = Query(default="public", min_length=1, max_length=63),
    table_name: str = Query(min_length=1, max_length=63),
    limit: int = Query(default=25, ge=1, le=50),
    offset: int = Query(default=0, ge=0, le=1_000_000),
) -> dict[str, Any]:
    """Return a bounded, read-only page of table rows and its exact row count."""
    connection = source_connection if side == "source" else lambda: target_connection(read_only=True)

    try:
        with connection() as conn:
            relation = conn.execute(
                """
                SELECT c.oid, c.relkind
                FROM pg_catalog.pg_class c
                JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
                WHERE n.nspname = %s AND c.relname = %s
                  AND c.relkind IN ('r', 'p')
                """,
                (schema_name, table_name),
            ).fetchone()
            if relation is None:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail=f"Table {schema_name}.{table_name} was not found.",
                )

            oid, relation_kind = relation
            qualified_table = sql.Identifier(schema_name, table_name)
            count = conn.execute(
                sql.SQL("SELECT count(*) FROM {}").format(qualified_table)
            ).fetchone()[0]
            columns = [
                row[0]
                for row in conn.execute(
                    """
                    SELECT a.attname
                    FROM pg_catalog.pg_attribute a
                    WHERE a.attrelid = %s AND a.attnum > 0 AND NOT a.attisdropped
                    ORDER BY a.attnum
                    """,
                    (oid,),
                ).fetchall()
            ]
            primary_key = conn.execute(
                """
                SELECT a.attname
                FROM pg_catalog.pg_index i
                CROSS JOIN LATERAL unnest(i.indkey) WITH ORDINALITY k(attnum, ordinality)
                JOIN pg_catalog.pg_attribute a
                  ON a.attrelid = i.indrelid AND a.attnum = k.attnum
                WHERE i.indrelid = %s AND i.indisprimary
                ORDER BY k.ordinality
                """,
                (oid,),
            ).fetchall()
            if primary_key:
                ordering = sql.SQL(", ").join(sql.Identifier(row[0]) for row in primary_key)
            elif relation_kind == "p":
                ordering = sql.SQL("tableoid, ctid")
            else:
                ordering = sql.SQL("ctid")

            rows = conn.execute(
                sql.SQL(
                    """
                    SELECT to_jsonb(row_data)
                    FROM (
                        SELECT * FROM {}
                        ORDER BY {}
                        LIMIT %s OFFSET %s
                    ) AS row_data
                    """
                ).format(qualified_table, ordering),
                (limit, offset),
            ).fetchall()
            database_name = conn.execute("SELECT current_database()").fetchone()[0]
            return {
                "side": side,
                "database_name": database_name,
                "schema_name": schema_name,
                "table_name": table_name,
                "columns": columns,
                "rows": [row[0] for row in rows],
                "total_rows": count,
                "limit": limit,
                "offset": offset,
            }
    except HTTPException:
        raise
    except (psycopg.Error, ValueError) as exc:
        detail = (
            getattr(getattr(exc, "diag", None), "message_primary", None)
            if isinstance(exc, psycopg.Error)
            else str(exc)
        )
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=f"Unable to read {side} database: {detail or exc}",
        ) from exc
