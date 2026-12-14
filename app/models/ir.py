from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from pydantic import BaseModel, Field


class IRColumn(BaseModel):
    name: str
    data_type: str
    nullable: bool = True
    default: str | None = None
    ordinal_position: int | None = None


class IRConstraint(BaseModel):
    name: str | None = None
    constraint_type: str  # PRIMARY KEY, FOREIGN KEY, UNIQUE, CHECK, EXCLUDE, OTHER
    schema_name: str = "public"
    table_name: str
    definition: str
    referenced_table: str | None = None


class IRIndex(BaseModel):
    name: str
    schema_name: str = "public"
    table_name: str | None = None
    index_type: str | None = None  # btree, gin, gist, hash, brin, etc.
    unique: bool = False
    definition: str


class IRTable(BaseModel):
    schema_name: str = "public"
    name: str
    columns: list[IRColumn] = Field(default_factory=list)
    constraints: list[IRConstraint] = Field(default_factory=list)
    indexes: list[IRIndex] = Field(default_factory=list)
    raw_definition: str | None = None


class IRView(BaseModel):
    schema_name: str = "public"
    name: str
    materialized: bool = False
    definition: str


class IRRoutine(BaseModel):
    schema_name: str = "public"
    name: str
    routine_type: str  # FUNCTION | PROCEDURE
    language: str | None = None
    return_type: str | None = None
    definition: str


class IRTrigger(BaseModel):
    name: str
    schema_name: str = "public"
    table_name: str
    timing: str | None = None  # BEFORE | AFTER | INSTEAD OF
    events: list[str] = Field(default_factory=list)  # INSERT, UPDATE, DELETE, TRUNCATE
    function_name: str | None = None
    definition: str


class IRExtension(BaseModel):
    name: str
    schema_name: str | None = None
    version: str | None = None
    definition: str | None = None


class IRDependency(BaseModel):
    source_type: str  # table | view | function | procedure | trigger | index | constraint
    source_name: str
    target_type: str  # schema | table | function | extension
    target_name: str
    relationship: str  # belongs_to_schema | references_table | calls_function | requires_extension


class IRDatabaseMetadata(BaseModel):
    source_version: str = "14"
    target_version: str = "17"
    detected_source_pg_version: str | None = None
    dump_format: str | None = None
    encoding: str | None = None
    source_type: str = "database_dump"
    extraction_method: str = "static_sql_parse"


class NormalizedDatabaseIR(BaseModel):
    ir_version: str = "1.0.0"
    project_id: str
    input_id: str
    job_id: str | None = None
    generated_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    metadata: IRDatabaseMetadata = Field(default_factory=IRDatabaseMetadata)
    schemas: list[str] = Field(default_factory=list)
    tables: list[IRTable] = Field(default_factory=list)
    views: list[IRView] = Field(default_factory=list)
    routines: list[IRRoutine] = Field(default_factory=list)
    triggers: list[IRTrigger] = Field(default_factory=list)
    extensions: list[IRExtension] = Field(default_factory=list)
    dependencies: list[IRDependency] = Field(default_factory=list)
    unknowns_and_limitations: list[str] = Field(default_factory=list)
    extra: dict[str, Any] = Field(default_factory=dict)

    def object_counts(self) -> dict[str, int]:
        return {
            "schemas": len(self.schemas),
            "tables": len(self.tables),
            "views": len(self.views),
            "routines": len(self.routines),
            "triggers": len(self.triggers),
            "extensions": len(self.extensions),
            "dependencies": len(self.dependencies),
        }