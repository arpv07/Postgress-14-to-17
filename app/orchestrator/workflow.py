from __future__ import annotations

from collections.abc import Callable
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, object_session

from app.core.database import SessionLocal
from app.models.input_source import InputSource
from app.models.orchestration import MigrationWorkflow, WorkflowTask
from app.models.project import MigrationProject
from app.orchestrator.dispatcher import TaskDispatcher
from app.orchestrator.recovery import RecoveryManager
from app.orchestrator.router import TaskRouter
from app.services.agent_workflow_bridge import AgentMigrationBridge


TaskExecutor = Callable[[WorkflowTask, dict[str, Any]], dict[str, Any]]


def _default_executors(db: Session | None = None) -> dict[str, TaskExecutor]:
    """Executors backed by your discovery, compatibility, remediation, validation, migration, and reporting agents."""

    def _with_session(fn: Callable[[Session, MigrationWorkflow], dict[str, Any]], task: WorkflowTask) -> dict[str, Any]:
        session = db or object_session(task)
        if session is not None:
            wf = session.get(MigrationWorkflow, task.workflow_id)
            if wf is not None:
                return fn(session, wf)
        with SessionLocal() as local_db:
            wf = local_db.get(MigrationWorkflow, task.workflow_id)
            if wf is None:
                raise ValueError(f"Workflow '{task.workflow_id}' not found.")
            return fn(local_db, wf)

    def discover_step(task: WorkflowTask, ctx: dict[str, Any]) -> dict[str, Any]:
        out = _with_session(AgentMigrationBridge.run_discovery_task, task)
        return {
            "step": task.task_key,
            "input_id": ctx["input_id"],
            "status": "discovery_ready",
            "counts": out["counts"],
            "ir": out["ir"],
        }

    def compat_step(task: WorkflowTask, ctx: dict[str, Any]) -> dict[str, Any]:
        out = _with_session(AgentMigrationBridge.run_compatibility_task, task)
        return {
            "step": task.task_key,
            "source_version": ctx["source_version"],
            "target_version": ctx["target_version"],
            "status": "compatibility_evaluated",
            "findings_count": out["findings_count"],
            "compatibility_report": out["compatibility_report"],
        }

    def remediation_step(task: WorkflowTask, ctx: dict[str, Any]) -> dict[str, Any]:
        out = _with_session(AgentMigrationBridge.run_remediation_task, task)
        return {
            "step": task.task_key,
            "proposals_prepared": True,
            "requires_review": True,
            "proposal_count": out["proposal_count"],
            "proposals": out["proposals"],
        }

    def validation_step(task: WorkflowTask, ctx: dict[str, Any]) -> dict[str, Any]:
        out = _with_session(AgentMigrationBridge.run_validation_and_report_task, task)
        return {
            "step": task.task_key,
            "static_checks": "passed",
            "requires_human_approval": task.requires_human_approval,
            "validation": out["validation"],
            "report": out["report"],
        }

    def reporting_step(task: WorkflowTask, ctx: dict[str, Any]) -> dict[str, Any]:
        out = _with_session(AgentMigrationBridge.run_validation_and_report_task, task)
        return {
            "step": task.task_key,
            "report_status": "ready",
            "report": out["report"],
        }

    def migration_step(task: WorkflowTask, ctx: dict[str, Any]) -> dict[str, Any]:
        return _with_session(
            lambda session, wf: AgentMigrationBridge.run_migration_step(session, wf, task.task_key),
            task,
        )

    executors: dict[str, TaskExecutor] = {
        "validate_and_discover": discover_step,
        "compatibility_analysis": compat_step,
        "remediation_proposals": remediation_step,
        "validation_and_gate": validation_step,
        "readiness_report": reporting_step,
    }
    for key in (
        "migration_plan",
        "migrate_stored_procedures",
        "migrate_table_structure",
        "migrate_table_data",
        "migrate_constraints",
        "post_migration_validation",
    ):
        executors[key] = migration_step
    return executors


