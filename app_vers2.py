import streamlit as st
st.set_page_config(page_title="Outback Station Validator", page_icon="🥩", layout="centered")

import base64
import json
from datetime import datetime
import pytz
from config import supabase, fetch_station_tasks
from ai_validator import validate_bulk_photos_with_ai
from storage_utils import fetch_reference_map, upload_photos, photo_hash
from ui_styling import apply_custom_css, apply_mobile_tweaks
from components import bulk_uploader

apply_custom_css()
apply_mobile_tweaks()

try:
    with open("assets/logo.svg", "rb") as f:
        logo_data = base64.b64encode(f.read()).decode()
    st.markdown(f'<img src="data:image/svg+xml;base64,{logo_data}" class="mh-logo">', unsafe_allow_html=True)
except Exception:
    pass


def task_key_for(station_name, task_name):
    """Generate a consistent task key for state management."""
    return f"{station_name}_{task_name}"


def decode_photos(b64_list, warning_text):
    """Decode a list of (possibly data-URL) base64 strings into raw bytes, skipping bad ones."""
    decoded = []
    for b64_str in b64_list:
        try:
            clean_b64 = b64_str.split(",")[1] if "," in b64_str else b64_str
            decoded.append(base64.b64decode(clean_b64))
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
                st.image(b_bytes, width="stretch")
                if st.button("❌", key=f"{remove_key_prefix}_{idx}", help="Remove", width="stretch"):
                    idx_to_remove = idx
        if idx_to_remove is not None:
            photo_list.pop(idx_to_remove)
            st.rerun()


STATION_TASKS = fetch_station_tasks()

st.markdown("## 🥩 Closing Protocol")

col1, col2 = st.columns(2)
with col1:
    employee_name = st.text_input("Employee Identifier", placeholder="Your name")
with col2:
    if not STATION_TASKS:
        st.error("No stations configured. Please contact your manager.")
        st.stop()

    if "current_station" not in st.session_state:
        st.session_state.current_station = list(STATION_TASKS.keys())[0]
    station = st.selectbox("Station", list(STATION_TASKS.keys()))

# Initialize session state
if "task_photos" not in st.session_state:
    st.session_state.task_photos = {}
if "verification_results" not in st.session_state:
    st.session_state.verification_results = None
if "submission_complete" not in st.session_state:
    st.session_state.submission_complete = False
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
    st.session_state.submission_complete = False
    st.session_state.submission_bytes_list = []
    st.session_state.last_uploader_val = None
    st.session_state.retake_bytes_list = []
    st.session_state.last_retake_uploader_val = None
    st.session_state.uploaded_urls = {}
    st.session_state.uploader_nonce += 1
    st.session_state.retake_uploader_nonce += 1


if station != st.session_state.current_station:
    st.session_state.current_station = station
    reset_station_state()
    st.rerun()

st.subheader(f"{station} Duties")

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

