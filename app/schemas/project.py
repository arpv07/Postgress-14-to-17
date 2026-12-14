
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, field_validator


class ProjectCreate(BaseModel):
    """Request schema for creating a migration project."""

    name: str = Field(
        min_length=1,
        max_length=200,
    )

    description: str | None = Field(
        default=None,
        max_length=2000,
    )

    source_version: str = Field(
        default="14",
        min_length=1,
        max_length=20,
    )

    target_version: str = Field(
        default="17",
        min_length=1,
        max_length=20,
    )

    @field_validator("name")
    @classmethod
    def validate_name(cls, value: str) -> str:
        value = value.strip()

        if not value:
            raise ValueError("Project name cannot be empty.")

        return value

    @field_validator("description")
    @classmethod
    def normalize_description(cls, value: str | None) -> str | None:
        if value is None:
            return None

        value = value.strip()
        return value or None

    @field_validator("source_version", "target_version")
    @classmethod
    def normalize_version(cls, value: str) -> str:
        value = value.strip()

        if not value:
            raise ValueError("PostgreSQL version cannot be empty.")

        return value


class ProjectRead(BaseModel):
    """Response schema for returning project information."""

    model_config = ConfigDict(from_attributes=True)

    id: str
    name: str
    description: str | None
    source_version: str
    target_version: str
    status: str
    created_at: datetime
    updated_at: datetime
