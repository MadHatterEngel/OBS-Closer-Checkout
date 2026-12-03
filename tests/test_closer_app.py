"""
End-to-end flow tests for the closer app (app_vers2.py) using Streamlit's AppTest harness.

Supabase, the custom uploader component and Gemini are stubbed, so these run offline.
"""
import io
import sys
import types
from datetime import datetime
from pathlib import Path
from unittest.mock import MagicMock

import pytest
import pytz
from PIL import Image
from streamlit.testing.v1 import AppTest

APP = str(Path(__file__).resolve().parent.parent / "app_vers2.py")


def jpeg(color):
    buf = io.BytesIO()
    Image.new("RGB", (8, 8), color).save(buf, format="JPEG")
    return buf.getvalue()


PHOTO_1 = jpeg("red")
PHOTO_2 = jpeg("green")
PHOTO_3 = jpeg("blue")

STATION = "Grill"
STATION_2 = "Fry"
KEY_A = f"{STATION}_Wipe table"
KEY_B = f"{STATION}_Empty trash"


@pytest.fixture
def env(monkeypatch):
    """Stub the external world and return handles to inspect what the app did."""
    supabase = MagicMock(name="supabase")
    today_name = datetime.now(pytz.timezone("US/Eastern")).strftime("%A")

    station_tasks = {
        STATION: [{"task": "Wipe table"}, {"task": "Empty trash"}],
        STATION_2: [
            {"task": "Filter oil"},
            {"task": "Detail fryers", "day_of_week": today_name},
        ],
    }

    config = types.ModuleType("config")
    config.supabase = supabase
    config.fetch_station_tasks = lambda: station_tasks
    monkeypatch.setitem(sys.modules, "config", config)

    handles = types.SimpleNamespace(
        supabase=supabase,
        station_tasks=station_tasks,
        validate_calls=[],
        upload_calls=[],
        uploader_calls=[],
        ref_urls={},
        roster=[],
        remembered_name=None,
        saved_names=[],
        responses=[],
    )

    components = types.ModuleType("components")

    def fake_bulk_uploader(**kwargs):
        handles.uploader_calls.append(kwargs)
        return None

    def fake_cook_memory(save_name="", key="cook_memory"):
        if save_name:
            handles.saved_names.append(save_name)
        return handles.remembered_name

    components.bulk_uploader = fake_bulk_uploader
    components.clear_uploader_buffer = lambda key=None: None
    components.cook_memory = fake_cook_memory
    monkeypatch.setitem(sys.modules, "components", components)

    import ai_validator
    import storage_utils

    def fake_validate(tasks, station, references, new_photos, prior_photos_by_task=None):
        handles.validate_calls.append({
            "tasks": [t["task"] for t in tasks],
            "new": list(new_photos),
            "prior": prior_photos_by_task,
        })
        return handles.responses.pop(0)

    def fake_upload(photos, url_cache=None, prefix=""):
        cache = url_cache if url_cache is not None else {}
        handles.upload_calls.append(list(photos))
        for p in photos:
            cache[storage_utils.photo_hash(p)] = f"https://storage.test/{len(cache)}.jpg"
        return cache

    monkeypatch.setattr(ai_validator, "validate_bulk_photos_with_ai", fake_validate)
    monkeypatch.setattr(storage_utils, "fetch_reference_map", lambda keys: {})
    monkeypatch.setattr(storage_utils, "fetch_reference_urls", lambda keys: {k: handles.ref_urls.get(k, []) for k in keys})
    monkeypatch.setattr(storage_utils, "fetch_cook_roster", lambda: list(handles.roster))
    monkeypatch.setattr(storage_utils, "upload_photos", fake_upload)
    monkeypatch.setattr(sys.modules["storage_utils"], "upload_photos", fake_upload)
    return handles


def ok(reason="Looks good"):
    return {"status": "PASS", "reason": reason, "feedback": ""}


def button(at, text):
    matches = [b for b in at.button if text in b.label]
    assert matches, f"no button containing {text!r}; have {[b.label for b in at.button]}"
    return matches[0]


def start(photos):
    at = AppTest.from_file(APP, default_timeout=30)
    at.run()
    assert not at.exception
    at.text_input[0].set_value("Pat").run()
    at.session_state["submission_bytes_list"] = list(photos)
    at.run()
    assert not at.exception
    return at


