import pytest

import ai_validator as av
from ai_validator import (
    AIServiceError,
    BulkGrade,
    TaskGrade,
    _build_bulk_results,
    _clean_feedback,
    _dedupe,
    _sniff_mime,
    validate_bulk_photos_with_ai,
    validate_photo_with_ai,
)

PHOTO_A = b"\xff\xd8\xff-photo-a"
PHOTO_B = b"\xff\xd8\xff-photo-b"
PHOTO_C = b"\xff\xd8\xff-photo-c"
REF_PHOTO = b"\xff\xd8\xff-reference"

TASKS = [
    {"task": "Wipe prep table"},
    {"task": "Empty trash", "details": "Replace the liner"},
]


def grade(task_id, result="PASS", photos=(1,), reason="ok", feedback="None"):
    return TaskGrade(task_id=task_id, result=result, reason=reason, feedback=feedback, matched_photo_numbers=list(photos))


# ---------------------------------------------------------------------------
# Pure helpers
# ---------------------------------------------------------------------------
def test_sniff_mime_detects_common_formats():
    assert _sniff_mime(b"\xff\xd8\xff\xe0abc") == "image/jpeg"
    assert _sniff_mime(b"\x89PNG\r\n\x1a\nxxxx") == "image/png"
    assert _sniff_mime(b"RIFF\x00\x00\x00\x00WEBPxxxx") == "image/webp"
    assert _sniff_mime(b"GIF89a") == "image/gif"
    assert _sniff_mime(b"unknown") == "image/jpeg"


def test_dedupe_preserves_order_and_removes_identical_bytes():
    assert _dedupe([PHOTO_A, PHOTO_B, PHOTO_A, PHOTO_C, PHOTO_B]) == [PHOTO_A, PHOTO_B, PHOTO_C]
    assert _dedupe([]) == []
    assert _dedupe(None) == []


@pytest.mark.parametrize("raw,expected", [("None", ""), ("none", ""), ("N/A", ""), ("  ", ""), (None, ""), ("Crumbs on the left", "Crumbs on the left")])
def test_clean_feedback(raw, expected):
    assert _clean_feedback(raw) == expected


# ---------------------------------------------------------------------------
# _build_bulk_results (the response -> results mapping)
# ---------------------------------------------------------------------------
def test_build_results_maps_by_task_id_and_attaches_matched_photos():
    pool = [PHOTO_A, PHOTO_B, PHOTO_C]
    resp = BulkGrade(grades=[grade(1, photos=(2,)), grade(2, photos=(1, 3))])

    results, mapped = _build_bulk_results(resp, TASKS, "Grill", pool)

    assert results["Grill_Wipe prep table"]["status"] == "PASS"
    assert results["Grill_Empty trash"]["status"] == "PASS"
    assert mapped["Grill_Wipe prep table"] == [PHOTO_B]
    assert mapped["Grill_Empty trash"] == [PHOTO_A, PHOTO_C]


def test_build_results_is_independent_of_response_order():
    pool = [PHOTO_A, PHOTO_B]
    resp = BulkGrade(grades=[grade(2, photos=(2,)), grade(1, photos=(1,))])

    _, mapped = _build_bulk_results(resp, TASKS, "Grill", pool)

    assert mapped["Grill_Wipe prep table"] == [PHOTO_A]
    assert mapped["Grill_Empty trash"] == [PHOTO_B]


def test_pass_without_any_valid_photo_is_downgraded_to_fail():
    """A PASS must never be logged with an unrelated/default photo attached."""
    pool = [PHOTO_A]
    resp = BulkGrade(grades=[grade(1, photos=()), grade(2, photos=(7, 0, -1))])  # empty / all out of range

    results, mapped = _build_bulk_results(resp, TASKS, "Grill", pool)

    for key in ("Grill_Wipe prep table", "Grill_Empty trash"):
        assert results[key]["status"] == "FAIL"
        assert "photo" in results[key]["reason"].lower()
        assert key not in mapped


def test_missing_grade_is_error_not_pass_or_fail():
    resp = BulkGrade(grades=[grade(1, photos=(1,))])

    results, mapped = _build_bulk_results(resp, TASKS, "Grill", [PHOTO_A])

    assert results["Grill_Wipe prep table"]["status"] == "PASS"
    assert results["Grill_Empty trash"]["status"] == "ERROR"
    assert "Grill_Empty trash" not in mapped


def test_fail_keeps_feedback_and_matched_photos_for_later_retakes():
    resp = BulkGrade(grades=[
        grade(1, result="FAIL", photos=(1,), reason="Dirty", feedback="Crumbs on left"),
        grade(2, photos=(1,)),
    ])

    results, mapped = _build_bulk_results(resp, TASKS, "Grill", [PHOTO_A])

    assert results["Grill_Wipe prep table"] == {
        "status": "FAIL",
        "reason": "Dirty",
        "feedback": "Crumbs on left",
        "matched_photo_numbers": [1],
    }
    assert mapped["Grill_Wipe prep table"] == [PHOTO_A]


