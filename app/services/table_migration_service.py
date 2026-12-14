from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import psycopg
from psycopg import sql


@dataclass
class TableMigrationAgent:
    """
    Agent that checks whether tables exist in target PostgreSQL,
    creates missing tables + migrates rows, or inspects column structure,
    adds missing columns when enabled, and syncs rows.
    """

    source_url: str
    target_url: str

    def migrate_schema(
        self,
        *,
        schema_name: str = "public",
        sync_missing_columns: bool = True,
    ) -> dict[str, Any]:
        schema = (schema_name or "public").strip() or "public"
        results: list[dict[str, Any]] = []

        with (
            psycopg.connect(self.source_url) as src_conn,
            psycopg.connect(self.target_url, autocommit=True) as tgt_conn,
            src_conn.cursor() as src_cur,
            tgt_conn.cursor() as tgt_cur,
        ):
            src_tables = [
                row[0]
                for row in src_cur.execute(
                    """
                    SELECT table_name
                    FROM information_schema.tables
                    WHERE table_schema = %s AND table_type = 'BASE TABLE'
                    ORDER BY table_name;
                    """,
                    (schema,),
                ).fetchall()
            ]

            tgt_tables = {
                row[0]
                for row in tgt_cur.execute(
                    """
                    SELECT table_name
                    FROM information_schema.tables
                    WHERE table_schema = %s AND table_type = 'BASE TABLE'
                    ORDER BY table_name;
                    """,
                    (schema,),
                ).fetchall()
            }

            q_schema = sql.Identifier(schema)

            for table in src_tables:
                src_cols = src_cur.execute(
                    """
                    SELECT column_name, data_type, is_nullable
                    FROM information_schema.columns
                    WHERE table_schema = %s AND table_name = %s
                    ORDER BY ordinal_position;
                    """,
                    (schema, table),
                ).fetchall()

                src_col_names = [col[0] for col in src_cols]
                q_table = sql.Identifier(table)
                q_cols = sql.SQL(", ").join(sql.Identifier(c) for c in src_col_names)
                q_placeholders = sql.SQL(", ").join(sql.Placeholder() for _ in src_col_names)

                if table not in tgt_tables:
                    col_defs = [
                        sql.SQL("{} {}{}").format(
                            sql.Identifier(col_name),
                            sql.SQL(dtype),
                            sql.SQL(" NOT NULL") if nullable == "NO" else sql.SQL(""),
                        )
                        for col_name, dtype, nullable in src_cols
                    ]

                    if col_defs:
                        create_stmt = sql.SQL("CREATE TABLE IF NOT EXISTS {}.{} ({});").format(
                            q_schema,
                            q_table,
                            sql.SQL(", ").join(col_defs),
                        )
                        tgt_cur.execute(create_stmt)

                    rows = src_cur.execute(
                        sql.SQL("SELECT {} FROM {}.{};").format(q_cols, q_schema, q_table)
                    ).fetchall()

                    if rows and src_col_names:
                        insert_stmt = sql.SQL("INSERT INTO {}.{} ({}) VALUES ({});").format(
                            q_schema,
                            q_table,
                            q_cols,
                            q_placeholders,
                        )
                        tgt_cur.executemany(insert_stmt, rows)

                    results.append(
                        {
                            "table": f"{schema}.{table}",
                            "action": "created_and_migrated",
                            "structure_match": True,
                            "columns_added": [],
                            "rows_migrated": len(rows),
                        }
                    )
                else:
                    tgt_cols = tgt_cur.execute(
                        """
                        SELECT column_name, data_type, is_nullable
                        FROM information_schema.columns
                        WHERE table_schema = %s AND table_name = %s
                        ORDER BY ordinal_position;
                        """,
                        (schema, table),
                    ).fetchall()

                    tgt_type_map = {col[0]: col[1] for col in tgt_cols}
                    added_cols: list[str] = []

                    for col_name, dtype, _ in src_cols:
                        if col_name not in tgt_type_map and sync_missing_columns:
                            alter_stmt = sql.SQL(
                                "ALTER TABLE {}.{} ADD COLUMN {} {};"
                            ).format(
                                q_schema,
                                q_table,
                                sql.Identifier(col_name),
                                sql.SQL(dtype),
                            )
                            tgt_cur.execute(alter_stmt)
                            added_cols.append(col_name)

                    refreshed_tgt_cols = {
                        row[0]
                        for row in tgt_cur.execute(
                            """
                            SELECT column_name
                            FROM information_schema.columns
                            WHERE table_schema = %s AND table_name = %s;
                            """,
                            (schema, table),
                        ).fetchall()
                    }

                    common_cols = [c for c in src_col_names if c in refreshed_tgt_cols]
                    structure_match = (len(added_cols) == 0) and (
                        {(c[0], c[1]) for c in src_cols} == {(c[0], c[1]) for c in tgt_cols}
                    )

                    q_common = sql.SQL(", ").join(sql.Identifier(c) for c in common_cols)
                    q_common_ph = sql.SQL(", ").join(sql.Placeholder() for _ in common_cols)

                    rows = src_cur.execute(
                        sql.SQL("SELECT {} FROM {}.{};").format(q_common, q_schema, q_table)
                    ).fetchall()

                    if rows and common_cols:
                        sync_stmt = sql.SQL(
                            "INSERT INTO {}.{} ({}) VALUES ({}) ON CONFLICT DO NOTHING;"
                        ).format(q_schema, q_table, q_common, q_common_ph)
                        tgt_cur.executemany(sync_stmt, rows)

                    results.append(
                        {
                            "table": f"{schema}.{table}",
                            "action": "checked_structure_and_synced",
                            "structure_match": structure_match,
                            "columns_added": added_cols,
                            "rows_migrated": len(rows),
                        }
                    )

        return {
            "schema_name": schema,
            "table_count": len(results),
            "tables": results,
        }


def migrate_tables_between_postgres(
    *,
    source_postgres_url: str,
    target_postgres_url: str,
    schema_name: str = "public",
    sync_missing_columns: bool = True,
) -> dict[str, Any]:
    agent = TableMigrationAgent(
        source_url=source_postgres_url,
        target_url=target_postgres_url,
    )
    return agent.migrate_schema(
        schema_name=schema_name,
        sync_missing_columns=sync_missing_columns,
    )