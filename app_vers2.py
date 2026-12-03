import streamlit as st
st.set_page_config(page_title="Outback Station Validator", page_icon="🥩", layout="centered")

import base64
import json
from datetime import datetime
import pytz
from config import supabase, fetch_station_tasks
from ai_validator import validate_bulk_photos_with_ai
from storage_utils import (
    fetch_reference_map,
    fetch_reference_urls,
    fetch_cook_roster,
    upload_photos,
    photo_hash,
    normalize_image_bytes,
)
from ui_styling import apply_custom_css, apply_mobile_tweaks
from components import bulk_uploader, clear_uploader_buffer, cook_memory

apply_custom_css()
apply_mobile_tweaks()

try:
    with open("assets/logo.svg", "rb") as f:
        logo_data = base64.b64encode(f.read()).decode()
    st.markdown(f'<img src="data:image/svg+xml;base64,{logo_data}" class="mh-logo">', unsafe_allow_html=True)
except Exception:
    pass

FLAG_PRESETS = [
    "Already clean (AI mistake)",
    "Equipment broken / out of service",
    "Item out of stock",
    "Other",
]

SELECT_NAME_PLACEHOLDER = "— Select your name —"
OTHER_NAME_OPTION = "✏️ Other / Type my name..."


def task_key_for(station_name, task_name):
    """Generate a consistent task key for state management."""
    return f"{station_name}_{task_name}"


def match_roster_name(name, roster):
    """Return the canonical roster spelling for `name` (case-insensitive), or None."""
    target = (name or "").strip().lower()
    if not target or not roster:
        return None
    for entry in roster:
        if entry.lower() == target:
            return entry
    return None


def resolve_station_from_query(station_names):
    """Match `?station=...` URL query parameter (for station QR codes), case-insensitively."""
    try:
        raw = st.query_params.get("station")
    except Exception:
        return None
    if not raw:
        return None
    target = (raw[0] if isinstance(raw, list) else str(raw)).strip()
    if target in station_names:
        return target
    lower_map = {name.lower(): name for name in station_names}
    return lower_map.get(target.lower())


def resolve_name_from_query(roster):
    """Read optional `?name=...` URL query parameter, normalizing to roster casing if matched."""
    try:
        raw = st.query_params.get("name")
    except Exception:
        return None
    if not raw:
        return None
    target = (raw[0] if isinstance(raw, list) else str(raw)).strip()
    if not target:
        return None
    return match_roster_name(target, roster) or target


def format_photo_match_summary(matched_photos, matched_numbers=None, is_retake=False):
    """
    Build a concise diagnosis pill telling the cook whether the AI saw specific photo(s)
    or found no photo covering this task at all.
    Returns `(variant, message)` where variant is `"missing"` or `"matched"`.
    """
    photos = matched_photos or []
    if not photos:
        return (
            "missing",
            "📷 No photo matched this area — you may have missed photographing this spot.",
        )

    nums = [n for n in (matched_numbers or []) if isinstance(n, int) and n > 0]
    if nums and not is_retake:
        if len(nums) == 1:
            return ("matched", f"📸 AI checked Photo #{nums[0]}")
        joined = ", ".join(f"#{n}" for n in nums)
        return ("matched", f"📸 AI checked Photos {joined}")

    if len(photos) == 1:
        return ("matched", "📸 AI checked 1 matched photo")
    return ("matched", f"📸 AI checked {len(photos)} matched photos")


def sync_name_widgets(name, roster):
    """Sync employee_name and the keyed name-picker widget state BEFORE widgets render."""
    cleaned = (name or "").strip()
    canonical = match_roster_name(cleaned, roster) or cleaned
    st.session_state.employee_name = canonical
    if roster:
        if canonical and match_roster_name(canonical, roster):
            st.session_state["name_picker_select"] = canonical
            st.session_state.pop("name_picker_custom", None)
        elif canonical:
            st.session_state["name_picker_select"] = OTHER_NAME_OPTION
            st.session_state["name_picker_custom"] = canonical
        else:
            st.session_state["name_picker_select"] = SELECT_NAME_PLACEHOLDER
            st.session_state.pop("name_picker_custom", None)
    else:
        st.session_state["name_picker_text"] = canonical


