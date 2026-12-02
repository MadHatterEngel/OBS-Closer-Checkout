"""
Smoke tests for the manager dashboard (reviewer_app.py) using Streamlit's AppTest harness.
Supabase and the uploader component are stubbed, so these run offline.
"""
import sys
import types
from pathlib import Path
from types import SimpleNamespace

import pytest
import streamlit as st
from streamlit.testing.v1 import AppTest

APP = str(Path(__file__).resolve().parent.parent / "reviewer_app.py")
TODAY = __import__("datetime").datetime.now().strftime("%Y-%m-%d %H:%M:%S")


class FakeQuery:
    """Chainable stand-in for a supabase-py query builder."""

    def __init__(self, db, table):
        self.db, self.table = db, table
        self.limit_value = None

    def __getattr__(self, name):
        def method(*args, **kwargs):
            if name == "limit":
                self.limit_value = args[0]
            return self
        return method

    def execute(self):
        rows = self.db.rows.get(self.table, [])
        self.db.queries.append((self.table, self.limit_value))
        if self.limit_value is not None:
            rows = rows[: self.limit_value]
        return SimpleNamespace(data=rows)


class FakeSupabase:
    def __init__(self, rows):
        self.rows = rows
        self.queries = []

    def table(self, name):
        return FakeQuery(self, name)


def make_logs(n):
    return [
        {"id": n - i, "timestamp": TODAY, "employee_name": f"Emp{i}", "station": f"Grill{i} - Task {i}",
         "image_url": '["https://img.test/a.jpg"]', "status": "APPROVED"}
        for i in range(n)
    ]


@pytest.fixture
def env(monkeypatch):
    st.cache_data.clear()
    db = FakeSupabase({
        "closing_logs": make_logs(3),
        "ai_references": [{"task_key": "Grill_Wipe table", "photo_data": '["https://img.test/ref.jpg"]', "strictness": None}],
    })

    config = types.ModuleType("config")
    config.supabase = db
    config.fetch_station_tasks = lambda: {"Grill": [{"id": 1, "task": "Wipe table"}]}
    monkeypatch.setitem(sys.modules, "config", config)

    components = types.ModuleType("components")
    components.bulk_uploader = lambda key=None: None
    monkeypatch.setitem(sys.modules, "components", components)
    return db


def run_app():
    at = AppTest.from_file(APP, default_timeout=30)
    at.session_state["password_correct"] = True
    at.run()
    return at


def test_dashboard_renders_and_queries_are_cached_between_reruns(env):
    at = run_app()
    assert not at.exception
    first_run_queries = len(env.queries)

    at.run()  # an unrelated rerun should not hit the database again within the cache TTL
    assert not at.exception
    assert len(env.queries) == first_run_queries


def test_no_load_more_button_when_everything_fits_in_one_page(env):
    at = run_app()
    labels = [b.label for b in at.button]
    assert not any("Load Older Logs" in l for l in labels)
    assert any("Refresh Logs" in l for l in labels)


def test_load_more_button_appears_for_a_full_page_and_extends_the_limit(env):
    env.rows["closing_logs"] = make_logs(250)
    at = run_app()

    assert at.session_state["log_limit"] == 200
    load_more = [b for b in at.button if "Load Older Logs" in b.label]
    assert load_more, "expected a Load Older Logs button when a full page was returned"

    load_more[0].click().run()

    assert not at.exception
    assert at.session_state["log_limit"] == 400
    assert ("closing_logs", 400) in env.queries


def test_ai_setup_tab_copy_no_longer_claims_unreferenced_tasks_auto_pass(env):
    at = run_app()
    text = " ".join(m.value for m in at.markdown)
    assert "automatically pass" not in text
    assert "best judgment" in text


def test_null_strictness_does_not_crash_the_ai_setup_tab(env):
    # The reference row above has strictness=None; the page must still render.
    at = run_app()
    assert not at.exception
