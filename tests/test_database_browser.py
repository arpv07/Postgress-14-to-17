from contextlib import contextmanager

import pytest
from fastapi import HTTPException

import app.api.database_browser as database_browser


class FakeResult:
    def __init__(self, rows):
        self.rows = rows

    def fetchone(self):
        return self.rows[0] if self.rows else None

    def fetchall(self):
        return self.rows


class FakeConnection:
    def __init__(self, version: str):
        self.version = version

    def execute(self, query, params=()):
        if "current_database()" in query:
            return FakeResult([(f"demo_pg{self.version}", self.version)])
        if "pg_namespace WHERE nspname" in query:
            return FakeResult([(True,)])
        if "pg_stat_all_tables" in query:
            return FakeResult([(10, "accounts", "r", 4), (11, "account_view", "v", 0)])
        if "pg_get_viewdef" in query:
            return FakeResult([("SELECT id, balance FROM accounts",)])
        if "pg_attribute a" in query:
            return FakeResult([("accounts", "id", "integer", False, None, True)])
        if "pg_proc p" in query:
            return FakeResult(
                [("public.account_total()", "function", "CREATE FUNCTION account_total() ...")]
            )
        return FakeResult([])


def test_database_overview_includes_both_catalogs(monkeypatch: pytest.MonkeyPatch):
    @contextmanager
    def source():
        yield FakeConnection("14")

    @contextmanager
    def target(*, read_only=False):
        assert read_only is True
        yield FakeConnection("17")

    monkeypatch.setattr(database_browser, "source_connection", source)
    monkeypatch.setattr(database_browser, "target_connection", target)

    overview = database_browser.get_database_overview("public")

    assert overview["source"]["database_name"] == "demo_pg14"
    assert overview["target"]["database_name"] == "demo_pg17"
    assert overview["source"]["tables"][0]["columns"][0] == {
        "name": "id",
        "type": "integer",
        "nullable": False,
        "default": None,
        "primary_key": True,
    }
    assert overview["target"]["views"][0]["definition"] == "SELECT id, balance FROM accounts"
    assert overview["source"]["routines"][0]["signature"] == "public.account_total()"


def test_database_overview_surfaces_connection_configuration_errors(monkeypatch: pytest.MonkeyPatch):
    @contextmanager
    def unavailable():
        raise ValueError("SOURCE_POSTGRES_URL and TARGET_POSTGRES_URL must both be set in .env.")
        yield

    monkeypatch.setattr(database_browser, "source_connection", unavailable)

    with pytest.raises(HTTPException) as error:
        database_browser.get_database_overview("public")

    assert error.value.status_code == 503
    assert "SOURCE_POSTGRES_URL" in error.value.detail
