
from collections.abc import Generator

from sqlalchemy import create_engine, event
from sqlalchemy.engine import Engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.core.config import get_settings


class Base(DeclarativeBase):
    """
    Base class for all SQLAlchemy ORM models.
    """

    pass


def build_engine():
    """
    Build the SQLAlchemy engine using application settings.
    """

    settings = get_settings()

    is_sqlite = settings.database_url.startswith("sqlite")

    connect_args = {}

    if is_sqlite:
        connect_args["check_same_thread"] = False

    engine = create_engine(
        settings.database_url,
        connect_args=connect_args,
        pool_pre_ping=True,
    )

    if is_sqlite:

        @event.listens_for(engine, "connect")
        def enable_sqlite_foreign_keys(
            dbapi_connection,
            connection_record,
        ):
            """
            Enable foreign-key enforcement for every SQLite connection.
            """

            cursor = dbapi_connection.cursor()

            try:
                cursor.execute("PRAGMA foreign_keys=ON")
            finally:
                cursor.close()

    return engine


engine = build_engine()


SessionLocal = sessionmaker(
    bind=engine,
    class_=Session,
    autoflush=False,
    expire_on_commit=False,
)


def get_db() -> Generator[Session, None, None]:
    """
    Provide one database session per API request.

    The session is always closed after the request finishes.
    """

    db = SessionLocal()

    try:
        yield db
    finally:
        db.close()


def create_schema_for_development() -> None:

    from app.models import InputSource, MigrationProject  # noqa: F401
    from app.models.orchestration import MigrationWorkflow, WorkflowTask  # noqa: F401
    """
    Create database tables for initial local development only.

    Production schema changes must use Alembic migrations.
    """

    if get_settings().app_env != "development":
        raise RuntimeError(
            "Automatic schema creation is restricted to development."
        )

    # Import models so SQLAlchemy registers their tables.
    from app.models import InputSource, MigrationProject  # noqa: F401

    Base.metadata.create_all(bind=engine)
