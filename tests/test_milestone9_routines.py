from types import SimpleNamespace

from fastapi.testclient import TestClient

from app.api.v1.endpoints import routines as routines_endpoint
from app.core.config import get_settings
from app.main import create_app


def _make_client(monkeypatch, source_url="postgresql://src", target_url="postgresql://tgt"):
    settings = get_settings()
    monkeypatch.setattr(settings, "source_postgres_url", source_url)
    monkeypatch.setattr(settings, "target_postgres_url", target_url)
    app = create_app(initialize_database=False)
    return TestClient(app)


def test_extract_routines_returns_functions_and_procedures(monkeypatch):
    fake_routines = [
        SimpleNamespace(
            schema_name="public",
            routine_name="employee_count_by_dept",
            routine_kind="function",
            identity_args="p_dept text",
            ddl_sql="CREATE OR REPLACE FUNCTION public.employee_count_by_dept(p_dept text) RETURNS integer LANGUAGE plpgsql AS $$ BEGIN RETURN 1; END; $$;",
        ),
        SimpleNamespace(
            schema_name="public",
            routine_name="promote_employee",
            routine_kind="procedure",
            identity_args="IN p_emp_id integer, IN p_raise_pct numeric",
            ddl_sql="CREATE OR REPLACE PROCEDURE public.promote_employee(IN p_emp_id integer, IN p_raise_pct numeric) LANGUAGE plpgsql AS $$ BEGIN NULL; END; $$;",
        ),
    ]

    monkeypatch.setattr(
        routines_endpoint,
        "extract_routines_from_postgres",
        lambda url, schema_name="public": fake_routines,
    )

    client = _make_client(monkeypatch)
    response = client.get("/api/v1/routines/extract?schema_name=public")

    assert response.status_code == 200
    body = response.json()
    assert body["schema_name"] == "public"
    assert body["count"] == 2
    assert [r["routine_kind"] for r in body["routines"]] == ["function", "procedure"]


def test_apply_routines_blocks_when_not_approved(monkeypatch):
    called = False

    def _should_not_run(*args, **kwargs):
        nonlocal called
        called = True
        return {"applied_count": 1, "status": "applied"}

    monkeypatch.setattr(routines_endpoint, "apply_routine_ddl_to_postgres", _should_not_run)

    client = _make_client(monkeypatch)
    response = client.post(
        "/api/v1/routines/apply",
        json={"ddl_statements": ["SELECT 1;"], "approved": False},
    )

    assert response.status_code == 403
    assert called is False


def test_apply_routines_succeeds_when_approved(monkeypatch):
    captured = {}

    def _fake_apply(target_postgres_url, ddl_statements, approved=False):
        captured["target_url"] = target_postgres_url
        captured["statements"] = ddl_statements
        captured["approved"] = approved
        return {"applied_count": len(ddl_statements), "status": "applied"}

    monkeypatch.setattr(routines_endpoint, "apply_routine_ddl_to_postgres", _fake_apply)

    client = _make_client(monkeypatch, target_url="postgresql://target-test")
    stmts = [
        "CREATE OR REPLACE FUNCTION public.f1() RETURNS int LANGUAGE sql AS $$ SELECT 1; $$;",
        "CREATE OR REPLACE PROCEDURE public.p1() LANGUAGE plpgsql AS $$ BEGIN NULL; END; $$;",
    ]
    response = client.post(
        "/api/v1/routines/apply",
        json={"ddl_statements": stmts, "approved": True},
    )

    assert response.status_code == 200
    assert response.json() == {"applied_count": 2, "status": "applied"}
    assert captured == {
        "target_url": "postgresql://target-test",
        "statements": stmts,
        "approved": True,
    }