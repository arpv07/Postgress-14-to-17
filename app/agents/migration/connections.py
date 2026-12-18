"""Connections to the source (PG 14) and target (PG 17) databases."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from urllib.parse import urlsplit

import psycopg

from app.core.config import get_settings


def database_urls() -> tuple[str, str]:
    settings = get_settings()
    source = (settings.source_postgres_url or "").strip()
    target = (settings.target_postgres_url or "").strip()
    if not source or not target:
        raise ValueError("SOURCE_POSTGRES_URL and TARGET_POSTGRES_URL must both be set in .env.")
    if _identity(source) == _identity(target):
        raise ValueError("Source and target point at the same database. Refusing to migrate.")
    return source, target


def _identity(url: str) -> tuple[str, int, str]:
    parts = urlsplit(url)
    # Neon exposes one database through both a direct and a "-pooler" host.
    host = (parts.hostname or "").replace("-pooler", "")
    return host, parts.port or 5432, parts.path.lstrip("/")


def _connect(url: str) -> psycopg.Connection:
    # prepare_threshold=None keeps Neon's pooled (PgBouncer) endpoint working.
    return psycopg.connect(url, connect_timeout=20, prepare_threshold=None)


@contextmanager
def source_connection() -> Iterator[psycopg.Connection]:
    """Read-only, single-snapshot view of the source."""
    source, _ = database_urls()
    with _connect(source) as conn:
        conn.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ
        conn.read_only = True
        _qualify_everything(conn)
        yield conn


@contextmanager
def target_connection(*, read_only: bool = False) -> Iterator[psycopg.Connection]:
    """Target transaction; inspection callers can mark it read-only."""
    _, target = database_urls()
    with _connect(target) as conn:
        if read_only:
            conn.read_only = True
        _qualify_everything(conn)
        yield conn


def _qualify_everything(conn: psycopg.Connection) -> None:
    # With an empty search_path, catalog functions return schema-qualified names.
    # SET LOCAL lasts for this transaction only, which is safe behind a pooler.
    conn.execute("SET LOCAL search_path = ''")
