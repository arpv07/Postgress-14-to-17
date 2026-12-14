from __future__ import annotations

import uuid
from datetime import datetime, timezone

from sqlalchemy import (
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    JSON,
    String,
    Text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


class MigrationWorkflow(Base):
    """Persisted migration assessment/execution workflow state."""

    __tablename__ = "migration_workflows"
    __table_args__ = (
        Index("ix_migration_workflows_project_status", "project_id", "status"),
    )

    id: Mapped[str] = mapped_column(
        String(36),
        primary_key=True,
        default=lambda: str(uuid.uuid4()),
    )
    project_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("migration_projects.id", ondelete="CASCADE"),
        nullable=False,
    )
    input_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("input_sources.id", ondelete="CASCADE"),
        nullable=False,
    )
    source_version: Mapped[str] = mapped_column(String(20), nullable=False, default="14")
    target_version: Mapped[str] = mapped_column(String(20), nullable=False, default="17")
    # created | running | waiting_human_approval | failed | completed
    status: Mapped[str] = mapped_column(String(40), nullable=False, default="created")
    current_wave: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    checkpoint_json: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utc_now,
        onupdate=utc_now,
        nullable=False,
    )


class WorkflowTask(Base):
    """Individual task within a migration workflow."""

    __tablename__ = "workflow_tasks"
    __table_args__ = (
        Index("ix_workflow_tasks_workflow_status", "workflow_id", "status"),
    )

    id: Mapped[str] = mapped_column(
        String(36),
        primary_key=True,
        default=lambda: str(uuid.uuid4()),
    )
    workflow_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("migration_workflows.id", ondelete="CASCADE"),
        nullable=False,
    )
    task_key: Mapped[str] = mapped_column(String(100), nullable=False)
    agent_name: Mapped[str] = mapped_column(String(100), nullable=False)
    skill_name: Mapped[str] = mapped_column(String(100), nullable=False)
    wave: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    depends_on_json: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    # pending | running | completed | failed | waiting_human_approval | skipped
    status: Mapped[str] = mapped_column(String(40), nullable=False, default="pending")
    retry_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    max_retries: Mapped[int] = mapped_column(Integer, nullable=False, default=2)
    requires_human_approval: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    # none | pending | approved | rejected
    approval_status: Mapped[str] = mapped_column(String(20), nullable=False, default="none")
    approval_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    output_json: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utc_now,
        onupdate=utc_now,
        nullable=False,
    )