# --- MODE 1: BULK COLLECTION ---
if st.session_state.verification_results is None:

    st.markdown("### 1. Snap Photos")
    st.info("📸 Use your phone's native camera to snap photos. Upload them all at once below.")

    with st.expander("📋 View Station Checklist", expanded=False):
        st.markdown("**Main Tasks**")
        for task_dict in filtered_tasks:
            display_task = f"**{task_dict['task']}**"
            st.markdown(f"- {display_task}")
            if task_dict.get("details"):
                st.caption(f"  *Details: {task_dict['details']}*")

        if daily_tasks:
            st.markdown("---")
            st.markdown("**Deep Clean Tasks**")
            for task_dict in daily_tasks:
                display_task = f"**{task_dict['task']}** ({task_dict['day_of_week']} Deep Clean)"
                st.markdown(f"- {display_task}")
                if task_dict.get("details"):
                    st.caption(f"  *Details: {task_dict['details']}*")

    st.markdown("### 2. Upload & Process")

    # Custom bulk uploader component (client-side compression for Android)
    compressed_base64_list = bulk_uploader(key=f"bulk_uploader_comp_{st.session_state.uploader_nonce}")

    if compressed_base64_list and compressed_base64_list != st.session_state.last_uploader_val:
        st.session_state.last_uploader_val = compressed_base64_list
        add_new_photos(
            st.session_state.submission_bytes_list,
            decode_photos(compressed_base64_list, "⚠️ One photo failed to process. Skipping..."),
        )
        # Remount the component so it starts empty and can't re-emit this batch
        st.session_state.uploader_nonce += 1
        st.session_state.last_uploader_val = None
        st.rerun()

    if st.session_state.submission_bytes_list:
        st.success(f"✅ {len(st.session_state.submission_bytes_list)} photos ready")

        if st.button("🗑️ Clear All Photos", width="stretch"):
            st.session_state.submission_bytes_list = []
            st.session_state.uploader_nonce += 1
            st.session_state.last_uploader_val = None
            st.rerun()

        render_photo_review(st.session_state.submission_bytes_list, "remove_thumb", "🔍 Review & Edit Photos")

    if st.button(
        "🤖 Process & Verify Station",
        type="primary",
        width="stretch",
        disabled=not st.session_state.submission_bytes_list
    ):
        if not employee_name.strip():
            st.error("Employee Identifier is required.")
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
    st.header("📋 Verification Results")
    results = st.session_state.verification_results
    all_passed = True
    has_errors = False

    for idx, task_dict in enumerate(tasks_for_station):
        task = task_dict["task"]
        if task_dict.get('day_of_week'):
            display_task = f"**{task}** ({task_dict['day_of_week']} Deep Clean)"
        else:
            display_task = f"**{task}**"

        task_key = task_key_for(station, task)
        res = results.get(task_key, {"status": "ERROR", "reason": "No result found."})

        with st.container():
            st.markdown(f"{display_task}")
            if task_dict.get("details"):
                with st.expander("ℹ️ Details"):
                    st.write(task_dict["details"])

            if res["status"] == "FAIL":
                all_passed = False
                st.error(f"❌ FAILED: {res['reason']}")
                if res.get("feedback"):
                    st.warning(f"🔍 AI Feedback: {res['feedback']}")

            elif res["status"] == "ERROR":
                all_passed = False
                has_errors = True
                st.warning(f"⚠️ COULD NOT VERIFY: {res['reason']}")

            elif res["status"] == "RETAKEN":
                all_passed = False
                st.info("🔄 Photo updated. Ready for re-verification.")

            else:
                st.success(f"✅ PASSED: {res['reason']}")

        st.markdown("---")

    if not all_passed:
        st.markdown("### 📸 Snap Retakes")
        if has_errors:
            st.info("Some tasks could not be verified because of an AI/service problem, not because of your photos. Tap **Re-Verify Failed Tasks** to try again, or add new photos first.")
        else:
            st.info("Upload photos for any failed tasks above. Our AI will automatically figure out which photo belongs to which task.")

        retake_compressed_b64 = bulk_uploader(key=f"retake_bulk_uploader_{st.session_state.retake_uploader_nonce}")

        if retake_compressed_b64 and retake_compressed_b64 != st.session_state.last_retake_uploader_val:
            st.session_state.last_retake_uploader_val = retake_compressed_b64
            add_new_photos(
                st.session_state.retake_bytes_list,
                decode_photos(retake_compressed_b64, "⚠️ One retake photo failed to process. Skipping..."),
            )
            # Remount the component so it starts empty and can't re-emit this batch
            st.session_state.retake_uploader_nonce += 1
            st.session_state.last_retake_uploader_val = None
            st.rerun()

        if st.session_state.retake_bytes_list:
            st.success(f"✅ {len(st.session_state.retake_bytes_list)} retake photos ready")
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

                    for task_dict in tasks_for_station:
                        task_key = task_key_for(station, task_dict["task"])
                        current_result = st.session_state.verification_results.get(task_key)
                        if not current_result or current_result.get("status") != "PASS":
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

                        st.session_state.task_photos.update(mapped_photos)

                        # Clear retake queue after verification
                        st.session_state.retake_bytes_list = []
                        st.session_state.last_retake_uploader_val = None
                        st.session_state.retake_uploader_nonce += 1

                    st.rerun()

                except Exception as e:
                    st.error(f"Re-verification failed: {str(e)[:100]}...")

    if all_passed:
        if not st.session_state.get("submission_complete", False):
            current_time = datetime.now(eastern).strftime("%Y-%m-%d %H:%M:%S")
            missing_photo_tasks = [
                t["task"] for t in tasks_for_station
                if not st.session_state.task_photos.get(task_key_for(station, t["task"]))
            ]

            if missing_photo_tasks:
                st.error(f"Missing photo(s) for task: {missing_photo_tasks[0]}")
            else:
                with st.spinner("📤 Uploading final logs..."):
                    try:
                        # Upload every distinct photo once, in parallel (retries skip finished uploads)
                        all_photos = []
                        for t in tasks_for_station:
                            photos = st.session_state.task_photos[task_key_for(station, t["task"])]
                            all_photos.extend(photos if isinstance(photos, list) else [photos])
                        url_by_hash = upload_photos(all_photos, st.session_state.uploaded_urls)

                        # One insert for the whole checkout: all-or-nothing, so a retry can't duplicate rows
                        rows = []
                        for t in tasks_for_station:
                            photos = st.session_state.task_photos[task_key_for(station, t["task"])]
                            photos = photos if isinstance(photos, list) else [photos]
                            rows.append({
                                "timestamp": current_time,
                                "employee_name": employee_name.strip(),
                                "station": f"{station} - {t['task']}",
                                "image_url": json.dumps([url_by_hash[photo_hash(p)] for p in photos]),
                                "status": "APPROVED"
                            })
                        supabase.table("closing_logs").insert(rows).execute()

                        st.session_state.submission_complete = True
                        st.rerun()
                    except Exception as e:
                        st.error(f"Upload error: {str(e)[:150]}...")
                        st.button("🔄 Retry Upload", type="primary", width="stretch")
        else:
            st.success("🎉 All duties passed and logged successfully!")
            st.balloons()

            if st.button("Close Shift & Restart"):
                reset_station_state()
                st.rerun()
