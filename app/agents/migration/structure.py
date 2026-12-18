
"""Agent that creates tables and applies approved target-side schema changes."""

from __future__ import annotations

from typing import Any

import psycopg
from psycopg import sql

from app.agents.migration.catalog import Column, Table, read_tables
from app.agents.migration.connections import (
    source_connection,
    target_connection,
)
from app.agents.migration.procedures import (
    StoredProcedureAgent,
    prepare_schema,
)


class TableStructureAgent:
    """Create missing tables and remediate existing target table structures."""

    @staticmethod
    def run(
        schema: str,
        deferred_routines: set[str],
        planned: dict[str, dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        planned = planned or {}

        with source_connection() as src, target_connection() as tgt:
            prepare_schema(src, tgt, schema)

            source = read_tables(src, schema)
            target = read_tables(tgt, schema)

            mapped = {
                name
                for name, decision in planned.items()
                if decision.get("action") == "map_then_copy"
            }

            _create_sequences(src, tgt, schema, mapped)

            results: list[dict[str, Any]] = []

            for name, source_table in source.items():
                decision = planned.get(name, {})

                entry: dict[str, Any] = {
                    "table": name,
                    "columns_added": [],
                    "schema_changes_applied": [],
                    "blockers": [],
                }

                results.append(entry)

                if source_table.unsupported:
                    entry.update(
                        status="blocked",
                        blockers=[source_table.unsupported],
                    )
                    continue

                try:
                    with tgt.transaction():
                        if name not in target:
                            _create_table(
                                tgt,
                                schema,
                                source_table,
                            )

                            entry["status"] = "created"
                            continue

                        if decision.get("action") == "skip":
                            entry.update(
                                status="blocked",
                                blockers=decision.get("blockers", []),
                            )
                            continue

                        target_table = target[name]

                        # Apply only schema changes present in the reviewed
                        # migration plan.
                        for change in decision.get(
                            "schema_changes", []
                        ):
                            _apply_schema_change(
                                tgt,
                                schema,
                                name,
                                target_table,
                                change,
                            )

                            entry[
                                "schema_changes_applied"
                            ].append(change)

                        # Re-read target metadata after ALTER TABLE.
                        target_table = read_tables(tgt, schema)[name]

                        # Add source columns that are genuinely missing.
                        if decision.get("action") == "map_then_copy":
                            missing_columns = decision.get(
                                "missing_columns", []
                            )
                        else:
                            missing_columns = [
                                c.name
                                for c in source_table.columns
                                if target_table.column(c.name) is None
                            ]

                        for column_name in missing_columns:
                            column = source_table.column(column_name)

                            if column is None:
                                raise ValueError(
                                    f"Source column {column_name} "
                                    "does not exist."
                                )

                            # Add as nullable first. Do not backfill
                            # existing target rows.
                            tgt.execute(
                                sql.SQL(
                                    "ALTER TABLE {} ADD COLUMN {} {}"
                                ).format(
                                    sql.Identifier(schema, name),
                                    sql.Identifier(column.name),
                                    sql.SQL(column.type),
                                )
                            )

                            entry["columns_added"].append(
                                column.name
                            )

                        if decision.get("action") == "map_then_copy":
                            entry["status"] = "mapped"

                        elif (
                            entry["schema_changes_applied"]
                            or entry["columns_added"]
                        ):
                            entry["status"] = "remediated"

                        else:
                            entry["status"] = "matched"

                except (psycopg.Error, ValueError) as exc:
                    message = (
                        exc.diag.message_primary
                        if isinstance(exc, psycopg.Error)
                        else str(exc)
                    )

                    entry.update(
                        status="blocked",
                        columns_added=[],
                        schema_changes_applied=[],
                        blockers=[message or str(exc)],
                    )

            _own_sequences(
                src,
                tgt,
                schema,
                {
                    result["table"]
                    for result in results
                    if result["status"] == "mapped"
                },
            )

            routines = (
                StoredProcedureAgent.apply(
                    src,
                    tgt,
                    schema,
                    only=deferred_routines,
                    final=True,
                )
                if deferred_routines
                else []
            )

        return {
            "tables": results,
            "retried_routines": routines,
        }


def _apply_schema_change(
    tgt: psycopg.Connection,
    schema: str,
    table_name: str,
    target_table: Table,
    change: dict[str, Any],
) -> None:
    """Apply one approved schema change without silently losing target values."""

    kind = change["kind"]
    column_name = change["column"]

    column = target_table.column(column_name)

    if column is None:
        raise ValueError(
            f"Cannot remediate {table_name}.{column_name}: "
            "target column does not exist."
        )

    table_id = sql.Identifier(schema, table_name)
    column_id = sql.Identifier(column_name)

    if kind == "drop_not_null":
        if column.not_null:
            tgt.execute(
                sql.SQL(
                    "ALTER TABLE {} ALTER COLUMN {} DROP NOT NULL"
                ).format(
                    table_id,
                    column_id,
                )
            )
        return

    if kind == "alter_type":
        source_type = change["source_type"]
        target_type = change["target_type"]

        if source_type == target_type:
            return

        # Check whether every existing non-NULL target value can be
        # converted to the source type and back without changing value.
        #
        # The comparison is performed in the original target type.
        round_trip = sql.SQL(
            """
            SELECT EXISTS (
                SELECT 1
                FROM {table}
                WHERE {column} IS NOT NULL
                  AND (
                      (({column})::{source_type})::{target_type}
                  ) IS DISTINCT FROM {column}
            )
            """
        ).format(
            table=table_id,
            column=column_id,
            source_type=sql.SQL(source_type),
            target_type=sql.SQL(target_type),
        )

        try:
            lossy = tgt.execute(round_trip).fetchone()[0]
        except psycopg.Error as exc:
            raise ValueError(
                f"Cannot safely convert {table_name}.{column_name} "
                f"from {target_type} to {source_type}: "
                f"{exc.diag.message_primary or exc}"
            ) from exc

        if lossy:
            raise ValueError(
                f"Type conversion rejected for {table_name}.{column_name}: "
                "at least one existing target value would change. "
                "Manual remediation is required."
            )

        tgt.execute(
            sql.SQL(
                """
                ALTER TABLE {} ALTER COLUMN {}
                TYPE {} USING {}::{}
                """
            ).format(
                table_id,
                column_id,
                sql.SQL(source_type),
                column_id,
                sql.SQL(source_type),
            )
        )
        return

    raise ValueError(
        f"Unsupported schema change type: {kind}"
    )


def _column_sql(column: Column) -> sql.Composable:
    parts: list[sql.Composable] = [
        sql.Identifier(column.name),
        sql.SQL(column.type),
    ]

    if column.collation:
        parts.append(
            sql.SQL("COLLATE " + column.collation)
        )

    if column.generated:
        parts.append(
            sql.SQL(
                f"GENERATED ALWAYS AS ({column.default}) STORED"
            )
        )

    elif column.identity:
        mode = (
            "ALWAYS"
            if column.identity == "a"
            else "BY DEFAULT"
        )

        parts.append(
            sql.SQL(
                f"GENERATED {mode} AS IDENTITY"
            )
        )

    elif column.default is not None:
        parts.append(
            sql.SQL("DEFAULT " + column.default)
        )

    if column.not_null:
        parts.append(sql.SQL("NOT NULL"))

    return sql.SQL(" ").join(parts)


def _create_table(
    tgt: psycopg.Connection,
    schema: str,
    table: Table,
) -> None:
    tgt.execute(
        sql.SQL("CREATE TABLE {} ({})").format(
            sql.Identifier(schema, table.name),
            sql.SQL(", ").join(
                _column_sql(column)
                for column in table.columns
            ),
        )
    )


def _create_sequences(
    src: psycopg.Connection,
    tgt: psycopg.Connection,
    schema: str,
    skip: set[str],
) -> None:
    """Create standalone and serial sequences. Identity sequences come with columns."""

    rows = src.execute(
        """
        SELECT c.relname,
               format_type(s.seqtypid, NULL),
               s.seqincrement,
               s.seqmin,
               s.seqmax,
               s.seqstart,
               s.seqcache,
               s.seqcycle,
               (
                   SELECT t.relname
                   FROM pg_depend d
                   JOIN pg_class t
                     ON t.oid = d.refobjid
                   WHERE d.classid = 'pg_class'::regclass
                     AND d.objid = c.oid
                     AND d.deptype = 'a'
                   LIMIT 1
               )
        FROM pg_sequence s
        JOIN pg_class c
          ON c.oid = s.seqrelid
        JOIN pg_namespace n
          ON n.oid = c.relnamespace
        WHERE n.nspname = %s
          AND NOT EXISTS (
              SELECT 1
              FROM pg_depend d
              WHERE d.classid = 'pg_class'::regclass
                AND d.objid = c.oid
                AND d.deptype IN ('i', 'e')
          )
        """,
        (schema,),
    ).fetchall()

    for (
        name,
        data_type,
        increment,
        minimum,
        maximum,
        start,
        cache,
        cycle,
        owner,
    ) in rows:
        if owner in skip:
            continue

        tgt.execute(
            sql.SQL(
                """
                CREATE SEQUENCE IF NOT EXISTS {}
                AS {}
                INCREMENT BY {}
                MINVALUE {}
                MAXVALUE {}
                START WITH {}
                CACHE {}
                {}
                """
            ).format(
                sql.Identifier(schema, name),
                sql.SQL(data_type),
                *map(
                    sql.Literal,
                    (
                        increment,
                        minimum,
                        maximum,
                        start,
                        cache,
                    ),
                ),
                sql.SQL(
                    "CYCLE" if cycle else "NO CYCLE"
                ),
            )
        )


def _own_sequences(
    src: psycopg.Connection,
    tgt: psycopg.Connection,
    schema: str,
    skip: set[str],
) -> None:
    rows = src.execute(
        """
        SELECT s.relname, t.relname, a.attname
        FROM pg_depend d
        JOIN pg_class s
          ON s.oid = d.objid
         AND s.relkind = 'S'
        JOIN pg_class t
          ON t.oid = d.refobjid
        JOIN pg_attribute a
          ON a.attrelid = t.oid
         AND a.attnum = d.refobjsubid
        JOIN pg_namespace n
          ON n.oid = s.relnamespace
        WHERE n.nspname = %s
          AND d.deptype = 'a'
          AND d.classid = 'pg_class'::regclass
        """,
        (schema,),
    ).fetchall()

    for sequence, table, column in rows:
        if table in skip:
            continue

        try:
            with tgt.transaction():
                tgt.execute(
                    sql.SQL(
                        "ALTER SEQUENCE {} OWNED BY {}"
                    ).format(
                        sql.Identifier(schema, sequence),
                        sql.Identifier(schema, table, column),
                    )
                )
        except psycopg.Error:
            # A blocked table or column is reported by its own result.
            pass