def test_duplicate_photo_numbers_are_collapsed():
    resp = BulkGrade(grades=[grade(1, photos=(1, 1, 2, 2)), grade(2, photos=(1,))])

    _, mapped = _build_bulk_results(resp, TASKS, "Grill", [PHOTO_A, PHOTO_B])

    assert mapped["Grill_Wipe prep table"] == [PHOTO_A, PHOTO_B]


def test_duplicate_task_names_do_not_confuse_the_id_matching():
    tasks = [{"task": "Same"}, {"task": "Other"}]
    resp = BulkGrade(grades=[grade(1, photos=(1,)), grade(2, photos=(2,))])

    results, _ = _build_bulk_results(resp, tasks, "S", [PHOTO_A, PHOTO_B])

    assert set(results) == {"S_Same", "S_Other"}


def test_response_schema_parses_from_json():
    raw = '{"grades":[{"task_id":1,"result":"PASS","reason":"Looks clean","feedback":"None","matched_photo_numbers":[1,2]}]}'
    parsed = BulkGrade.model_validate_json(raw)
    assert parsed.grades[0].matched_photo_numbers == [1, 2]
    assert parsed.grades[0].result == "PASS"


def test_response_schema_rejects_bad_result_value():
    raw = '{"grades":[{"task_id":1,"result":"MAYBE","reason":"?","feedback":"?","matched_photo_numbers":[1]}]}'
    with pytest.raises(Exception):
        BulkGrade.model_validate_json(raw)


# ---------------------------------------------------------------------------
# validate_bulk_photos_with_ai (Gemini call mocked)
# ---------------------------------------------------------------------------
@pytest.fixture
def fake_gemini(monkeypatch):
    """Patch out the API key + Gemini call; records what would have been sent."""
    state = {"contents": None, "response": None, "error": None, "calls": 0}

    monkeypatch.setattr(av, "_get_api_key", lambda: "test-key")
    monkeypatch.setattr(av, "_skip_without_key_enabled", lambda: False)

    def _call(api_key, contents, schema):
        state["calls"] += 1
        state["contents"] = contents
        if state["error"]:
            raise state["error"]
        return state["response"]

    monkeypatch.setattr(av, "_call_gemini", _call)
    return state


def texts(contents):
    return [c for c in contents if isinstance(c, str)]


def test_bulk_no_photos_fails_without_calling_ai(fake_gemini):
    results, mapped = validate_bulk_photos_with_ai(TASKS, "Grill", {}, [])

    assert fake_gemini["calls"] == 0
    assert all(r["status"] == "FAIL" for r in results.values())
    assert mapped == {}


def test_bulk_success_path(fake_gemini):
    fake_gemini["response"] = BulkGrade(grades=[grade(1, photos=(1,)), grade(2, photos=(2,))])

    results, mapped = validate_bulk_photos_with_ai(TASKS, "Grill", {}, [PHOTO_A, PHOTO_B])

    assert [r["status"] for r in results.values()] == ["PASS", "PASS"]
    assert mapped["Grill_Wipe prep table"] == [PHOTO_A]
    assert mapped["Grill_Empty trash"] == [PHOTO_B]


def test_bulk_identical_uploads_are_deduplicated_before_sending(fake_gemini):
    fake_gemini["response"] = BulkGrade(grades=[grade(1, photos=(1,)), grade(2, photos=(1,))])

    validate_bulk_photos_with_ai(TASKS, "Grill", {}, [PHOTO_A, PHOTO_A, PHOTO_A])

    labels = [t for t in texts(fake_gemini["contents"]) if t.startswith("Employee photo")]
    assert labels == ["Employee photo 1 (NEW):"]


def test_bulk_prior_photos_are_labelled_previous_and_come_after_new(fake_gemini):
    fake_gemini["response"] = BulkGrade(grades=[grade(1, photos=(2,)), grade(2, photos=(1,))])
    prior = {"Grill_Wipe prep table": [PHOTO_B, PHOTO_A]}  # PHOTO_A is also NEW -> must not be duplicated

    results, mapped = validate_bulk_photos_with_ai(TASKS, "Grill", {}, [PHOTO_A], prior_photos_by_task=prior)

    labels = [t for t in texts(fake_gemini["contents"]) if t.startswith("Employee photo")]
    assert labels == ["Employee photo 1 (NEW):", "Employee photo 2 (PREVIOUS ATTEMPT):"]
    assert "RETAKES" in texts(fake_gemini["contents"])[0]
    assert mapped["Grill_Wipe prep table"] == [PHOTO_B]  # photo 2 in the pool
    assert results["Grill_Wipe prep table"]["status"] == "PASS"


