
import uuid
from datetime import datetime, timezone

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    JSON,
    String,
    Text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base


def utc_now() -> datetime:
    """Return the current UTC timestamp."""
    return datetime.now(timezone.utc)


class InputSource(Base):
    """
    Represents one input registered against a migration project.

    Supported input types:
    - live_database
    - database_dump
    - application_repository
    - configuration_files
    """

    __tablename__ = "input_sources"

    __table_args__ = (
        CheckConstraint(
            "input_type IN "
            "('live_database', 'database_dump', "
            "'application_repository', 'configuration_files')",
            name="ck_input_sources_input_type",
        ),
        CheckConstraint(
            "status IN "
            "('registered', 'pending', 'processing', 'processed', 'failed')",
            name="ck_input_sources_status",
        ),
        Index(
            "ix_input_sources_project_created",
            "project_id",
            "created_at",
        ),
    )

    id: Mapped[str] = mapped_column(
        String(36),
        primary_key=True,
        default=lambda: str(uuid.uuid4()),
    )

    project_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey(
            "migration_projects.id",
            ondelete="CASCADE",
        ),
        nullable=False,
    )

    input_type: Mapped[str] = mapped_column(
        String(40),
        nullable=False,
    )

    display_name: Mapped[str] = mapped_column(
        String(255),
        nullable=False,
    )

    status: Mapped[str] = mapped_column(
        String(30),
        nullable=False,
        default="registered",
    )

    description: Mapped[str | None] = mapped_column(
        Text,
        nullable=True,
    )

    metadata_json: Mapped[dict] = mapped_column(
        "metadata",
        JSON,
        nullable=False,
        default=dict,
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utc_now,
        nullable=False,
    )

    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utc_now,
        onupdate=utc_now,
        nullable=False,
    )

    project: Mapped["MigrationProject"] = relationship(
        back_populates="inputs",
    )
