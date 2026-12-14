from __future__ import annotations

from dataclasses import dataclass

from app.models.orchestration import MigrationWorkflow, WorkflowTask


class TransientTaskError(Exception):
    """Represents a temporary error eligible for bounded retry."""


class HumanInterventionRequiredError(Exception):
    """Raised when a task encounters an issue requiring human/DBA review."""


@dataclass(frozen=True)
class RecoveryDecision:
    action: str  # "retry" | "escalate_human" | "fail_workflow"
    reason: str
    next_task_status: str
    next_workflow_status: str


class RecoveryManager:
    """Centralized failure classification, retry policy, and restart recovery."""

    @staticmethod
    def classify_failure(task: WorkflowTask, exc: Exception) -> RecoveryDecision:
        if isinstance(exc, HumanInterventionRequiredError):
            return RecoveryDecision(
                action="escalate_human",
                reason=str(exc) or "Human intervention required for database issue.",
                next_task_status="waiting_human_approval",
                next_workflow_status="waiting_human_approval",
            )

        if isinstance(exc, TransientTaskError) and task.retry_count < task.max_retries:
            return RecoveryDecision(
                action="retry",
                reason=str(exc) or "Transient failure; eligible for retry.",
                next_task_status="pending",
                next_workflow_status="running",
            )

        return RecoveryDecision(
            action="fail_workflow",
            reason=str(exc) or "Task failed after exhausting retry budget or non-retryable error.",
            next_task_status="failed",
            next_workflow_status="failed",
        )

    @staticmethod
    def prepare_restart_recovery(workflow: MigrationWorkflow, tasks: list[WorkflowTask]) -> dict[str, int]:
        """
        Reset any tasks left stuck in 'running' from an interrupted process back to
        'pending' while preserving 'completed' tasks and 'waiting_human_approval' gates.
        """
        recovered_running = 0
        completed_count = 0
        waiting_approval_count = 0

        for task in tasks:
            if task.status == "failed" and task.approval_status != "rejected":
                # Agents are idempotent, so a failed step can be run again.
                task.status = "pending"
                task.retry_count = 0
                recovered_running += 1
            elif task.status == "running":
                task.status = "pending"
                recovered_running += 1
            elif task.status == "completed":
                completed_count += 1
            elif task.status == "waiting_human_approval":
                waiting_approval_count += 1

        if waiting_approval_count > 0:
            workflow.status = "waiting_human_approval"
        elif workflow.status != "completed":
            workflow.status = "running"

        return {
            "recovered_running_tasks": recovered_running,
            "preserved_completed_tasks": completed_count,
            "waiting_human_approval_tasks": waiting_approval_count,
        }