def test_bulk_without_prior_photos_has_no_retake_rules(fake_gemini):
    fake_gemini["response"] = BulkGrade(grades=[grade(1), grade(2)])

    validate_bulk_photos_with_ai(TASKS, "Grill", {}, [PHOTO_A])

    assert "RETAKES" not in texts(fake_gemini["contents"])[0]


def test_bulk_reference_photos_and_per_task_strictness_are_included(fake_gemini):
    fake_gemini["response"] = BulkGrade(grades=[grade(1), grade(2)])
    refs = {"Grill_Wipe prep table": {"photo_data": [REF_PHOTO], "strictness": 9}}

    validate_bulk_photos_with_ai(TASKS, "Grill", refs, [PHOTO_A])

    instructions = texts(fake_gemini["contents"])[0]
    assert "[1] Wipe prep table" in instructions and "Strictness 9/10" in instructions and "HAS REFERENCE" in instructions
    assert "[2] Empty trash (Details: Replace the liner)" in instructions and "Strictness 5/10" in instructions
    assert any(t.startswith("REFERENCE standard 1 for task [1]") for t in texts(fake_gemini["contents"]))


def test_bulk_service_error_is_error_status_for_every_task(fake_gemini):
    fake_gemini["error"] = AIServiceError("boom")

    results, mapped = validate_bulk_photos_with_ai(TASKS, "Grill", {}, [PHOTO_A])

    assert all(r["status"] == "ERROR" for r in results.values())
    assert mapped == {}


def test_bulk_missing_api_key_is_error(monkeypatch):
    monkeypatch.setattr(av, "_get_api_key", lambda: None)
    monkeypatch.setattr(av, "_skip_without_key_enabled", lambda: False)

    results, _ = validate_bulk_photos_with_ai(TASKS, "Grill", {}, [PHOTO_A])

    assert all(r["status"] == "ERROR" for r in results.values())


def test_bulk_missing_api_key_with_dev_flag_auto_passes_with_real_photos(monkeypatch):
    monkeypatch.setattr(av, "_get_api_key", lambda: None)
    monkeypatch.setattr(av, "_skip_without_key_enabled", lambda: True)

    results, mapped = validate_bulk_photos_with_ai(TASKS, "Grill", {}, [PHOTO_A, PHOTO_B])

    assert all(r["status"] == "PASS" for r in results.values())
    assert all(isinstance(v, list) and v for v in mapped.values())


# ---------------------------------------------------------------------------
# validate_photo_with_ai (single task / manager tester)
# ---------------------------------------------------------------------------
def test_single_pass_and_fail(fake_gemini):
    fake_gemini["response"] = av.SingleGrade(result="FAIL", reason="Greasy", feedback="Grease on the left")
    res = validate_photo_with_ai([REF_PHOTO], [PHOTO_A], 5, task_name="Wipe")
    assert res == {"status": "FAIL", "reason": "Greasy", "feedback": "Grease on the left"}

    fake_gemini["response"] = av.SingleGrade(result="PASS", reason="Clean", feedback="None")
    res = validate_photo_with_ai(None, PHOTO_A, 5, task_name="Wipe")
    assert res["status"] == "PASS" and res["feedback"] == ""


def test_single_service_error_is_error_not_pass(fake_gemini):
    """Regression: an API outage used to auto-pass the photo."""
    fake_gemini["error"] = AIServiceError("quota")

    res = validate_photo_with_ai([REF_PHOTO], [PHOTO_A], 5)

    assert res["status"] == "ERROR"


def test_single_missing_api_key_is_error(monkeypatch):
    monkeypatch.setattr(av, "_get_api_key", lambda: None)
    monkeypatch.setattr(av, "_skip_without_key_enabled", lambda: False)

    assert validate_photo_with_ai([REF_PHOTO], [PHOTO_A], 5)["status"] == "ERROR"


def test_bulk_reports_matched_photo_numbers_on_pass_fail_and_missing(fake_gemini):
    fake_gemini["response"] = av.BulkGrade(grades=[
        av.TaskGrade(task_id=1, result="FAIL", reason="Still greasy", feedback="Wipe corner", matched_photo_numbers=[2, 1, 2]),
        av.TaskGrade(task_id=2, result="FAIL", reason="Area not photographed", feedback="Take a photo", matched_photo_numbers=[]),
    ])

    results, mapped = validate_bulk_photos_with_ai(TASKS, "Grill", {}, [PHOTO_A, PHOTO_B])

    assert results["Grill_Wipe prep table"]["matched_photo_numbers"] == [2, 1]
    assert mapped["Grill_Wipe prep table"] == [PHOTO_B, PHOTO_A]
    assert results["Grill_Empty trash"]["matched_photo_numbers"] == []
    assert "Grill_Empty trash" not in mapped