class WorkflowOrchestrator:
    """Coordinates migration workflow state, checkpoints, human gates, and recovery."""

    def __init__(
        self,
        executors: dict[str, TaskExecutor] | None = None,
        engine: str = "postgresql",
    ) -> None:
        self.executors = executors
        self.engine = engine

    def _resolve_executors(self, db: Session) -> dict[str, TaskExecutor]:
        if self.executors is not None:
            return self.executors
        return _default_executors(db)

    @staticmethod
    def _get_tasks(db: Session, workflow_id: str) -> list[WorkflowTask]:
        stmt = (
            select(WorkflowTask)
            .where(WorkflowTask.workflow_id == workflow_id)
            .order_by(WorkflowTask.wave.asc(), WorkflowTask.created_at.asc())
        )
        return list(db.scalars(stmt).all())

    def create_workflow(
        self,
        db: Session,
        project: MigrationProject,
        input_source: InputSource,
    ) -> MigrationWorkflow:
        plan = TaskRouter.get_plan(self.engine)
        workflow = MigrationWorkflow(
            project_id=project.id,
            input_id=input_source.id,
            source_version=project.source_version,
            target_version=project.target_version,
            status="created",
            current_wave=1,
            checkpoint_json={"completed_tasks": [], "last_completed_task": None, "task_outputs": {}},
        )
        db.add(workflow)
        db.flush()

        for route in plan:
            db.add(
                WorkflowTask(
                    workflow_id=workflow.id,
                    task_key=route.task_key,
                    agent_name=route.agent_name,
                    skill_name=route.skill_name,
                    wave=route.wave,
                    depends_on_json=list(route.depends_on),
                    status="pending",
                    retry_count=0,
                    max_retries=route.max_retries,
                    requires_human_approval=route.requires_human_approval,
                    approval_status="pending" if route.requires_human_approval else "none",
                )
            )

        try:
            db.commit()
            db.refresh(workflow)
            return workflow
        except SQLAlchemyError:
            db.rollback()
            raise

    def run_until_blocked_or_complete(
        self,
        db: Session,
        workflow_id: str,
        *,
        recover_on_start: bool = False,
    ) -> MigrationWorkflow:
        workflow = db.get(MigrationWorkflow, workflow_id)
        if workflow is None:
            raise ValueError(f"Workflow '{workflow_id}' not found.")

        executors = self._resolve_executors(db)
        tasks = self._get_tasks(db, workflow_id)
        if recover_on_start:
            RecoveryManager.prepare_restart_recovery(workflow, tasks)

        workflow.status = "running"
        context: dict[str, Any] = {
            "workflow_id": workflow.id,
            "project_id": workflow.project_id,
            "input_id": workflow.input_id,
            "source_version": workflow.source_version,
            "target_version": workflow.target_version,
        }

        while True:
            tasks = self._get_tasks(db, workflow_id)
            ready = TaskDispatcher.find_ready_tasks(tasks)
            if not ready:
                break

            task = ready[0]
            workflow.current_wave = task.wave
            task.status = "running"
            task.error_message = None
            db.commit()

            try:
                output = TaskDispatcher.execute_task(task, context, executors)
                task.output_json = output

                checkpoint = dict(workflow.checkpoint_json or {})
                task_outputs = dict(checkpoint.get("task_outputs") or {})
                task_outputs[task.task_key] = output

                if task.requires_human_approval and task.approval_status != "approved":
                    task.status = "waiting_human_approval"
                    task.approval_status = "pending"
                    workflow.status = "waiting_human_approval"
                    completed_keys = [t.task_key for t in tasks if t.status == "completed"]
                    workflow.checkpoint_json = {
                        **checkpoint,
                        "paused_at_task": task.task_key,
                        "completed_tasks": completed_keys,
                        "task_outputs": task_outputs,
                    }
                    db.commit()
                    db.refresh(workflow)
                    return workflow

                task.status = "completed"
                completed_keys = [
                    t.task_key for t in tasks if t.status == "completed" or t.task_key == task.task_key
                ]
                workflow.checkpoint_json = {
                    **checkpoint,
                    "completed_tasks": completed_keys,
                    "last_completed_task": task.task_key,
                    "task_outputs": task_outputs,
                }
                db.commit()
                db.refresh(workflow)

            except Exception as exc:
                decision = RecoveryManager.classify_failure(task, exc)
                checkpoint = dict(workflow.checkpoint_json or {})
                completed_keys = [t.task_key for t in tasks if t.status == "completed"]

                if decision.action == "retry":
                    task.retry_count += 1
                    task.status = "pending"
                    task.error_message = decision.reason
                    workflow.status = "running"
                    db.commit()
                elif decision.action == "escalate_human":
                    task.status = "waiting_human_approval"
                    task.approval_status = "pending"
                    task.approval_reason = decision.reason
                    task.error_message = decision.reason
                    workflow.status = "waiting_human_approval"
                    workflow.last_error = decision.reason
                    workflow.checkpoint_json = {
                        **checkpoint,
                        "escalated_task": task.task_key,
                        "completed_tasks": completed_keys,
                    }
                    db.commit()
                    db.refresh(workflow)
                    return workflow
                else:
                    task.status = "failed"
                    task.error_message = decision.reason
                    workflow.status = "failed"
                    workflow.last_error = decision.reason
                    db.commit()
                    db.refresh(workflow)
                    return workflow

        refreshed_tasks = self._get_tasks(db, workflow_id)
        if any(t.status == "failed" for t in refreshed_tasks):
            workflow.status = "failed"
        elif any(t.status == "waiting_human_approval" for t in refreshed_tasks):
            workflow.status = "waiting_human_approval"
        elif all(t.status == "completed" for t in refreshed_tasks):
            workflow.status = "completed"
            workflow.current_wave = max((t.wave for t in refreshed_tasks), default=workflow.current_wave)

        db.commit()
        db.refresh(workflow)
        return workflow

    def resolve_human_approval(
        self,
        db: Session,
        workflow_id: str,
        task_key: str,
        *,
        approved: bool,
        reviewer_note: str | None = None,
    ) -> MigrationWorkflow:
        workflow = db.get(MigrationWorkflow, workflow_id)
        if workflow is None:
            raise ValueError(f"Workflow '{workflow_id}' not found.")

        tasks = self._get_tasks(db, workflow_id)
        target = next((t for t in tasks if t.task_key == task_key), None)
        if target is None:
            raise ValueError(f"Task '{task_key}' not found in workflow '{workflow_id}'.")

        done = {t.task_key for t in tasks if t.status == "completed"}
        if (
            target.status in {"completed", "failed"}
            or not (target.requires_human_approval or target.status == "waiting_human_approval")
            or not set(target.depends_on_json or []) <= done
        ):
            raise ValueError(f"Task '{task_key}' is not waiting for approval.")

        if approved:
            target.approval_status = "approved"
            target.approval_reason = reviewer_note
            target.status = "completed"
            target.error_message = None
            target.output_json = {
                **(target.output_json or {}),
                "approved": True,
                "reviewer_note": reviewer_note,
            }
            checkpoint = dict(workflow.checkpoint_json or {})
            task_outputs = dict(checkpoint.get("task_outputs") or {})
            task_outputs[target.task_key] = target.output_json
            completed_keys = list(dict.fromkeys([*(checkpoint.get("completed_tasks") or []), target.task_key]))
            workflow.checkpoint_json = {
                **checkpoint,
                "completed_tasks": completed_keys,
                "last_completed_task": target.task_key,
                "task_outputs": task_outputs,
            }
            workflow.status = "running"
            workflow.last_error = None
            db.commit()
            return self.run_until_blocked_or_complete(db, workflow_id, recover_on_start=False)

        target.approval_status = "rejected"
        target.approval_reason = reviewer_note or "Rejected by human reviewer."
        target.status = "failed"
        target.error_message = target.approval_reason
        workflow.status = "failed"
        workflow.last_error = target.approval_reason
        db.commit()
        db.refresh(workflow)
        return workflow