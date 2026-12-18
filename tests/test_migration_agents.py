from app.agents.discovery import DiscoveryAgent
from app.agents.migration.catalog import Column, Table
from app.agents.migration.mapping import Proposal, check_proposal
from app.agents.migration.planner import compare_table, is_safe_widening
from app.orchestrator.router import TaskRouter


def _col(name, type_="integer", not_null=False, default=None):
    return Column(name, type_, not_null, default, "", False, None)


def test_only_lossless_type_changes_are_allowed():
    assert is_safe_widening("integer", "bigint")
    assert is_safe_widening("character varying(20)", "character varying(50)")
    assert is_safe_widening("character varying(20)", "text")
    assert not is_safe_widening("bigint", "integer")
    assert not is_safe_widening("text", "character varying(50)")


def test_existing_table_comparison_proposes_safe_reconciliation():
    source = Table("t", [_col("id"), _col("name", "text"), _col("qty", "bigint")])
    target = Table("t", [_col("id"), _col("qty", "integer"), _col("extra", not_null=True)])

    diff = compare_table(source, target)

    assert diff["missing_columns"] == ["name"]
    assert diff["blockers"] == []
    assert [change["kind"] for change in diff["schema_changes"]] == [
        "alter_type",
        "drop_not_null",
    ]


def test_nothing_writes_to_target_before_the_approval_gate():
    keys = [route.task_key for route in TaskRouter.get_plan()]
    gate = keys.index("validation_and_gate")
    assert all(keys.index(k) > gate for k in keys if k.startswith("migrate_"))


def test_statement_end_skips_semicolons_inside_routine_bodies():
    sql = "CREATE FUNCTION f() LANGUAGE sql AS $$ SELECT 1; $$; SELECT 2;"
    assert sql[: DiscoveryAgent._statement_end(sql, 0)].endswith("$$;")


def test_ai_answer_is_checked_before_it_is_trusted():
    source = Table("t", [_col("emp_id", not_null=True), _col("emp_name", "text")])
    target = Table("t", [_col("id", not_null=True), _col("name", "text", not_null=True)])
    good = Proposal(
        columns=[{"source": "emp_id", "target": "id"}, {"source": "emp_name", "target": "name"}],
        match_on=["id"],
    )
    invented = Proposal(columns=[{"source": "ssn", "target": "id"}], match_on=["id"])

    assert check_proposal(source, target, good)["blockers"] == []
    assert check_proposal(source, target, invented)["blockers"]