def render_name_picker(roster):
    """Render a tap-to-pick roster dropdown (with custom-name escape hatch) or plain text input."""
    if not roster:
        if "name_picker_text" not in st.session_state:
            st.session_state["name_picker_text"] = st.session_state.employee_name
        return st.text_input(
            "Your Name",
            placeholder="Enter your name",
            key="name_picker_text",
        )

    options = [SELECT_NAME_PLACEHOLDER, *roster, OTHER_NAME_OPTION]
    if "name_picker_select" not in st.session_state or st.session_state["name_picker_select"] not in options:
        sync_name_widgets(st.session_state.employee_name, roster)

    choice = st.selectbox("Your Name", options, key="name_picker_select")
    if choice == SELECT_NAME_PLACEHOLDER:
        st.session_state.pop("name_picker_custom", None)
        return ""
    if choice == OTHER_NAME_OPTION:
        if "name_picker_custom" not in st.session_state:
            current = st.session_state.employee_name
            st.session_state["name_picker_custom"] = "" if match_roster_name(current, roster) else current
        return st.text_input(
            "Enter Your Name",
            placeholder="Type your name",
            key="name_picker_custom",
        )

    st.session_state.pop("name_picker_custom", None)
    return choice


def decode_photos(b64_list, warning_text):
    """Decode base64/data-URL photos and normalize any HEIC/oversized fallback uploads to JPEG."""
    decoded = []
    for b64_str in b64_list:
        try:
            clean_b64 = b64_str.split(",")[1] if "," in b64_str else b64_str
            raw = base64.b64decode(clean_b64)
            decoded.append(normalize_image_bytes(raw))
        except Exception:
            st.warning(warning_text)
    return decoded


def add_new_photos(target_list, new_photos):
    """Append photos to a session list, ignoring byte-identical duplicates."""
    existing = {photo_hash(p) for p in target_list}
    for p in new_photos:
        h = photo_hash(p)
        if h not in existing:
            existing.add(h)
            target_list.append(p)


def render_photo_review(photo_list, remove_key_prefix, expander_label):
    """Thumbnail gallery with per-photo remove buttons. Mutates photo_list and reruns on removal."""
    with st.expander(expander_label, expanded=False):
        idx_to_remove = None
        cols = st.columns(5)
        for idx, b_bytes in enumerate(photo_list):
            with cols[idx % 5]:
                st.image(b_bytes, width="stretch", caption=f"Photo #{idx + 1}")
                if st.button("❌", key=f"{remove_key_prefix}_{idx}", help="Remove", type="tertiary", width="stretch"):
                    idx_to_remove = idx
        if idx_to_remove is not None:
            photo_list.pop(idx_to_remove)
            st.rerun()


STATION_TASKS = fetch_station_tasks()
cook_roster = fetch_cook_roster()

st.markdown("## 🥩 Closing Protocol")

if not STATION_TASKS:
    st.error("No stations configured. Please contact your manager.")
    st.stop()

station_names = list(STATION_TASKS.keys())

# Initialize session state
if "current_station" not in st.session_state or st.session_state.current_station not in STATION_TASKS:
    st.session_state.current_station = resolve_station_from_query(station_names) or station_names[0]
if "employee_name" not in st.session_state:
    sync_name_widgets(resolve_name_from_query(cook_roster) or "", cook_roster)
if "cook_memory_hydrated" not in st.session_state:
    st.session_state.cook_memory_hydrated = bool(st.session_state.employee_name.strip())
if "_pending_cook_name" in st.session_state:
    sync_name_widgets(st.session_state.pop("_pending_cook_name"), cook_roster)
if "task_photos" not in st.session_state:
    st.session_state.task_photos = {}
if "verification_results" not in st.session_state:
    st.session_state.verification_results = None
