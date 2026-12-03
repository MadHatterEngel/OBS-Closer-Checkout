"""
AI Photo Standard Auditor Module
Evaluates submission photos against clean baseline standards using Google Gemini.

Design notes
------------
* Gemini is asked for **structured JSON** (response schema) instead of free text, so we no
  longer depend on brittle line-by-line text parsing or on the model echoing task names
  back exactly. Every checklist task is referred to by a numeric ID.
* Every result carries one of three statuses:
    - "PASS":  the task was verified.
    - "FAIL":  the AI looked at the photos and the task was not done / not shown.
    - "ERROR": the AI could not be reached or returned an unusable answer. This is *never*
               silently converted into a pass (or a fail) -- callers should offer a retry.
* Photos are sent as labelled image parts, so the model never has to guess which image is
  which. Retake photos are labelled NEW and earlier photos PREVIOUS ATTEMPT.
"""
import hashlib
import time
from datetime import datetime
from typing import Dict, List, Literal, Optional, Tuple

import pytz
from pydantic import BaseModel, Field

DEFAULT_MODEL = "gemini-3.1-flash-lite"
REQUEST_TIMEOUT_MS = 60_000
MAX_ATTEMPTS = 2

STATUS_PASS = "PASS"
STATUS_FAIL = "FAIL"
STATUS_ERROR = "ERROR"


# ---------------------------------------------------------------------------
# Structured output schemas
# ---------------------------------------------------------------------------
class TaskGrade(BaseModel):
    task_id: int = Field(description="The numeric ID of the checklist task being graded, exactly as shown in the checklist.")
    result: Literal["PASS", "FAIL"] = Field(description="PASS only if the photos prove the task was completed properly.")
    reason: str = Field(description="A one-sentence explanation of why it passed or failed.")
    feedback: str = Field(description='If FAIL: a highly specific observation of what is dirty, missing or out of place (or that the photos do not show the correct area). If PASS: "None".')
    matched_photo_numbers: List[int] = Field(description="The numbers of the photos (as labelled) that show the equipment/area for this task. Must contain at least one number when the result is PASS.")


class BulkGrade(BaseModel):
    grades: List[TaskGrade]


class SingleGrade(BaseModel):
    result: Literal["PASS", "FAIL"]
    reason: str = Field(description="A one-sentence explanation of why it passed or failed.")
    feedback: str = Field(description='If FAIL: a highly specific observation of what is dirty or out of place, or that the photo does not show the correct area. If PASS: "None".')


class AIServiceError(Exception):
    """Raised when Gemini cannot be reached or returns an unusable response."""


# ---------------------------------------------------------------------------
# Small helpers (pure / easily testable)
# ---------------------------------------------------------------------------
def _task_key(station_name: str, task_name: str) -> str:
    return f"{station_name}_{task_name}"


def _photo_hash(photo_bytes: bytes) -> str:
    return hashlib.sha256(photo_bytes).hexdigest()


def _dedupe(photos: List[bytes]) -> List[bytes]:
    """Remove byte-identical photos while preserving order."""
    seen, unique = set(), []
    for p in photos or []:
        h = _photo_hash(p)
        if h not in seen:
            seen.add(h)
            unique.append(p)
    return unique


