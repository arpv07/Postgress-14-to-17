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
        task_key="migration_plan",
        agent_name="MigrationPlannerAgent",
        skill_name="source_target_diff",
        wave=4,
        depends_on=("remediation_proposals",),
    ),
    TaskRoute(
        task_key="validation_and_gate",
        agent_name="ValidationAgent",
        skill_name="static_validation_check",
        wave=5,
        depends_on=("migration_plan",),
        max_retries=1,
        requires_human_approval=True,
    ),
    TaskRoute(
        task_key="migrate_stored_procedures",
        agent_name="StoredProcedureAgent",
        skill_name="routine_migration",
        wave=6,
        depends_on=("validation_and_gate",),
    ),
    TaskRoute(
        task_key="migrate_table_structure",
        agent_name="TableStructureAgent",
        skill_name="table_create_or_compare",
        wave=7,
        depends_on=("migrate_stored_procedures",),
    ),
    TaskRoute(
        task_key="migrate_table_data",
        agent_name="DataMigrationAgent",
        skill_name="copy_new_rows",
        wave=8,
        depends_on=("migrate_table_structure",),
    ),
    TaskRoute(
        task_key="migrate_constraints",
        agent_name="ConstraintAgent",
        skill_name="keys_indexes_triggers_sequences",
        wave=9,
        depends_on=("migrate_table_data",),
    ),
    TaskRoute(
        task_key="post_migration_validation",
        agent_name="PostMigrationValidationAgent",
        skill_name="row_and_routine_verification",
        wave=10,
        depends_on=("migrate_constraints",),
    ),
    TaskRoute(
        task_key="readiness_report",
        agent_name="ReportingAgent",
        skill_name="migration_readiness_summary",
        wave=11,
        depends_on=("post_migration_validation",),
        max_retries=1,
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