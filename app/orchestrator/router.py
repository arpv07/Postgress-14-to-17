from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class TaskRoute:
    task_key: str
    agent_name: str
    skill_name: str
    wave: int
    depends_on: tuple[str, ...] = ()
    max_retries: int = 2
    requires_human_approval: bool = False


DEFAULT_POSTGRES_MIGRATION_PLAN: tuple[TaskRoute, ...] = (
    TaskRoute(
        task_key="validate_and_discover",
        agent_name="DiscoveryAgent",
        skill_name="dump_discovery_ir",
        wave=1,
        depends_on=(),
        max_retries=2,
        requires_human_approval=False,
    ),
    TaskRoute(
        task_key="compatibility_analysis",
        agent_name="CompatibilityAnalysisAgent",
        skill_name="pg14_to_pg17_rules",
        wave=2,
        depends_on=("validate_and_discover",),
        max_retries=2,
        requires_human_approval=False,
    ),
    TaskRoute(
        task_key="remediation_proposals",
        agent_name="RemediationPlanningAgent",
        skill_name="remediation_plan_draft",
        wave=3,
        depends_on=("compatibility_analysis",),
        max_retries=1,
        requires_human_approval=False,
    ),
    TaskRoute(
        task_key="validation_and_gate",
        agent_name="ValidationAgent",
        skill_name="static_validation_check",
        wave=4,
        depends_on=("remediation_proposals",),
        max_retries=1,
        requires_human_approval=True,
    ),
    TaskRoute(
        task_key="readiness_report",
        agent_name="ReportingAgent",
        skill_name="migration_readiness_summary",
        wave=5,
        depends_on=("validation_and_gate",),
        max_retries=1,
        requires_human_approval=False,
    ),
)


class TaskRouter:
    """Selects workflow routes and agent/skill assignments for a migration engine."""

    @staticmethod
    def get_plan(engine: str = "postgresql") -> tuple[TaskRoute, ...]:
        normalized = (engine or "postgresql").strip().lower()
        if normalized not in {"postgresql", "postgres"}:
            raise ValueError(f"Unsupported database engine route: '{engine}'.")
        return DEFAULT_POSTGRES_MIGRATION_PLAN