def test_all_pass_uploads_once_and_inserts_a_single_batch(env):
    env.responses.append(
        ({KEY_A: ok(), KEY_B: ok()}, {KEY_A: [PHOTO_1], KEY_B: [PHOTO_1, PHOTO_2]})
    )
    at = start([PHOTO_1, PHOTO_2])

    button(at, "Process & Verify").click().run()

    assert not at.exception
    assert at.session_state["submission_complete"] is True
    # Every distinct photo uploaded once (PHOTO_1 is shared by both tasks)
    assert len(env.upload_calls) == 1
    # One atomic insert with one row per task
    insert = env.supabase.table.return_value.insert
    assert insert.call_count == 1
    rows = insert.call_args.args[0]
    assert [r["station"] for r in rows] == [f"{STATION} - Wipe table", f"{STATION} - Empty trash"]
    assert all(r["employee_name"] == "Pat" for r in rows)
    assert all(r["status"] == "APPROVED" for r in rows)
    assert any("logged successfully" in s.value for s in at.success)


def test_service_error_shows_retry_and_reverify_uses_original_photos(env):
    env.responses.append((
        {KEY_A: ok(), KEY_B: {"status": "ERROR", "reason": "AI service error: 503", "feedback": ""}},
        {KEY_A: [PHOTO_1]},
    ))
    env.responses.append(({KEY_B: ok()}, {KEY_B: [PHOTO_2]}))
    at = start([PHOTO_1, PHOTO_2])

    button(at, "Process & Verify").click().run()
    assert not at.exception
    assert any("COULD NOT VERIFY" in w.value for w in at.warning)
    assert at.session_state["submission_complete"] is False

    # The retry button is enabled even though there are no retake photos
    reverify = button(at, "Re-Verify")
    assert reverify.disabled is False
    reverify.click().run()

    assert not at.exception
    second = env.validate_calls[1]
    assert second["tasks"] == ["Empty trash"]                     # only the unverified task
    assert second["new"] == []                                    # no new photos
    assert set(second["prior"][KEY_B]) == {PHOTO_1, PHOTO_2}      # falls back to original submission
    assert at.session_state["submission_complete"] is True


def test_failed_task_retake_sends_new_photos_plus_prior_context_and_enables_camera(env):
    env.ref_urls[KEY_B] = ["https://storage.test/clean-trash.jpg"]
    env.responses.append((
        {KEY_A: ok(), KEY_B: {"status": "FAIL", "reason": "Dirty", "feedback": "Crumbs"}},
        {KEY_A: [PHOTO_1], KEY_B: [PHOTO_2]},
    ))
    env.responses.append(({KEY_B: ok()}, {KEY_B: [PHOTO_3]}))
    at = start([PHOTO_1, PHOTO_2])

    env.uploader_calls.clear()
    button(at, "Process & Verify").click().run()
    assert any("FAILED" in e.value for e in at.error)
    # Retake uploader enables direct camera capture
    assert any(call.get("show_camera") is True for call in env.uploader_calls)
    # Clean example reference expander and collapsed Passed Tasks expander are rendered
    expander_labels = [e.label for e in at.expander]
    assert any("View Clean Example" in lbl for lbl in expander_labels)
    assert any("1 Passed Tasks" in lbl for lbl in expander_labels)
    # Nothing to retry yet: no retake photos and no service errors
    assert button(at, "Re-Verify").disabled is True

    at.session_state["retake_bytes_list"] = [PHOTO_3]
    at.run()
    button(at, "Re-Verify").click().run()

    assert not at.exception
    second = env.validate_calls[1]
    assert second["tasks"] == ["Empty trash"]
    assert second["new"] == [PHOTO_3]
    assert second["prior"][KEY_B] == [PHOTO_2]                    # earlier matched photo is context only
    assert at.session_state["retake_bytes_list"] == []            # queue cleared after verifying
    assert at.session_state["submission_complete"] is True