if "pre_flag_results" not in st.session_state:
    st.session_state.pre_flag_results = {}
if "submission_complete" not in st.session_state:
    st.session_state.submission_complete = False
if "logged_at" not in st.session_state:
    st.session_state.logged_at = None
if "confirm_reset" not in st.session_state:
    st.session_state.confirm_reset = False
if "confirm_clear_photos" not in st.session_state:
    st.session_state.confirm_clear_photos = False
if "retake_attempted" not in st.session_state:
    st.session_state.retake_attempted = False
if "submission_bytes_list" not in st.session_state:
    st.session_state.submission_bytes_list = []
if "last_uploader_val" not in st.session_state:
    st.session_state.last_uploader_val = None
if "retake_bytes_list" not in st.session_state:
    st.session_state.retake_bytes_list = []
if "last_retake_uploader_val" not in st.session_state:
    st.session_state.last_retake_uploader_val = None
# {sha256: public_url} of photos already uploaded to storage, so a retried upload never re-sends them.
if "uploaded_urls" not in st.session_state:
    st.session_state.uploaded_urls = {}
# Bumped to force the custom uploader components to remount with empty state.
# Streamlit custom components keep their last value on the frontend, so simply
# clearing Python-side state lets old photos "come back" on the next rerun.
if "uploader_nonce" not in st.session_state:
    st.session_state.uploader_nonce = 0
if "retake_uploader_nonce" not in st.session_state:
    st.session_state.retake_uploader_nonce = 0


def reset_station_state():
    """Wipe every piece of per-submission state, including the uploader components."""
    st.session_state.task_photos = {}
    st.session_state.verification_results = None
    st.session_state.pre_flag_results = {}
    st.session_state.submission_complete = False
    st.session_state.logged_at = None
    st.session_state.confirm_reset = False
    st.session_state.confirm_clear_photos = False
    st.session_state.retake_attempted = False
    st.session_state.submission_bytes_list = []
    st.session_state.last_uploader_val = None
    st.session_state.retake_bytes_list = []
    st.session_state.last_retake_uploader_val = None
    st.session_state.uploaded_urls = {}
    st.session_state.uploader_nonce += 1
    st.session_state.retake_uploader_nonce += 1


# Lock Station & Name once photos are staged or verification has started, so a stray tap on the
# Station dropdown cannot accidentally wipe a cook's work.
work_in_progress = bool(st.session_state.submission_bytes_list or st.session_state.verification_results is not None)

if not work_in_progress:
    col1, col2 = st.columns(2)
    with col1:
        st.session_state.employee_name = render_name_picker(cook_roster)
    with col2:
        selected_station = st.selectbox(
            "Station",
            station_names,
            index=station_names.index(st.session_state.current_station),
        )
        if selected_station != st.session_state.current_station:
            st.session_state.current_station = selected_station
            reset_station_state()
            st.rerun()
else:
    with st.container(key="session_bar"):
        col_info, col_reset = st.columns([3, 2])
        with col_info:
            display_name = st.session_state.employee_name.strip() or "Name required"
            st.markdown(f"🧑‍🍳 **{display_name}** &nbsp;•&nbsp; 📍 **{st.session_state.current_station}**")
        with col_reset:
            if not st.session_state.submission_complete:
                if st.button("🔄 Switch Station / Start Over", width="stretch"):
                    st.session_state.confirm_reset = True

    # Safety net: if photos exist before a name was entered, keep the name picker accessible.
    if not st.session_state.employee_name.strip():
        st.session_state.employee_name = render_name_picker(cook_roster)

    if st.session_state.confirm_reset:
        st.warning("⚠️ Discard your current photos and start over?")
        c_yes, c_no = st.columns(2)
        with c_yes:
            if st.button("Yes, Start Over", type="primary", width="stretch"):
                reset_station_state()
                st.rerun()
        with c_no:
            if st.button("Keep Going", width="stretch"):
                st.session_state.confirm_reset = False
                st.rerun()

station = st.session_state.current_station
employee_name = st.session_state.employee_name

