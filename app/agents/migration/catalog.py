"""Reads schema objects from pg_catalog.

information_schema.data_type drops lengths, precision, array element types and
enum names, so definitions are read from pg_catalog instead.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import psycopg


@dataclass
class Column:
    name: str
    type: str
    not_null: bool
    default: str | None
    identity: str  # "" | "a" (ALWAYS) | "d" (BY DEFAULT)
    generated: bool
    collation: str | None


@dataclass
class Constraint:
    name: str
    kind: str  # p, u, c, f, x
    definition: str
    columns: list[str]
    references: str | None  # "schema.table" for foreign keys


@dataclass
class Table:
    name: str
    columns: list[Column] = field(default_factory=list)
    constraints: list[Constraint] = field(default_factory=list)
    unsupported: str | None = None

    def column(self, name: str) -> Column | None:
        return next((c for c in self.columns if c.name == name), None)

    @property
    def key_columns(self) -> list[str]:
        """Primary key, else a unique constraint whose columns are all NOT NULL."""
        for con in self.constraints:
            if con.kind == "p":
                return con.columns
        for con in self.constraints:
            if con.kind == "u" and all((c := self.column(n)) and c.not_null for n in con.columns):
                return con.columns
        return []


@dataclass(frozen=True)
class Routine:
    signature: str  # schema.name(identity arguments)
    kind: str  # procedure | function
    definition: str


def read_tables(conn: psycopg.Connection, schema: str) -> dict[str, Table]:
    tables: dict[str, Table] = {}
    rows = conn.execute(
        """
        SELECT c.relname, c.relkind, c.relispartition,
               EXISTS (SELECT 1 FROM pg_inherits i WHERE i.inhrelid = c.oid)
        FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname = %s AND c.relkind IN ('r', 'p')
          AND NOT EXISTS (SELECT 1 FROM pg_depend d
                          WHERE d.classid = 'pg_class'::regclass AND d.objid = c.oid AND d.deptype = 'e')
        ORDER BY c.relname
        """,
        (schema,),
    ).fetchall()
    for name, relkind, is_partition, inherits in rows:
        unsupported = None
        if relkind == "p" or is_partition:
            unsupported = "partitioned tables are not supported yet"
        elif inherits:
            unsupported = "inherited tables are not supported yet"
        tables[name] = Table(name=name, unsupported=unsupported)

    for row in conn.execute(
        """
        SELECT c.relname, a.attname, format_type(a.atttypid, a.atttypmod), a.attnotnull,
               pg_get_expr(d.adbin, d.adrelid), a.attidentity::text, a.attgenerated::text,
               CASE WHEN a.attcollation <> t.typcollation
                    THEN quote_ident(cn.nspname) || '.' || quote_ident(co.collname) END
        FROM pg_attribute a
        JOIN pg_class c ON c.oid = a.attrelid
        JOIN pg_namespace n ON n.oid = c.relnamespace
        JOIN pg_type t ON t.oid = a.atttypid
        LEFT JOIN pg_attrdef d ON d.adrelid = c.oid AND d.adnum = a.attnum
        LEFT JOIN pg_collation co ON co.oid = a.attcollation
        LEFT JOIN pg_namespace cn ON cn.oid = co.collnamespace
        WHERE n.nspname = %s AND c.relkind IN ('r', 'p') AND a.attnum > 0 AND NOT a.attisdropped
        ORDER BY c.relname, a.attnum
        """,
        (schema,),
    ):
        if row[0] in tables:
            tables[row[0]].columns.append(
                Column(row[1], row[2], row[3], row[4], row[5].strip(), bool(row[6].strip()), row[7])
            )

    for row in conn.execute(
        """
        SELECT c.relname, con.conname, con.contype::text, pg_get_constraintdef(con.oid),
               ARRAY(SELECT a.attname::text
                     FROM unnest(con.conkey) WITH ORDINALITY k(attnum, ord)
                     JOIN pg_attribute a ON a.attrelid = con.conrelid AND a.attnum = k.attnum
                     ORDER BY k.ord),
               CASE WHEN con.confrelid <> 0 THEN rn.nspname || '.' || r.relname END
        FROM pg_constraint con
        JOIN pg_class c ON c.oid = con.conrelid
        JOIN pg_namespace n ON n.oid = c.relnamespace
        LEFT JOIN pg_class r ON r.oid = con.confrelid
        LEFT JOIN pg_namespace rn ON rn.oid = r.relnamespace
        WHERE n.nspname = %s AND con.contype IN ('p', 'u', 'c', 'f', 'x')
        ORDER BY c.relname, con.conname
        """,
        (schema,),
    ):
        if row[0] in tables:
            tables[row[0]].constraints.append(Constraint(row[1], row[2], row[3], row[4], row[5]))

    return tables


def read_routines(conn: psycopg.Connection, schema: str) -> dict[str, Routine]:
    rows = conn.execute(
        """
        SELECT quote_ident(n.nspname) || '.' || quote_ident(p.proname)
                 || '(' || pg_get_function_identity_arguments(p.oid) || ')',
               CASE p.prokind WHEN 'p' THEN 'procedure' ELSE 'function' END,
               pg_get_functiondef(p.oid)
        FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
        WHERE n.nspname = %s AND p.prokind IN ('f', 'p')
          -- functions owned by an extension come with CREATE EXTENSION
          AND NOT EXISTS (SELECT 1 FROM pg_depend d
                          WHERE d.classid = 'pg_proc'::regclass AND d.objid = p.oid AND d.deptype = 'e')
        ORDER BY 1
        """,
        (schema,),
    ).fetchall()
    return {sig: Routine(sig, kind, ddl) for sig, kind, ddl in rows}


def server_major_version(conn: psycopg.Connection) -> int:
    return conn.info.server_version // 10000