def test_flag_for_manager_review_completes_checkout_with_needs_review_status(env):
    env.responses.append((
        {KEY_A: ok(), KEY_B: {"status": "FAIL", "reason": "Missing trash liner", "feedback": "No bag"}},
        {KEY_A: [PHOTO_1]},  # No matched photo for KEY_B
    ))
    at = start([PHOTO_1])

    button(at, "Process & Verify").click().run()
    assert not at.exception

    # Flag the failed task for manager review using the default preset
    button(at, "Flag for Manager Review").click().run()

    assert not at.exception
    assert at.session_state["submission_complete"] is True
    insert = env.supabase.table.return_value.insert
    assert insert.call_count == 1
    rows = insert.call_args.args[0]
    status_by_station = {r["station"]: r["status"] for r in rows}
    assert status_by_station[f"{STATION} - Wipe table"] == "APPROVED"
    assert status_by_station[f"{STATION} - Empty trash"].startswith("NEEDS_REVIEW:")
    assert any("flagged for manager review" in s.value for s in at.success)


def test_header_locks_during_work_and_switch_station_requires_confirmation(env):
    at = start([PHOTO_1])

    # Station selectbox is locked while photos are staged
    assert len(at.selectbox) == 0
    button(at, "Switch Station").click().run()
    assert any("Discard your current photos" in w.value for w in at.warning)

    # Cancel keeps photos intact
    button(at, "Keep Going").click().run()
    assert at.session_state["submission_bytes_list"] == [PHOTO_1]

    # Confirming wipes state and unlocks station selector
    button(at, "Switch Station").click().run()
    button(at, "Yes, Start Over").click().run()
    assert at.session_state["submission_bytes_list"] == []
    assert len(at.selectbox) == 1


def test_query_param_preselects_station_and_highlights_deep_clean(env):
    at = AppTest.from_file(APP, default_timeout=30)
    at.query_params["station"] = "fry"  # case-insensitive match for "Fry"
    at.run()

    assert not at.exception
    assert at.session_state["current_station"] == STATION_2
    assert any("Today's Deep Clean" in w.value and "Detail fryers" in w.value for w in at.warning)


def test_upload_failure_does_not_duplicate_rows_and_can_be_retried(env, monkeypatch):
    import storage_utils

    env.responses.append(({KEY_A: ok(), KEY_B: ok()}, {KEY_A: [PHOTO_1], KEY_B: [PHOTO_2]}))

    attempts = {"n": 0}
    real_upload = storage_utils.upload_photos

    def flaky_upload(photos, url_cache=None, prefix=""):
        attempts["n"] += 1
        if attempts["n"] == 1:
            raise storage_utils.UploadError("1 of 2 photo upload(s) failed")
        return real_upload(photos, url_cache, prefix)

    monkeypatch.setattr(storage_utils, "upload_photos", flaky_upload)

    at = start([PHOTO_1, PHOTO_2])
    button(at, "Process & Verify").click().run()

    assert any("Upload error" in e.value for e in at.error)
    assert at.session_state["submission_complete"] is False
    assert env.supabase.table.return_value.insert.call_count == 0      # nothing half-written

    button(at, "Retry Upload").click().run()

    assert not at.exception
    assert at.session_state["submission_complete"] is True
    assert env.supabase.table.return_value.insert.call_count == 1      # exactly one batch


def test_close_shift_clears_everything_including_uploader_components(env):
    env.responses.append(({KEY_A: ok(), KEY_B: ok()}, {KEY_A: [PHOTO_1], KEY_B: [PHOTO_2]}))
    at = start([PHOTO_1, PHOTO_2])
    button(at, "Process & Verify").click().run()
    assert at.session_state["submission_complete"] is True

    before = (at.session_state["uploader_nonce"], at.session_state["retake_uploader_nonce"])
    button(at, "Close Shift").click().run()

    assert not at.exception
    assert at.session_state["submission_bytes_list"] == []
    assert at.session_state["retake_bytes_list"] == []
    assert at.session_state["task_photos"] == {}
    assert at.session_state["verification_results"] is None
    assert at.session_state["uploaded_urls"] == {}
    # Both uploader components were remounted (fresh keys), so old photos cannot reappear
    assert at.session_state["uploader_nonce"] > before[0]
    assert at.session_state["retake_uploader_nonce"] > before[1]


def test_process_requires_employee_name(env):
    at = AppTest.from_file(APP, default_timeout=30)
    at.run()
    # Uploader stays locked behind a prompt until a name is entered
    assert any("Enter your name" in i.value for i in at.info)

    # Even if photos are injected directly, verifying without a name fails cleanly
    at.session_state["submission_bytes_list"] = [PHOTO_1]
    at.run()

    button(at, "Process & Verify").click().run()

    assert any("name is required" in e.value.lower() for e in at.error)
    assert env.validate_calls == []