eastern = pytz.timezone('US/Eastern')
current_day = datetime.now(eastern).strftime("%A")
raw_tasks = STATION_TASKS[station]
filtered_tasks = []
daily_tasks = []
seen_task_keys = set()

for t in raw_tasks:
    task_dict = {"task": t} if isinstance(t, str) else t
    if task_dict.get("day_of_week") and task_dict["day_of_week"] != current_day:
        continue

    # Results, references and logs are all keyed by "<station>_<task>", so two tasks with the
    # same name would overwrite each other. Keep only the first.
    key = task_key_for(station, task_dict["task"])
    if key in seen_task_keys:
        continue
    seen_task_keys.add(key)

    if task_dict.get("day_of_week"):
        daily_tasks.append(task_dict)
    else:
        filtered_tasks.append(task_dict)

tasks_for_station = filtered_tasks + daily_tasks

st.subheader(f"{station} Duties")
count_summary = f"{len(tasks_for_station)} tasks today — {len(filtered_tasks)} daily"
if daily_tasks:
    count_summary += f" + {len(daily_tasks)} {current_day} deep clean"
st.caption(count_summary)

# --- MODE 1: BULK COLLECTION ---
if st.session_state.verification_results is None:

    if daily_tasks:
        deep_clean_list = " • ".join(t["task"] for t in daily_tasks)
        st.warning(f"📅 **Today's Deep Clean ({current_day}):** {deep_clean_list}")

    st.markdown("### 1. Snap Photos")
    st.info("📸 Use your phone's camera to snap photos of your station, then upload them all at once below.")

    with st.expander(f"📋 View Station Checklist ({len(tasks_for_station)} tasks)", expanded=False):
        st.markdown("**Main Tasks**")
        for task_dict in filtered_tasks:
            display_task = f"**{task_dict['task']}**"
            st.markdown(f"- {display_task}")
            if task_dict.get("details"):
                st.caption(f"  *Details: {task_dict['details']}*")

        if daily_tasks:
            st.markdown("---")
            st.markdown(f"**{current_day} Deep Clean Tasks**")
            for task_dict in daily_tasks:
                display_task = f"**{task_dict['task']}** ({task_dict['day_of_week']} Deep Clean)"
                st.markdown(f"- {display_task}")
                if task_dict.get("details"):
                    st.caption(f"  *Details: {task_dict['details']}*")

    st.markdown("### 2. Upload & Process")

    if not employee_name.strip() and not st.session_state.submission_bytes_list:
        prompt_msg = (
            "👆 Select your name above to unlock photo upload."
            if cook_roster
            else "👆 Enter your name above to unlock photo upload."
        )
        st.info(prompt_msg)
    else:
        # Custom bulk uploader component (client-side compression for Android)
        main_uploader_key = f"bulk_uploader_comp_{st.session_state.uploader_nonce}"
        compressed_base64_list = bulk_uploader(
            key=main_uploader_key,
            show_camera=False,
            gallery_label="📁 Select Station Photos",
        )

        if compressed_base64_list and compressed_base64_list != st.session_state.last_uploader_val:
            st.session_state.last_uploader_val = compressed_base64_list
            add_new_photos(
                st.session_state.submission_bytes_list,
                decode_photos(compressed_base64_list, "⚠️ One photo failed to process. Skipping..."),
            )
            # Remount the component so it starts empty and can't re-emit this batch
            clear_uploader_buffer(main_uploader_key)
            st.session_state.confirm_clear_photos = False
            st.session_state.uploader_nonce += 1
            st.session_state.last_uploader_val = None
            st.rerun()

        if st.session_state.submission_bytes_list:
            photo_count = len(st.session_state.submission_bytes_list)
            st.success(f"✅ {photo_count} photo{'s' if photo_count != 1 else ''} ready")

            if not st.session_state.confirm_clear_photos:
                if st.button("🗑️ Clear All Photos", type="tertiary", width="stretch"):
                    st.session_state.confirm_clear_photos = True
                    st.rerun()
            else:
                st.warning(f"⚠️ Remove all {photo_count} staged photo{'s' if photo_count != 1 else ''}?")
                c_clear_yes, c_clear_no = st.columns(2)
                with c_clear_yes:
                    if st.button("Yes, Clear All", type="primary", width="stretch"):
                        st.session_state.submission_bytes_list = []
                        st.session_state.confirm_clear_photos = False
                        st.session_state.uploader_nonce += 1
                        st.session_state.last_uploader_val = None
                        st.rerun()
                with c_clear_no:
                    if st.button("Keep Photos", width="stretch"):
                        st.session_state.confirm_clear_photos = False
                        st.rerun()

            render_photo_review(st.session_state.submission_bytes_list, "remove_thumb", "🔍 Review & Edit Photos")
        else:
            st.session_state.confirm_clear_photos = False

        if st.button(
            "🤖 Process & Verify Station",
            type="primary",
            width="stretch",
            disabled=not st.session_state.submission_bytes_list
        ):
            if not employee_name.strip():
                st.error("Your name is required before verifying.")
            else:
                with st.spinner("🤖 AI analyzing photos... This may take 15-30 seconds on mobile..."):
                    try:
                        task_keys = [task_key_for(station, t["task"]) for t in tasks_for_station]
                        try:
                            references = fetch_reference_map(task_keys)
                        except Exception as e:
                            references = {}
                            st.warning(f"⚠️ Could not load reference images: {str(e)[:50]}...")

                        results, mapped_photos = validate_bulk_photos_with_ai(
                            tasks_for_station,
                            station,
                            references,
                            st.session_state.submission_bytes_list
                        )

                        st.session_state.verification_results = results
                        st.session_state.task_photos = mapped_photos
                        st.rerun()

                    except Exception as e:
                        st.error(f"AI verification failed: {str(e)[:100]}...")
                        st.info("Try refreshing the page and uploading again.")


