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


def test_flagged_checkouts_are_prioritized_and_highlighted(env):
    env.rows["closing_logs"] = [
        {"id": 3, "timestamp": TODAY, "employee_name": "Sam", "station": "Fry - Filter oil",
         "image_url": '["https://img.test/a.jpg"]', "status": "APPROVED"},
        {"id": 2, "timestamp": TODAY, "employee_name": "Pat", "station": "Grill - Empty trash",
         "image_url": "[]", "status": "NEEDS_REVIEW: Item out of stock: No liners"},
        {"id": 1, "timestamp": TODAY, "employee_name": "Pat", "station": "Grill - Wipe table",
         "image_url": '["https://img.test/b.jpg"]', "status": "APPROVED"},
    ]
    at = run_app()
    assert not at.exception
    assert any("flagged for manager review" in w.value.lower() for w in at.warning)
    # The first checkout expander in the feed must be the flagged Grill checkout, ahead of Fry
    feed_expanders = [e.label for e in at.expander if "NEEDS REVIEW" in e.label or "tasks verified" in e.label]
    assert feed_expanders[0].startswith("🚩 NEEDS REVIEW")
    assert "Grill" in feed_expanders[0]
    assert any("Item out of stock: No liners" in w.value for w in at.warning)


def test_station_config_displays_qr_link_suffix(env):
    at = run_app()
    assert not at.exception
    assert any("?station=Grill" in c.value for c in at.caption)


def test_manager_can_view_and_save_cook_roster(env, monkeypatch):
    import storage_utils

    saved_batches = []
    current = ["Alex", "Mike"]
    monkeypatch.setattr(storage_utils, "fetch_cook_roster", lambda: list(current))

    def fake_save(raw):
        cleaned = storage_utils.parse_cook_roster(raw)
        current[:] = cleaned
        saved_batches.append(cleaned)
        return cleaned

    monkeypatch.setattr(storage_utils, "save_cook_roster", fake_save)

    at = run_app()
    assert not at.exception
    assert any("Manage Cook Roster (2 cooks)" in e.label for e in at.expander)

    roster_box = [ta for ta in at.text_area if "Cook Names" in ta.label][0]
    roster_box.set_value("Jordan\nAlex\nMike\nmike")
    save_btn = [b for b in at.button if "Save Cook Roster" in b.label][0]
    save_btn.click().run()

    assert not at.exception
    assert saved_batches == [["Alex", "Jordan", "Mike"]]
    assert any("Manage Cook Roster (3 cooks)" in e.label for e in at.expander)
