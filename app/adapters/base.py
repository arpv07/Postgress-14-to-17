from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any

from app.models.execution import MigrationStrategy


class MigrationExecutionAdapter(ABC):
    """Contract for controlled PostgreSQL migration execution strategies."""

    strategy: MigrationStrategy

    @abstractmethod
    def build_plan(
        self,
        *,
        project_id: str,
        input_id: str,
        source_version: str,
        target_version: str,
        context: dict[str, Any],
    ) -> dict[str, Any]:
        """Return a structured execution plan without mutating target databases."""

    @abstractmethod
    def execute_controlled(
        self,
        *,
        project_id: str,
        input_id: str,
        source_version: str,
        target_version: str,
        approved_by: str,
        approval_notes: str | None,
        simulate_only: bool,
        context: dict[str, Any],
    ) -> dict[str, Any]:
        """
        Execute an authorized migration action (or controlled simulation in POC).
        Must only be invoked after explicit human authorization is verified.
        """