# --- MODE 2: RESULTS SCREEN ---
else:
    results = st.session_state.verification_results
    needs_attention = []
    flagged_tasks = []
    passed_tasks = []
    has_errors = False

    for task_dict in tasks_for_station:
        task_key = task_key_for(station, task_dict["task"])
        res = results.get(task_key, {"status": "ERROR", "reason": "No result found."})
        status = res.get("status")
        if status == "PASS":
            passed_tasks.append((task_dict, res))
        elif status == "NEEDS_REVIEW":
            flagged_tasks.append((task_dict, res))
        else:
            if status == "ERROR":
                has_errors = True
            needs_attention.append((task_dict, res))

    total_tasks = max(1, len(tasks_for_station))
    resolved_count = len(passed_tasks) + len(flagged_tasks)
    all_resolved = len(needs_attention) == 0

    st.header("📋 Verification Results")
    st.progress(resolved_count / total_tasks)

    if not all_resolved:
        summary_parts = [f"**{len(passed_tasks)} / {len(tasks_for_station)} Passed**"]
        summary_parts.append(f"**{len(needs_attention)} need attention**")
        if flagged_tasks:
            summary_parts.append(f"**{len(flagged_tasks)} flagged for manager**")
        st.markdown(" • ".join(summary_parts))

        # Fetch reference image URLs once for failed tasks (uses cached DB rows, no server image download)
        try:
            ref_urls_by_key = fetch_reference_urls([
                task_key_for(station, td["task"]) for td, _ in needs_attention
            ])
        except Exception:
            ref_urls_by_key = {}

        st.markdown("### ❗ Needs Retake / Attention")
        for idx, (task_dict, res) in enumerate(needs_attention):
            task = task_dict["task"]
            display_task = f"**{task}** ({task_dict['day_of_week']} Deep Clean)" if task_dict.get("day_of_week") else f"**{task}**"
            task_key = task_key_for(station, task)
            card_variant = "warn" if res.get("status") == "ERROR" else "fail"

            with st.container(key=f"task_card_{card_variant}_{idx}"):
                st.markdown(display_task)
                if task_dict.get("details"):
                    with st.expander("ℹ️ Task Details", expanded=False):
                        st.write(task_dict["details"])

                if res["status"] == "FAIL":
                    matched_photos = st.session_state.task_photos.get(task_key) or []
                    if not isinstance(matched_photos, list):
                        matched_photos = [matched_photos]
                    matched_nums = res.get("matched_photo_numbers") or []
                    match_variant, match_text = format_photo_match_summary(
                        matched_photos,
                        matched_nums,
                        is_retake=st.session_state.retake_attempted,
                    )
                    badge_cls = "photo-match-badge missing" if match_variant == "missing" else "photo-match-badge"
                    st.markdown(f'<div class="{badge_cls}">{match_text}</div>', unsafe_allow_html=True)

                    st.error(f"❌ FAILED: {res['reason']}")
                    if res.get("feedback"):
                        st.warning(f"🔍 AI Feedback: {res['feedback']}")

                    if matched_photos:
                        photo_noun = "Photo" if len(matched_photos) == 1 else "Photos"
                        with st.expander(f"🖼️ View {photo_noun} AI Checked ({len(matched_photos)})", expanded=False):
                            for i, photo_bytes in enumerate(matched_photos):
                                if matched_nums and i < len(matched_nums) and not st.session_state.retake_attempted:
                                    cap = f"Photo #{matched_nums[i]}"
                                else:
                                    cap = f"Matched Photo {i + 1}" if len(matched_photos) > 1 else "Matched Photo"
                                st.image(photo_bytes, width="stretch", caption=cap)
                elif res["status"] == "ERROR":
                    st.warning(f"⚠️ COULD NOT VERIFY: {res['reason']}")
                elif res["status"] == "RETAKEN":
                    st.info("🔄 Photo updated. Ready for re-verification.")

                # Show clean reference example photo(s) when available
                example_urls = ref_urls_by_key.get(task_key, [])
                if example_urls:
                    with st.expander("👀 View Clean Example", expanded=False):
                        for i, url in enumerate(example_urls):
                            caption = f"Clean Standard {i + 1}" if len(example_urls) > 1 else "Clean Standard"
                            st.image(url, width="stretch", caption=caption)

                # Escape hatch for broken equipment, out-of-stock items, or AI false fails
                if res["status"] == "FAIL":
                    with st.expander("🚩 Can't fix this? Flag for Manager", expanded=False):
                        st.caption("Use this if equipment is broken, an item is out of stock, or the AI made a mistake.")
                        preset = st.selectbox("Reason", FLAG_PRESETS, key=f"flag_preset_{task_key}")
                        extra_note = st.text_input(
                            "Short note for manager",
                            placeholder="Optional details (required if 'Other')",
                            key=f"flag_note_{task_key}",
                        )
                        if st.button("🚩 Flag for Manager Review", key=f"flag_btn_{task_key}", width="stretch"):
                            note_clean = extra_note.strip()
                            if preset == "Other" and not note_clean:
                                st.error("Please enter a short note explaining the issue.")
                            else:
                                final_note = (
                                    f"{preset}: {note_clean}"
                                    if (note_clean and preset != "Other")
                                    else (note_clean or preset)
                                )
                                st.session_state.pre_flag_results[task_key] = dict(res)
                                st.session_state.verification_results[task_key] = {
                                    "status": "NEEDS_REVIEW",
                                    "reason": final_note,
                                    "feedback": "",
                                }
                                st.rerun()

        st.markdown("---")

        # Retake uploader directly below the failed tasks (no scrolling past passed tasks)
        st.markdown("### 📸 Snap Retakes")
        if has_errors:
            st.info("Some tasks could not be verified because of a service issue. Tap **Re-Verify Failed Tasks** to try again, or add new photos first.")
        else:
            st.info("Snap a retake photo directly with your camera or pick from your gallery. AI will match each retake automatically.")

        retake_uploader_key = f"retake_bulk_uploader_{st.session_state.retake_uploader_nonce}"
        retake_compressed_b64 = bulk_uploader(
            key=retake_uploader_key,
            show_camera=True,
            camera_label="📷 Snap Retake Now",
            gallery_label="📁 Pick Retakes from Gallery",
        )

        if retake_compressed_b64 and retake_compressed_b64 != st.session_state.last_retake_uploader_val:
            st.session_state.last_retake_uploader_val = retake_compressed_b64
            add_new_photos(
                st.session_state.retake_bytes_list,
                decode_photos(retake_compressed_b64, "⚠️ One retake photo failed to process. Skipping..."),
            )
            # Remount the component so it starts empty and can't re-emit this batch
            clear_uploader_buffer(retake_uploader_key)
            st.session_state.retake_uploader_nonce += 1
            st.session_state.last_retake_uploader_val = None
            st.rerun()

        if st.session_state.retake_bytes_list:
            st.success(f"✅ {len(st.session_state.retake_bytes_list)} retake photo(s) ready")
            render_photo_review(st.session_state.retake_bytes_list, "remove_retake", "🔍 Review & Edit Retakes")

        if st.button(
            "Re-Verify Failed Tasks",
            type="primary",
            width="stretch",
            disabled=not (st.session_state.retake_bytes_list or has_errors)
        ):
            with st.spinner("🤖 Re-checking updated photos..."):
                try:
                    failed_tasks = []
                    prior_photos = {}

                    for task_dict, current_result in needs_attention:
                        task_key = task_key_for(station, task_dict["task"])
                        failed_tasks.append(task_dict)
                        # Give the AI the photos from the earlier attempt too, so a task that
                        # needs several photos is not judged on the retakes alone. If the earlier
                        # attempt never produced a match (e.g. a service error), fall back to
                        # the full original submission.
                        earlier = st.session_state.task_photos.get(task_key)
                        if not earlier and (not current_result or current_result.get("status") == "ERROR"):
                            earlier = st.session_state.submission_bytes_list
                        prior_photos[task_key] = list(earlier or [])

                    if failed_tasks:
                        try:
                            references = fetch_reference_map([task_key_for(station, t["task"]) for t in failed_tasks])
                        except Exception as e:
                            references = {}
                            st.warning(f"⚠️ Could not load reference images: {str(e)[:50]}...")

                        results_subset, mapped_photos = validate_bulk_photos_with_ai(
                            failed_tasks,
                            station,
                            references,
                            st.session_state.retake_bytes_list,
                            prior_photos_by_task=prior_photos
                        )

                        for task_key, result in results_subset.items():
                            st.session_state.verification_results[task_key] = result
                            if task_key in mapped_photos:
                                st.session_state.task_photos[task_key] = mapped_photos[task_key]
                            elif result.get("status") != "ERROR":
                                st.session_state.task_photos.pop(task_key, None)

                        st.session_state.retake_attempted = True

                        # Clear retake queue after verification
                        st.session_state.retake_bytes_list = []
                        st.session_state.last_retake_uploader_val = None
                        st.session_state.retake_uploader_nonce += 1

                    st.rerun()

                except Exception as e:
                    st.error(f"Re-verification failed: {str(e)[:100]}...")

        if flagged_tasks:
            st.markdown("---")
            with st.expander(f"🚩 {len(flagged_tasks)} Flagged for Manager Review", expanded=True):
                for task_dict, res in flagged_tasks:
                    task_key = task_key_for(station, task_dict["task"])
                    col_flag_txt, col_undo = st.columns([4, 1])
                    with col_flag_txt:
                        st.warning(f"🚩 **{task_dict['task']}** — {res['reason']}")
                    with col_undo:
                        if st.button("Undo", key=f"undo_flag_{task_key}", width="stretch"):
                            prev = st.session_state.pre_flag_results.pop(
                                task_key,
                                {"status": "FAIL", "reason": "Unflagged for retake.", "feedback": ""},
                            )
                            st.session_state.verification_results[task_key] = prev
                            st.rerun()

        if passed_tasks:
            with st.expander(f"✅ {len(passed_tasks)} Passed Tasks", expanded=False):
                for task_dict, res in passed_tasks:
                    st.markdown(f"- ✅ **{task_dict['task']}** — {res['reason']}")

    else:
        if not st.session_state.get("submission_complete", False):
            current_time = datetime.now(eastern).strftime("%Y-%m-%d %H:%M:%S")
            # Passed tasks must have at least one verified photo; flagged tasks may or may not have one.
            missing_photo_tasks = [
                t["task"] for t in tasks_for_station
                if results.get(task_key_for(station, t["task"]), {}).get("status") == "PASS"
                and not st.session_state.task_photos.get(task_key_for(station, t["task"]))
            ]

            if missing_photo_tasks:
                st.error(f"Missing photo(s) for task: {missing_photo_tasks[0]}")
            else:
                with st.spinner("📤 Uploading final logs..."):
                    try:
                        # Upload every distinct photo once, in parallel (retries skip finished uploads)
                        all_photos = []
                        for t in tasks_for_station:
                            photos = st.session_state.task_photos.get(task_key_for(station, t["task"])) or []
                            all_photos.extend(photos if isinstance(photos, list) else [photos])
                        url_by_hash = upload_photos(all_photos, st.session_state.uploaded_urls)

                        # One insert for the whole checkout: all-or-nothing, so a retry can't duplicate rows
                        rows = []
                        for t in tasks_for_station:
                            task_key = task_key_for(station, t["task"])
                            res = results[task_key]
                            photos = st.session_state.task_photos.get(task_key) or []
                            photos = photos if isinstance(photos, list) else [photos]
                            if res.get("status") == "NEEDS_REVIEW":
                                note = (res.get("reason") or "Flagged by closer").strip()[:200]
                                row_status = f"NEEDS_REVIEW: {note}"
                            else:
                                row_status = "APPROVED"
                            rows.append({
                                "timestamp": current_time,
                                "employee_name": employee_name.strip(),
                                "station": f"{station} - {t['task']}",
                                "image_url": json.dumps([url_by_hash[photo_hash(p)] for p in photos]),
                                "status": row_status,
                            })
                        supabase.table("closing_logs").insert(rows).execute()

                        st.session_state.logged_at = current_time
                        st.session_state.submission_complete = True
                        st.rerun()
                    except Exception as e:
                        st.error(f"Upload error: {str(e)[:150]}...")
                        st.button("🔄 Retry Upload", type="primary", width="stretch")
        else:
            logged_at = st.session_state.logged_at or ""
            if flagged_tasks:
                st.success(
                    f"🎉 Checkout logged for **{station}** ({employee_name.strip()}) at {logged_at} — "
                    f"{len(passed_tasks)} passed, {len(flagged_tasks)} flagged for manager review."
                )
            else:
                st.success(f"🎉 All duties passed and logged successfully! ({station} — {employee_name.strip()} — {logged_at})")
            st.balloons()

            if flagged_tasks:
                with st.expander(f"🚩 {len(flagged_tasks)} Flagged for Manager Review", expanded=True):
                    for task_dict, res in flagged_tasks:
                        st.warning(f"🚩 **{task_dict['task']}** — {res['reason']}")

            if passed_tasks:
                with st.expander(f"✅ {len(passed_tasks)} Passed Tasks", expanded=False):
                    for task_dict, res in passed_tasks:
                        st.markdown(f"- ✅ **{task_dict['task']}** — {res['reason']}")

            if st.button("Close Shift & Restart", type="primary", width="stretch"):
                reset_station_state()
                st.rerun()

# Persist/recall the cook's name privately on their phone via browser localStorage
remembered_name = cook_memory(save_name=st.session_state.employee_name.strip(), key="cook_memory")
if st.session_state.employee_name.strip():
    st.session_state.cook_memory_hydrated = True
elif remembered_name and not st.session_state.cook_memory_hydrated:
    st.session_state._pending_cook_name = remembered_name
    st.session_state.cook_memory_hydrated = True
    st.rerun()
