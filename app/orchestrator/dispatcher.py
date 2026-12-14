from __future__ import annotations

from collections.abc import Callable
from typing import Any

from app.models.orchestration import WorkflowTask


class TaskDispatcher:
    """Selects dependency-satisfied tasks and invokes registered step executors."""

    @staticmethod
    def find_ready_tasks(tasks: list[WorkflowTask]) -> list[WorkflowTask]:
        completed_keys = {t.task_key for t in tasks if t.status == "completed"}
        ready: list[WorkflowTask] = []

        for task in tasks:
            if task.status != "pending":
                continue
            deps = task.depends_on_json or []
            if all(dep in completed_keys for dep in deps):
                ready.append(task)

        return sorted(ready, key=lambda t: (t.wave, t.task_key))

    @staticmethod
    def execute_task(
        task: WorkflowTask,
        context: dict[str, Any],
        executors: dict[str, Callable[[WorkflowTask, dict[str, Any]], dict[str, Any]]],
    ) -> dict[str, Any]:
        executor = executors.get(task.task_key)
        if executor is None:
            raise RuntimeError(f"No executor registered for task_key '{task.task_key}'.")
        return executor(task, context)