def test_clear_all_photos_requires_two_step_confirmation(env):
    at = start([PHOTO_1, PHOTO_2])
    before = at.session_state["uploader_nonce"]

    # First tap asks for confirmation and keeps photos intact
    button(at, "Clear All Photos").click().run()
    assert at.session_state["submission_bytes_list"] == [PHOTO_1, PHOTO_2]
    assert any("Remove all 2 staged photos" in w.value for w in at.warning)

    # Canceling keeps photos intact
    button(at, "Keep Photos").click().run()
    assert at.session_state["submission_bytes_list"] == [PHOTO_1, PHOTO_2]

    # Confirming wipes the batch and bumps the uploader nonce
    button(at, "Clear All Photos").click().run()
    button(at, "Yes, Clear All").click().run()

    assert at.session_state["submission_bytes_list"] == []
    assert at.session_state["uploader_nonce"] > before


def test_cook_roster_dropdown_picks_name_and_allows_custom_other_name(env):
    env.roster[:] = ["Alex", "Mike"]
    at = AppTest.from_file(APP, default_timeout=30)
    at.run()
    assert not at.exception

    # Uploader stays locked behind the select prompt until a cook picks their name
    assert any("Select your name" in i.value for i in at.info)

    # Pick "Mike" from the roster dropdown -> saves to cook_memory and unlocks uploader
    name_select = [s for s in at.selectbox if s.label == "Your Name"][0]
    name_select.select("Mike").run()
    assert not at.exception
    assert at.session_state["employee_name"] == "Mike"
    assert "Mike" in env.saved_names
    assert env.uploader_calls  # uploader unlocked

    # Switch to "Other" -> shows custom text input for a new hire
    name_select = [s for s in at.selectbox if s.label == "Your Name"][0]
    name_select.select("✏️ Other / Type my name...").run()
    assert not at.exception
    assert len(at.text_input) == 1
    at.text_input[0].set_value("Jordan").run()
    assert at.session_state["employee_name"] == "Jordan"
    assert "Jordan" in env.saved_names


def test_cook_memory_hydrates_saved_name_once_and_normalizes_roster_case(env):
    env.roster[:] = ["Alex", "Mike"]
    env.remembered_name = "mike"  # lowercase stored on phone

    at = AppTest.from_file(APP, default_timeout=30)
    at.run()
    assert not at.exception
    assert at.session_state["employee_name"] == "Mike"
    assert env.uploader_calls  # immediately unlocked without typing

    # Switching cooks manually must NOT be clobbered by the old remembered name
    name_select = [s for s in at.selectbox if s.label == "Your Name"][0]
    name_select.select("Alex").run()
    assert at.session_state["employee_name"] == "Alex"


def test_name_query_param_prefills_cook_name(env):
    env.roster[:] = ["Alex", "Mike"]
    at = AppTest.from_file(APP, default_timeout=30)
    at.query_params["name"] = "alex"
    at.run()
    assert not at.exception
    assert at.session_state["employee_name"] == "Alex"


def test_failed_task_shows_matched_photo_vs_missing_photo_diagnosis(env):
    env.responses.append((
        {
            KEY_A: {
                "status": "FAIL",
                "reason": "Grease still on table",
                "feedback": "Wipe front left corner",
                "matched_photo_numbers": [2],
            },
            KEY_B: {
                "status": "FAIL",
                "reason": "Trash area not visible",
                "feedback": "Take a photo of the trash can",
                "matched_photo_numbers": [],
            },
        },
        {KEY_A: [PHOTO_2]},  # KEY_B has no matched photo
    ))

    at = start([PHOTO_1, PHOTO_2])
    button(at, "Process & Verify").click().run()
    assert not at.exception

    markdown_text = "\n".join(m.value for m in at.markdown)
    # Task A shows the exact photo number inspected AND offers the photo preview expander
    assert "AI checked Photo #2" in markdown_text
    assert any("View Photo AI Checked (1)" in e.label for e in at.expander)
    # Task B tells the cook no photo matched the area (likely missed photographing it)
    assert "No photo matched this area" in markdown_text
