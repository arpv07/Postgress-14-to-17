from dataclasses import dataclass
from typing import Any

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine


ROUTINE_CATALOG_SQL = text(
    """
    SELECT
        n.nspname AS schema_name,
        p.proname AS routine_name,
        CASE p.prokind
            WHEN 'p' THEN 'procedure'
            WHEN 'f' THEN 'function'
            WHEN 'a' THEN 'aggregate'
            WHEN 'w' THEN 'window'
            ELSE p.prokind::text
        END AS routine_kind,
        pg_get_function_identity_arguments(p.oid) AS identity_args,
        pg_get_functiondef(p.oid) AS ddl_sql
    FROM pg_proc p
    JOIN pg_namespace n ON n.oid = p.pronamespace
    WHERE n.nspname = :schema_name
      AND p.prokind IN ('f', 'p')
    ORDER BY p.proname, identity_args
    """
)


@dataclass(frozen=True)
class ExtractedRoutine:
    schema_name: str
    routine_name: str
    routine_kind: str
    identity_args: str
    ddl_sql: str


def _postgres_engine(postgres_url: str) -> Engine:
    if not postgres_url or not postgres_url.strip():
        raise ValueError("A non-empty PostgreSQL connection URL is required.")
    normalized = postgres_url.strip()
    if normalized.startswith("postgres://"):
        normalized = "postgresql://" + normalized[len("postgres://") :]
    return create_engine(normalized, pool_pre_ping=True)


def extract_routines_from_postgres(
    postgres_url: str,
    schema_name: str = "public",
) -> list[ExtractedRoutine]:
    """Extract functions and stored procedures from a live PostgreSQL database."""
    engine = _postgres_engine(postgres_url)
    try:
        with engine.connect() as conn:
            rows = conn.execute(ROUTINE_CATALOG_SQL, {"schema_name": schema_name}).mappings().all()
        return [
            ExtractedRoutine(
                schema_name=row["schema_name"],
                routine_name=row["routine_name"],
                routine_kind=row["routine_kind"],
                identity_args=row["identity_args"] or "",
                ddl_sql=row["ddl_sql"],
            )
            for row in rows
        ]
    finally:
        engine.dispose()


def apply_routine_ddl_to_postgres(
    target_postgres_url: str,
    ddl_statements: list[str],
    approved: bool = False,
) -> dict[str, Any]:
    """Execute reviewed routine DDL statements against a target PostgreSQL database."""
    if not approved:
        raise PermissionError(
            "Human approval is required before applying DDL to target PostgreSQL (approved=False)."
        )
    if not ddl_statements:
        return {"applied_count": 0, "status": "no_statements"}

    engine = _postgres_engine(target_postgres_url)
    applied = 0
    try:
        with engine.begin() as conn:
            for stmt in ddl_statements:
                sql = stmt.strip()
                if not sql:
                    continue
                conn.execute(text(sql))
                applied += 1
        return {"applied_count": applied, "status": "applied"}
    finally:
        engine.dispose()