def _sniff_mime(data: bytes) -> str:
    if data[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if data[:4] == b"GIF8":
        return "image/gif"
    return "image/jpeg"


def _image_part(data: bytes):
    """Wrap raw image bytes for Gemini without decoding them with Pillow first."""
    from google.genai import types
    return types.Part.from_bytes(data=data, mime_type=_sniff_mime(data))


def _strictness_instruction(level: int) -> str:
    if level >= 8:
        return "EXTREMELY STRICT: fail if there is even a single crumb, speck of grease, or minor difference in cleanliness compared to the reference."
    if level <= 3:
        return "VERY LOOSE: only fail if the area is visibly trashed, very dirty, or obviously not cleaned. Ignore minor details."
    return "NORMAL: the area should look generally clean; minor, negligible imperfections are okay."


def _today_eastern() -> str:
    return datetime.now(pytz.timezone("US/Eastern")).strftime("%B %d, %Y")


def _date_rule(current_date: str) -> str:
    return (
        f"Today's date is {current_date}. If you are evaluating expiration dates or food labels, use this date to "
        f"determine if a product is expired. IMPORTANT: If a label shows a date that is equal to or AFTER "
        f"{current_date}, it is NOT expired and you must NOT fail it for being expired."
    )


def _clean_feedback(feedback: Optional[str]) -> str:
    fb = (feedback or "").strip()
    return "" if fb.lower() in ("", "none", "n/a", "na") else fb


def _get_secret(name: str, default=None):
    try:
        import streamlit as st
        return st.secrets.get(name, default)
    except Exception:
        return default


def _get_api_key() -> Optional[str]:
    return _get_secret("GEMINI_API_KEY")


def _skip_without_key_enabled() -> bool:
    """Local-dev escape hatch: only when AI_SKIP_WITHOUT_KEY is set do we auto-pass without an API key."""
    return str(_get_secret("AI_SKIP_WITHOUT_KEY", "")).strip().lower() in ("1", "true", "yes")


def _model_name() -> str:
    return str(_get_secret("GEMINI_MODEL", DEFAULT_MODEL))


def _call_gemini(api_key: str, contents: list, schema):
    """Call Gemini and return a validated `schema` instance. Raises AIServiceError on failure."""
    from google import genai
    from google.genai import types

    client = genai.Client(api_key=api_key, http_options=types.HttpOptions(timeout=REQUEST_TIMEOUT_MS))
    config = types.GenerateContentConfig(
        response_mime_type="application/json",
        response_schema=schema,
        temperature=0.0,
    )

    last_error: Optional[Exception] = None
    for attempt in range(MAX_ATTEMPTS):
        try:
            response = client.models.generate_content(model=_model_name(), contents=contents, config=config)
            return schema.model_validate_json(response.text)
        except Exception as e:  # network error, quota, safety block, malformed JSON...
            last_error = e
            if attempt < MAX_ATTEMPTS - 1:
                time.sleep(1.5 * (attempt + 1))
    raise AIServiceError(str(last_error))


def _error_result(message: str) -> dict:
    return {"status": STATUS_ERROR, "reason": message, "feedback": "Tap Re-Verify to try again."}


# ---------------------------------------------------------------------------
# Single task (manager "Test AI Strictness" tool)
# ---------------------------------------------------------------------------
def validate_photo_with_ai(baseline_image_bytes, submission_photo_bytes, strictness_level, task_name="the task", task_details=""):
    """
    Evaluates submission photo(s) for ONE task.
    If a baseline is provided, the submission is compared to it; otherwise the task is judged
    from the task name/details alone.
    baseline_image_bytes / submission_photo_bytes can be a single bytes object or a list.
    Returns {"status": PASS|FAIL|ERROR, "reason": str, "feedback": str}.
    """
    try:
        api_key = _get_api_key()
        if not api_key:
            if _skip_without_key_enabled():
                return {"status": STATUS_PASS, "reason": "AI Verification skipped (AI_SKIP_WITHOUT_KEY is set and no API key found).", "feedback": ""}
            return _error_result("GEMINI_API_KEY is not configured, so photos cannot be verified.")

        submissions = submission_photo_bytes if isinstance(submission_photo_bytes, list) else [submission_photo_bytes]
        baselines = baseline_image_bytes or []
        if baselines and not isinstance(baselines, list):
            baselines = [baselines]

        details_text = f"Task Details: {task_details}\n" if task_details else ""
        strictness_text = _strictness_instruction(strictness_level)

        if baselines:
            instructions = f"""You are a strict restaurant manager auditing a closing shift. {_date_rule(_today_eastern())}

Task: "{task_name}"
{details_text}
You will receive {len(baselines)} clean REFERENCE photo(s) followed by {len(submissions)} employee SUBMISSION photo(s), each labelled.
Strictly compare the submission photo(s) to the reference standard(s) and decide whether the employee completed the task properly. The submission MUST look like the references.
CRITICAL REFERENCE CHECK: the submitted photo(s) MUST clearly show the exact same workspace, equipment, or area depicted in the reference(s). If they show a different area, or it is impossible to verify it is the same area, you MUST FAIL.
If there are several references, compare against all aspects shown. If there are several submission photos, they collectively prove the task. Look at what the references actually show must be clean or completed; do not rely on the task name alone.
Strictness: {strictness_text}"""
        else:
            instructions = f"""You are a strict restaurant manager auditing a closing shift. {_date_rule(_today_eastern())}

Task: "{task_name}"
{details_text}
You will receive {len(submissions)} employee SUBMISSION photo(s), each labelled. There is no reference standard, so use the task name, task details and ordinary logic to decide whether the task was completed properly. (For example, if the task is to clean a floor and a mop bucket is left in the middle of it, or there is visible debris, fail it.)
Strictness: {strictness_text}"""

        contents: list = [instructions]
        for i, b in enumerate(baselines, 1):
            contents += [f"REFERENCE photo {i} (clean standard for '{task_name}'):", _image_part(b)]
        for i, b in enumerate(submissions, 1):
            contents += [f"SUBMISSION photo {i} (employee's photo):", _image_part(b)]

        grade = _call_gemini(api_key, contents, SingleGrade)
        return {
            "status": STATUS_PASS if grade.result == "PASS" else STATUS_FAIL,
            "reason": grade.reason.strip() or "No reason given.",
            "feedback": _clean_feedback(grade.feedback),
        }
    except AIServiceError as e:
        return _error_result(f"AI service error: {str(e)[:150]}")
    except Exception as e:
        return _error_result(f"Unexpected error while verifying: {str(e)[:150]}")


# ---------------------------------------------------------------------------
# Bulk (closer app)
# ---------------------------------------------------------------------------
def _build_bulk_results(response: BulkGrade, tasks_list: List[dict], station_name: str, pool: List[bytes]) -> Tuple[dict, dict]:
    """
    Convert the model's structured grades into (results, mapped_photos).

    * Tasks are matched by numeric ID (1-based position in tasks_list), never by name.
    * A task missing from the response is an ERROR (retryable), not a silent pass or fail.
    * A PASS that does not point at any valid photo is downgraded to FAIL -- we must never log
      a "passed" task with an unrelated photo attached.
    """
    results: Dict[str, dict] = {}
    mapped: Dict[str, List[bytes]] = {}

    grades_by_id: Dict[int, TaskGrade] = {}
    for g in response.grades:
        grades_by_id.setdefault(g.task_id, g)

    for task_id, task in enumerate(tasks_list, 1):
        key = _task_key(station_name, task["task"])
        grade = grades_by_id.get(task_id)

        if grade is None:
            results[key] = {
                "status": STATUS_ERROR,
                "reason": "The AI did not return a grade for this task.",
                "feedback": "Tap Re-Verify to try again.",
                "matched_photo_numbers": [],
            }
            continue

        photo_indexes: List[int] = []
        for n in grade.matched_photo_numbers:
            if 1 <= n <= len(pool) and (n - 1) not in photo_indexes:
                photo_indexes.append(n - 1)
        photos = [pool[i] for i in photo_indexes]
        matched_numbers = [i + 1 for i in photo_indexes]

        if grade.result == "PASS" and not photos:
            results[key] = {
                "status": STATUS_FAIL,
                "reason": "The AI marked this task as done but could not point to a photo that proves it.",
                "feedback": "Take a clear photo showing the area for this task, then re-verify.",
                "matched_photo_numbers": [],
            }
            continue

        results[key] = {
            "status": STATUS_PASS if grade.result == "PASS" else STATUS_FAIL,
            "reason": grade.reason.strip() or "No reason given.",
            "feedback": _clean_feedback(grade.feedback),
            "matched_photo_numbers": matched_numbers,
        }
        if photos:
            mapped[key] = photos

    return results, mapped


def _all_tasks_result(tasks_list, station_name, status, reason, feedback="") -> dict:
    return {
        _task_key(station_name, t["task"]): {
            "status": status,
            "reason": reason,
            "feedback": feedback,
            "matched_photo_numbers": [],
        }
        for t in tasks_list
    }


def validate_bulk_photos_with_ai(tasks_list, station_name, references_dict, submission_bytes_list, prior_photos_by_task=None):
    """
    Grade a batch of station photos against the station's checklist in a single Gemini call.

    Args:
        tasks_list: list of task dicts ({"task": str, "details": str?, ...}) to grade.
        station_name: station name (used for task keys and prompting).
        references_dict: {task_key: {"photo_data": [bytes], "strictness": int}} reference standards.
        submission_bytes_list: the employee's NEW photos.
        prior_photos_by_task: optional {task_key: [bytes]} photos from an earlier attempt. They are
            included (labelled PREVIOUS ATTEMPT) so a task that was not re-photographed can still be
            judged, but the model is told that NEW photos always win.

    Returns:
        (results, mapped_photos) where
        results = {task_key: {"status": PASS|FAIL|ERROR, "reason": str, "feedback": str}}
        mapped_photos = {task_key: [bytes, ...]} the photos that prove each task (only when the AI
        pointed at valid photos).
    """
    new_photos = _dedupe(submission_bytes_list)

    # Build the photo pool: NEW photos first, then any distinct PREVIOUS ATTEMPT photos.
    pool = list(new_photos)
    seen = {_photo_hash(p) for p in pool}
    for task in tasks_list:
        for p in (prior_photos_by_task or {}).get(_task_key(station_name, task["task"]), []) or []:
            h = _photo_hash(p)
            if h not in seen:
                seen.add(h)
                pool.append(p)
    n_new = len(new_photos)
    n_prior = len(pool) - n_new

    if not pool:
        return _all_tasks_result(tasks_list, station_name, STATUS_FAIL, "No photos were uploaded.", "Please upload photos of the station."), {}

    try:
        api_key = _get_api_key()
        if not api_key:
            if _skip_without_key_enabled():
                results = _all_tasks_result(tasks_list, station_name, STATUS_PASS, "AI Verification skipped (AI_SKIP_WITHOUT_KEY is set and no API key found).")
                mapped = {}
                for i, t in enumerate(tasks_list):
                    key = _task_key(station_name, t["task"])
                    p_idx = i % len(pool)
                    mapped[key] = [pool[p_idx]]
                    results[key]["matched_photo_numbers"] = [p_idx + 1]
                return results, mapped
            return _all_tasks_result(tasks_list, station_name, STATUS_ERROR, "GEMINI_API_KEY is not configured, so photos cannot be verified.", "Contact your manager."), {}

        # --- checklist text, with per-task strictness and reference images -----------------
        checklist_lines = []
        reference_parts: list = []
        for task_id, task in enumerate(tasks_list, 1):
            key = _task_key(station_name, task["task"])
            ref = references_dict.get(key, {}) if references_dict else {}
            strictness = ref.get("strictness", 5) if isinstance(ref, dict) else 5
            ref_photos = (ref.get("photo_data") or []) if isinstance(ref, dict) else []
            if ref_photos and not isinstance(ref_photos, list):
                ref_photos = [ref_photos]

            line = f"[{task_id}] {task['task']}"
            if task.get("details"):
                line += f" (Details: {task['details']})"
            line += f" -- Strictness {strictness}/10: {_strictness_instruction(strictness)}"
            line += " -- HAS REFERENCE PHOTO(S)" if ref_photos else " -- no reference photo (use best judgment)"
            checklist_lines.append(line)

            for n, rb in enumerate(_dedupe(ref_photos), 1):
                reference_parts += [f"REFERENCE standard {n} for task [{task_id}] '{task['task']}' (clean/complete standard; the employee's photo must show this same area):", _image_part(rb)]

        retake_rules = ""
        if n_prior:
            retake_rules = f"""
RETAKES: Photos labelled NEW (1-{n_new}) are the employee's latest submission. Photos labelled PREVIOUS ATTEMPT ({n_new + 1}-{len(pool)}) are older photos from an earlier attempt, included only so tasks that were NOT re-photographed can still be judged. If a NEW photo shows the same equipment/area as a PREVIOUS ATTEMPT photo, judge ONLY the NEW photo and ignore any problems visible in the older one. Never mention, cite or penalize a PREVIOUS ATTEMPT photo when a NEW photo covers that area.
"""

        instructions = f"""You are a strict restaurant manager auditing a closing shift for the '{station_name}' station. {_date_rule(_today_eastern())}

You will receive {len(pool)} labelled photo(s) from the employee, then any labelled reference standard photos.
{retake_rules}
CHECKLIST (grade EVERY task and refer to it by its numeric ID):
{chr(10).join(checklist_lines)}

Rules:
- Look at ALL the employee's photos collectively and decide whether EACH task was completed properly. Work out which photo(s) show the equipment/area for each task.
- Employees may include unrelated or irrelevant photos. A photo only counts toward a task if it clearly shows that task's equipment/area. Ignore photos that are unrelated to every task.
- If the item/area for a task is NOT visible in ANY photo, you MUST FAIL that task.
- If a task has reference standard photo(s), strictly compare against ALL of them and also satisfy the task's Details. The employee's photo(s) MUST clearly show the exact same workspace, equipment, or area as the reference(s); otherwise FAIL. Look at what the reference actually shows must be clean or completed; do not rely on the task name alone.
- If a task has no reference photo, use your best judgment from the task name, details and ordinary logic (e.g. if a mop bucket is left in the middle of a floor that should be clean, or there is visible debris, fail it).
- Apply each task's own strictness instruction.
- For every task, matched_photo_numbers lists the photo number(s) that show the task's equipment/area (as labelled). Include the photo number(s) even on a FAIL when the area IS visible in a photo (dirty/incomplete), and return an empty list [] ONLY when no photo shows that area. It must be non-empty for a PASS."""

        contents: list = [instructions]
        for i, b in enumerate(pool, 1):
            label = "NEW" if i <= n_new else "PREVIOUS ATTEMPT"
            contents += [f"Employee photo {i} ({label}):", _image_part(b)]
        contents += reference_parts

        response = _call_gemini(api_key, contents, BulkGrade)
        return _build_bulk_results(response, tasks_list, station_name, pool)

    except AIServiceError as e:
        return _all_tasks_result(tasks_list, station_name, STATUS_ERROR, f"AI service error: {str(e)[:150]}", "Tap Re-Verify to try again."), {}
    except Exception as e:
        return _all_tasks_result(tasks_list, station_name, STATUS_ERROR, f"Unexpected error while verifying: {str(e)[:150]}", "Tap Re-Verify to try again."), {}
