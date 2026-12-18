"""Agent that copies rows from PG 14 to PG 17.

Each table is streamed with COPY into a temporary staging table, and only rows
the target does not already have are inserted. Running it twice adds nothing.
Existing target rows are never overwritten or deleted.
"""

from __future__ import annotations

from graphlib import CycleError, TopologicalSorter
from typing import Any

import psycopg
from psycopg import sql

from app.agents.migration.catalog import Table, read_tables
from app.agents.migration.connections import source_connection, target_connection


class DataMigrationAgent:
    @staticmethod
    def run(
        schema: str,
        structure: list[dict[str, Any]],
        mappings: dict[str, dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        mappings = mappings or {}
        blocked = {t["table"]: t["blockers"] for t in structure if t["status"] == "blocked"}
        added = {t["table"]: t["columns_added"] for t in structure}

        with source_connection() as src, target_connection() as tgt:
            source, target = read_tables(src, schema), read_tables(tgt, schema)
            results: list[dict[str, Any]] = []
            for name in load_order(schema, source, target):
                if name in blocked:
                    results.append({"table": name, "status": "skipped", "error": "; ".join(blocked[name])})
                    continue
                if name not in target:
                    results.append({"table": name, "status": "failed", "error": "table is missing in target"})
                    continue
                try:
                    with tgt.transaction():  # savepoint per table
                        mapping = mappings.get(name)
                        if mapping:
                            check = analyse_mapping(src, tgt, schema, source[name], target[name], mapping)
                            if check["blockers"]:
                                results.append(
                                    {"table": name, "status": "failed", "error": "; ".join(check["blockers"])}
                                )
                                continue
                            counts = _copy_table(
                                src, tgt, schema, source[name], added.get(name, []), mapping=mapping
                            )
                            _advance_sequences(tgt, schema, name, [p["target"] for p in mapping["mapping"]])
                        else:
                            counts = _copy_table(src, tgt, schema, source[name], added.get(name, []))
                    results.append({"table": name, "status": "copied", **counts})
                except psycopg.Error as exc:
                    results.append(
                        {"table": name, "status": "failed", "error": exc.diag.message_primary or str(exc)}
                    )
        return {"tables": results}


def load_order(schema: str, source: dict[str, Table], target: dict[str, Table]) -> list[str]:
    """Parents before children, using foreign keys from both databases."""
    graph: dict[str, set[str]] = {name: set() for name in source}
    prefix = f"{schema}."
    for tables in (source, target):
        for name, table in tables.items():
            for con in table.constraints:
                if name in graph and con.references and con.references.startswith(prefix):
                    parent = con.references[len(prefix):]
                    if parent != name and parent in graph:
                        graph[name].add(parent)
    try:
        return list(TopologicalSorter(graph).static_order())
    except CycleError:
        return list(source)  # circular keys: tables that violate them report their own error


def column_pairs(table: Table, mapping: dict[str, Any] | None) -> tuple[list[str], list[str]]:
    """(source column names, target column names) in matching order."""
    if not mapping:
        names = [c.name for c in table.columns if not c.generated]
        return names, names
    pairs = [(p["source"], p["target"]) for p in mapping["mapping"]]
    pairs += [(name, name) for name in mapping["add_columns"]]
    return [s for s, _ in pairs], [t for _, t in pairs]


def _copy_into(src, tgt, source_table, stage, source_names, stage_names) -> None:
    out_sql = sql.SQL("COPY {} ({}) TO STDOUT").format(
        source_table, sql.SQL(", ").join(map(sql.Identifier, source_names))
    )
    in_sql = sql.SQL("COPY {} ({}) FROM STDIN").format(
        stage, sql.SQL(", ").join(map(sql.Identifier, stage_names))
    )
    with src.cursor().copy(out_sql) as out, tgt.cursor().copy(in_sql) as into:
        for chunk in out:
            into.write(chunk)



def _match(columns: list[str]) -> sql.Composable:
    """Match records using the approved key columns."""
    if not columns:
        raise ValueError("At least one match column is required.")

    return sql.SQL(" AND ").join(
        sql.SQL("t.{c} = s.{c}").format(
            c=sql.Identifier(column)
        )
        for column in columns
    )


def analyse_mapping(
    src: psycopg.Connection,
    tgt: psycopg.Connection,
    schema: str,
    source: Table,
    target: Table,
    mapping: dict[str, Any],
) -> dict[str, Any]:
    """Dry run of a column mapping against the real rows. Writes only a temp table."""
    source_names, names = column_pairs(source, mapping)
    mapped = [p["target"] for p in mapping["mapping"]]
    key = mapping["match_on"]
    table = sql.Identifier(schema, target.name)
    stage = sql.Identifier("pg_temp", "_mapping_check")
    types = [(target.column(t) or source.column(s)).type for s, t in zip(source_names, names)]
    blockers: list[str] = []
    result = {"rows_to_insert": 0, "rows_already_present": 0, "conflicting_rows": 0, "blockers": blockers}

    def one(query: str, **parts: sql.Composable) -> int:
        return tgt.execute(sql.SQL(query).format(**parts)).fetchone()[0]

    try:
        with tgt.transaction():  # savepoint
            tgt.execute(sql.SQL("DROP TABLE IF EXISTS {}").format(stage))
            tgt.execute(
                sql.SQL("CREATE TEMP TABLE _mapping_check ({}) ON COMMIT DROP").format(
                    sql.SQL(", ").join(
                        sql.SQL("{} {}").format(sql.Identifier(n), sql.SQL(t)) for n, t in zip(names, types)
                    )
                )
            )
            _copy_into(src, tgt, sql.Identifier(schema, source.name), stage, source_names, names)

            for name in mapped:
                column = target.column(name)
                if column.not_null or name in key:
                    empty = one("SELECT count(*) FROM {s} WHERE {c} IS NULL", s=stage, c=sql.Identifier(name))
                    if empty:
                        blockers.append(f"{empty} source row(s) have no value for {name}, which is required")

            keys = sql.SQL(", ").join(map(sql.Identifier, key))
            for label, relation in (("source", stage), ("target", table)):
                if one("SELECT count(*) FROM (SELECT 1 FROM {r} GROUP BY {k} HAVING count(*) > 1) d",
                       r=relation, k=keys):
                    blockers.append(f"{', '.join(key)} is not unique in the {label} table")

            staged = one("SELECT count(*) FROM {s}", s=stage)
            present = one("SELECT count(*) FROM {s} AS s WHERE EXISTS (SELECT 1 FROM {t} AS t WHERE {m})",
                          s=stage, t=table, m=_match(key))
            result.update(
                rows_to_insert=staged - present,
                rows_already_present=present,
                conflicting_rows=one(
                    "SELECT count(*) FROM {s} AS s JOIN {t} AS t ON {m} WHERE {a} <> {b}",
                    s=stage, t=table, m=_match(key),
                    a=_row_text("s", mapped), b=_row_text("t", mapped),
                ),
            )
    except psycopg.Error as exc:
        blockers.append(f"the data does not fit the target: {exc.diag.message_primary or exc}")
    return result


def _advance_sequences(tgt: psycopg.Connection, schema: str, table: str, columns: list[str]) -> None:
    """Copied ids must not collide with ids the target hands out next. Forward only."""
    qualified = sql.Identifier(schema, table).as_string(tgt)
    for column in columns:
        sequence = tgt.execute(
            "SELECT pg_catalog.pg_get_serial_sequence(%s, %s)", (qualified, column)
        ).fetchone()[0]
        if sequence:
            tgt.execute(
                sql.SQL(
                    "SELECT pg_catalog.setval({seq}::pg_catalog.regclass, m) "
                    "FROM (SELECT max({col})::bigint AS m FROM {table}) AS x, {state} AS s "
                    "WHERE m > s.last_value OR (m = s.last_value AND NOT s.is_called)"
                ).format(
                    seq=sql.Literal(sequence),
                    col=sql.Identifier(column),
                    table=sql.Identifier(schema, table),
                    state=sql.SQL(sequence),
                )
            )




def _copy_table(
    src: psycopg.Connection,
    tgt: psycopg.Connection,
    schema: str,
    table: Table,
    added_columns: list[str],
    mapping: dict[str, Any] | None = None,
) -> dict[str, int]:
    """
    Insert source records that do not exist in target.

    Existing target rows are never updated or deleted.
    """
    source_names, names = column_pairs(table, mapping)

    target_name = sql.Identifier(schema, table.name)
    stage = sql.Identifier("pg_temp", "_migration_stage")
    cols = sql.SQL(", ").join(
        map(sql.Identifier, names)
    )

    tgt.execute(
        sql.SQL("DROP TABLE IF EXISTS {}").format(stage)
    )

    tgt.execute(
        sql.SQL(
            """
            CREATE TEMP TABLE _migration_stage
            ON COMMIT DROP
            AS SELECT {} FROM {} WITH NO DATA
            """
        ).format(
            cols,
            target_name,
        )
    )

    _copy_into(
        src,
        tgt,
        sql.Identifier(schema, table.name),
        stage,
        source_names,
        names,
    )

    staged = tgt.execute(
        sql.SQL("SELECT count(*) FROM {}").format(stage)
    ).fetchone()[0]

    key = (
        mapping["match_on"]
        if mapping
        else table.key_columns
    )

    conflicts = 0

    if key:
        match = _match(key)

        # Existing records are intentionally not updated.
        # Differences are reported for review.
        conflicts = tgt.execute(
            sql.SQL(
                """
                SELECT count(*)
                FROM {} AS s
                JOIN {} AS t ON {}
                WHERE {} IS DISTINCT FROM {}
                """
            ).format(
                stage,
                target_name,
                match,
                _row_text("s", names),
                _row_text("t", names),
            )
        ).fetchone()[0]

        insert = sql.SQL(
            """
            INSERT INTO {} ({})
            OVERRIDING SYSTEM VALUE
            SELECT {}
            FROM {} AS s
            WHERE NOT EXISTS (
                SELECT 1
                FROM {} AS t
                WHERE {}
            )
            """
        ).format(
            target_name,
            cols,
            cols,
            stage,
            target_name,
            match,
        )

    else:
        # Without a reliable key, only exact full-row matches can
        # be recognised. This cannot identify renamed or changed records.
        insert = sql.SQL(
            """
            INSERT INTO {target} ({cols})
            OVERRIDING SYSTEM VALUE
            SELECT {cols}
            FROM (
                SELECT
                    s.*,
                    {s_row} AS _k,
                    row_number() OVER (
                        PARTITION BY {s_row}
                    ) AS _n
                FROM {stage} AS s
            ) AS s
            LEFT JOIN (
                SELECT
                    {t_row} AS _k,
                    count(*) AS _have
                FROM {target} AS t
                GROUP BY 1
            ) AS h USING (_k)
            WHERE s._n > coalesce(h._have, 0)
            """
        ).format(
            target=target_name,
            cols=cols,
            stage=stage,
            s_row=_row_text("s", names),
            t_row=_row_text("t", names),
        )

    inserted = tgt.execute(insert).rowcount

    tgt.execute("SET CONSTRAINTS ALL IMMEDIATE")

    return {
        "source_rows": staged,
        "rows_inserted": inserted,
        "rows_already_present": max(staged - inserted, 0),
        "conflicting_rows": conflicts,
    }


def _row_text(alias: str, columns: list[str]) -> sql.Composable:
    """Row as text, so json, xml and point columns can be compared too."""
    return sql.SQL("ROW({})::text").format(
        sql.SQL(", ").join(sql.Identifier(alias, c) for c in columns)
    )
