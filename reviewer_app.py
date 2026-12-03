import streamlit as st
st.set_page_config(page_title="Manager Command Center", page_icon="👁️", layout="wide")

import pandas as pd
import base64
import json
from datetime import datetime, timedelta
from urllib.parse import urlencode
import pytz
from config import supabase, fetch_station_tasks
from ui_styling import apply_custom_css
from ai_validator import validate_photo_with_ai
from storage_utils import (
    parse_photo_urls,
    download_images,
    upload_photos,
    clear_reference_cache,
    fetch_cook_roster,
    save_cook_roster,
    photo_hash,
    normalize_image_bytes,
)

LOG_PAGE_SIZE = 200
DATA_CACHE_TTL_SECONDS = 30


@st.cache_data(ttl=DATA_CACHE_TTL_SECONDS, show_spinner=False)
def fetch_ai_references():
    """All AI reference rows keyed by task_key (URLs only, so this is small)."""
    response = supabase.table('ai_references').select('task_key, photo_data, strictness').execute()
    return {row['task_key']: row for row in response.data}


@st.cache_data(ttl=DATA_CACHE_TTL_SECONDS, show_spinner=False)
def fetch_logs(date_filter, limit):
    """
    Most recent `limit` log rows for the chosen date range (newest first).
    Raises on database errors; the caller shows the message.
    """
    eastern = pytz.timezone('US/Eastern')
    now_eastern = datetime.now(eastern)

    query = supabase.table('closing_logs').select('id, timestamp, employee_name, station, image_url, status')

    # Timestamps are saved as strings like "2023-10-15 14:30:00" in Eastern Time natively
    if date_filter == "Today":
        query = query.gte("timestamp", now_eastern.strftime("%Y-%m-%d 00:00:00"))
    elif date_filter == "Yesterday":
        yesterday = now_eastern - timedelta(days=1)
        query = (
            query.gte("timestamp", yesterday.strftime("%Y-%m-%d 00:00:00"))
            .lte("timestamp", yesterday.strftime("%Y-%m-%d 23:59:59"))
        )
    elif date_filter == "Last 7 Days":
        last_week = now_eastern - timedelta(days=7)
        query = query.gte("timestamp", last_week.strftime("%Y-%m-%d 00:00:00"))

    return query.order('id', desc=True).limit(limit).execute().data


@st.dialog("Test AI Strictness")
def test_strictness_dialog(task_key, current_strictness, ref_data, task_details=""):
    st.write(f"Testing strictness for: **{task_key.split('_', 1)[1]}** (Strictness: {current_strictness}/10)")

    from components import bulk_uploader

    test_image_b64_list = bulk_uploader(key=f"modal_test_{task_key}")

    test_bytes_list = []
    if test_image_b64_list and len(test_image_b64_list) > 0:
        for b64 in test_image_b64_list:
            try:
                clean_b64 = b64.split(",")[1] if "," in b64 else b64
                test_bytes_list.append(normalize_image_bytes(base64.b64decode(clean_b64)))
            except Exception:
                pass
        if test_bytes_list:
            st.success(f"{len(test_bytes_list)} test photo(s) loaded!")
        else:
            st.error("Failed to process test photo(s).")

    if test_bytes_list and st.button("Run Test", type="primary"):
        # Determine which baseline to use
        baseline_bytes_list = []
        if ref_data and ref_data.get('photo_data'):
            baseline_bytes_list = download_images(parse_photo_urls(ref_data['photo_data']))

        if not baseline_bytes_list:
            st.warning("You must save at least one Reference image first before testing.")
        else:
            with st.spinner("Testing strictness..."):
                ai_res = validate_photo_with_ai(baseline_bytes_list, test_bytes_list, current_strictness, task_key.split('_', 1)[1], task_details=task_details)
            if ai_res['status'] == 'PASS':
                st.success(f"✅ PASSED: {ai_res['reason']}")
            elif ai_res['status'] == 'ERROR':
                st.warning(f"⚠️ COULD NOT VERIFY: {ai_res['reason']}")
            else:
                st.error(f"❌ FAILED: {ai_res['reason']}")
                if ai_res.get('feedback'):
                    st.warning(f"🔍 AI Feedback: {ai_res['feedback']}")


apply_custom_css()

try:
    with open("assets/logo.svg", "rb") as f:
        logo_data = base64.b64encode(f.read()).decode()
    st.sidebar.markdown(f'<img src="data:image/svg+xml;base64,{logo_data}" class="mh-logo">', unsafe_allow_html=True)
except:
    pass

@st.dialog("Configure AI Reference Standard")
def ai_reference_dialog(task_key, current_strictness, ref_data):
    st.markdown(f"**Task:** {task_key.split('_', 1)[1]}")
    st.markdown("---")

    from components import bulk_uploader

    existing_urls = parse_photo_urls(ref_data.get('photo_data')) if ref_data else []

    # Initialize session state for urls if not present
    state_key = f"ref_urls_{task_key}"
    if state_key not in st.session_state:
        st.session_state[state_key] = existing_urls

    if st.session_state[state_key]:
        st.markdown("**Existing Reference Photos**")
        cols = st.columns(len(st.session_state[state_key]) if len(st.session_state[state_key]) > 0 else 1)
        for idx, url in enumerate(st.session_state[state_key]):
            with cols[idx % len(cols)]:
                st.image(url, width="stretch")
                if st.button("❌ Remove", key=f"rm_ref_{task_key}_{idx}", type="tertiary", width="stretch"):
                    st.session_state[state_key].pop(idx)
                    st.rerun()

    # Uploader for new reference. The nonce is bumped after a save so the component remounts
    # empty (it would otherwise keep re-emitting photos that were already saved).
    nonce_key = f"ref_nonce_{task_key}"
    if nonce_key not in st.session_state:
        st.session_state[nonce_key] = 0

    st.markdown("Upload New Reference Photos")
    new_image_b64_list = bulk_uploader(key=f"up_{task_key}_{st.session_state[nonce_key]}")

    new_bytes_list = []
    if new_image_b64_list and len(new_image_b64_list) > 0:
        for b64 in new_image_b64_list:
            try:
                clean_b64 = b64.split(",")[1] if "," in b64 else b64
                new_bytes_list.append(normalize_image_bytes(base64.b64decode(clean_b64)))
            except Exception:
                st.error("Failed to process one or more reference photos.")
        if new_bytes_list:
            st.success(f"{len(new_bytes_list)} photo(s) staged for saving!")

    # Strictness slider
    new_strictness = st.slider(
        "AI Strictness Level",
        min_value=1, max_value=10, value=current_strictness,
        help="1 = Very loose (passes almost anything), 10 = Very strict (must look exactly like reference)",
        key=f"slider_{task_key}"
    )

    if st.button("Save AI Settings", type="primary", width="stretch"):
        update_data = {"strictness": new_strictness}

        # Determine if we need to require an image
        if not new_bytes_list and not st.session_state[state_key]:
            st.error("You must upload or keep at least one image to create/update a reference.")
            return

        final_urls = list(st.session_state[state_key])

        if new_bytes_list:
            try:
                # Parallel, de-duplicated upload to Supabase Storage
                url_by_hash = upload_photos(new_bytes_list, prefix="ref_")
                final_urls.extend(url_by_hash[h] for h in dict.fromkeys(photo_hash(b) for b in new_bytes_list))
            except Exception as upload_err:
                st.error(f"Failed to upload image to storage: {upload_err}")
                return

        update_data["photo_data"] = json.dumps(final_urls)

        try:
            if ref_data:
                # Update existing
                supabase.table('ai_references').update(update_data).eq('task_key', task_key).execute()
            else:
                # Insert new
                update_data["task_key"] = task_key
                supabase.table('ai_references').insert(update_data).execute()

            st.success("Settings saved successfully!")
            st.session_state[state_key] = final_urls
            st.session_state[nonce_key] += 1
            fetch_ai_references.clear()
            clear_reference_cache()
            st.rerun()
        except Exception as e:
            st.error(f"Failed to save settings: {e}")


def check_password():
    def password_entered():
        manager_pass = st.secrets.get("MANAGER_PASSWORD", "manager123")
        if st.session_state["password_input"] == manager_pass:
            st.session_state["password_correct"] = True
            del st.session_state["password_input"]
        else:
            st.session_state["password_correct"] = False

    if "password_correct" not in st.session_state:
        st.text_input("Enter Manager Access Code", type="password", on_change=password_entered, key="password_input")
        return False
    elif not st.session_state["password_correct"]:
        st.text_input("Enter Manager Access Code", type="password", on_change=password_entered, key="password_input")
        st.error("Access Denied. Incorrect verification code.")
        return False
    return True

if not check_password():
    st.stop()

st.title("👁️ Manager Operations Review Dashboard")
st.markdown("Remote verification portal for live shift closing logs and photographic proof.")
st.markdown("---")

tab1, tab2, tab3 = st.tabs(["📋 Review Logs", "🤖 AI Verification Setup", "⚙️ Station Configuration"])

with tab1:
    # Date Filter UI
    col_filter, col_refresh, _ = st.columns([1, 1, 2])
    with col_filter:
        date_filter = st.selectbox(
            "Filter Logs By Date",
            ["Today", "Yesterday", "Last 7 Days", "All Time"]
        )
    with col_refresh:
        st.markdown("<div style='height: 1.9rem'></div>", unsafe_allow_html=True)
        if st.button("🔄 Refresh Logs", width="stretch"):
            fetch_logs.clear()
            st.rerun()

    # Pagination: start with one page of rows and let the manager load older ones on demand.
    # Reset back to a single page whenever the date filter changes.
    if st.session_state.get("log_filter_prev") != date_filter:
        st.session_state.log_filter_prev = date_filter
        st.session_state.log_limit = LOG_PAGE_SIZE
    if "log_limit" not in st.session_state:
        st.session_state.log_limit = LOG_PAGE_SIZE

    try:
        logs = fetch_logs(date_filter, st.session_state.log_limit)
    except Exception as e:
        st.error(f"Database error: {str(e)}")
        logs = []

    def is_flagged_status(status):
        return str(status or "").upper().startswith("NEEDS_REVIEW")

    def flag_reason_text(status):
        text = str(status or "").strip()
        if ":" in text:
            return text.split(":", 1)[1].strip() or "Flagged by closer"
        return "Flagged by closer"

    # Group logs by checkout (timestamp, employee, base station)
    checkouts = {}
    for log in logs:
        # Handle the fact that station strings might look like "Fry Station - Oil filtered"
        station_str = log['station']
        if " - " in station_str:
            base_station, task_name = station_str.split(" - ", 1)
        else:
            base_station, task_name = station_str, "General"

        checkout_key = f"{log['timestamp']}_{log['employee_name']}_{base_station}"

        if checkout_key not in checkouts:
            checkouts[checkout_key] = {
                'timestamp': log['timestamp'],
                'employee': log['employee_name'],
                'station': base_station,
                'status': log['status'],
                'flagged_count': 0,
                'tasks': []
            }

        flagged = is_flagged_status(log.get('status'))
        if flagged:
            checkouts[checkout_key]['flagged_count'] += 1

        checkouts[checkout_key]['tasks'].append({
            'id': log['id'],
            'task_name': task_name,
            'image_url': log.get('image_url'),
            'status': log['status'],
            'flagged': flagged,
        })

    # Allow download and clear even if there are no logs to avoid confusing the user
    # that the buttons are just gone.
    if not logs:
        st.info("No compliance logs detected in the database.")
    else:
        if st.button("🐞 Debug Latest Log Payload"):
            debug_log = dict(logs[0])
            if debug_log.get("photo_data"):
                debug_log["photo_data"] = f"<BASE64 DATA OMITTED FOR SIZE: {len(debug_log['photo_data'])} bytes>"
            st.json(debug_log)

        flagged_checkouts_count = sum(1 for c in checkouts.values() if c['flagged_count'] > 0)

        # Summary Metrics
        col1, col2, col3, col4 = st.columns(4)
        col1.metric("Total Checkouts", len(checkouts))

        # Get the latest submission timestamp
        latest_time = list(checkouts.values())[0]['timestamp'] if checkouts else "N/A"
        col2.metric("Latest Submission", latest_time)

        unique_stations = len(set(c['station'] for c in checkouts.values()))
        col3.metric("Stations Audited", unique_stations)
        col4.metric("Flagged for Review", flagged_checkouts_count)

        if flagged_checkouts_count > 0:
            st.warning(f"🚩 **{flagged_checkouts_count} checkout(s) have tasks flagged for manager review.** Shown at the top below.")

        st.markdown("---")
        st.subheader("📸 Visual Compliance Feed")
        st.markdown("Click any photo to expand it to full screen.")

        show_flagged_only = False
        if flagged_checkouts_count > 0:
            show_flagged_only = st.checkbox("🚩 Show flagged checkouts only", value=False)

        # Prioritize flagged checkouts at the top while keeping chronological order within each group
        ordered_checkouts = sorted(
            checkouts.items(),
            key=lambda item: (0 if item[1]['flagged_count'] > 0 else 1),
        )
        if show_flagged_only:
            ordered_checkouts = [item for item in ordered_checkouts if item[1]['flagged_count'] > 0]

        for key, checkout in ordered_checkouts:
            timestamp = checkout['timestamp']
            employee = checkout['employee']
            station = checkout['station']
            tasks = checkout['tasks']
            flagged_count = checkout['flagged_count']

            if flagged_count > 0:
                header_label = f"🚩 NEEDS REVIEW | {timestamp} | {employee} — {station} ({flagged_count} flagged, {len(tasks)} total)"
            else:
                header_label = f"✅ {timestamp} | {employee} — {station} ({len(tasks)} tasks verified)"

            with st.expander(header_label, expanded=(flagged_count > 0)):

                if flagged_count > 0:
                    for task in tasks:
                        if task['flagged']:
                            st.warning(f"🚩 **{task['task_name']}** — {flag_reason_text(task['status'])}")

                checkout_view_key = f"view_img_checkout_{key}"
                is_viewing = st.session_state.get(checkout_view_key, False)

                col_btn, _ = st.columns([1, 4])
                with col_btn:
                    if is_viewing:
                        if st.button("Hide Photos", key=f"hide_btn_{key}", width="stretch"):
                            st.session_state[checkout_view_key] = False
                            st.rerun()
                    else:
                        if st.button("🖼️ View Photos", key=f"show_btn_{key}", width="stretch"):
                            st.session_state[checkout_view_key] = True
                            st.rerun()

                if is_viewing:
                    st.markdown("---")
                    # Create a dynamic 3-column grid
                    cols = st.columns(3)

                    grid_idx = 0
                    for task in tasks:
                        urls_to_show = parse_photo_urls(task.get('image_url'))

                        if urls_to_show or task['flagged']:
                            col = cols[grid_idx % 3]
                            with col:
                                prefix = "🚩 " if task['flagged'] else ""
                                st.markdown(f"**{prefix}{task['task_name']}**")
                                if task['flagged']:
                                    st.caption(f"Flagged: {flag_reason_text(task['status'])}")
                                if urls_to_show:
                                    for i, url in enumerate(urls_to_show):
                                        st.image(url, width="stretch", caption=f"Photo {i+1}" if len(urls_to_show) > 1 else None)
                                else:
                                    st.info("No photo attached for flagged task.")
                                st.markdown("---")
                            grid_idx += 1
                else:
                    # Just show task list if photos are hidden
                    st.markdown("---")
                    for task in tasks:
                        if task['flagged']:
                            st.markdown(f"- 🚩 **{task['task_name']}** — *{flag_reason_text(task['status'])}*")
                        else:
                            st.markdown(f"- ✅ {task['task_name']}")

        if len(logs) >= st.session_state.log_limit:
            st.caption(f"Showing the {len(logs)} most recent log rows. Older logs may exist (a checkout at the very end may be partial).")
            if st.button("⬇️ Load Older Logs", width="stretch"):
                st.session_state.log_limit += LOG_PAGE_SIZE
                st.rerun()

    st.markdown("---")
    st.subheader("🛠️ Data Management")

    # Prepare data for download (excluding base64 image data).
    # We export the raw, flat, highly detailed logs here for the user's records.
    download_data = []
    for log in logs:
        download_data.append({
            "ID": log["id"],
            "Timestamp": log["timestamp"],
            "Employee": log["employee_name"],
            "Station & Task": log["station"],
            "Status": log["status"]
        })

    if download_data:
        df = pd.DataFrame(download_data)
    else:
        df = pd.DataFrame(columns=["ID", "Timestamp", "Employee", "Station & Task", "Status"])

    csv = df.to_csv(index=False).encode('utf-8')

    col_dl, col_clear = st.columns(2)

    with col_dl:
        st.download_button(
            label="📥 Download Detailed Logs (CSV)",
            data=csv,
            file_name="detailed_closing_logs.csv",
            mime="text/csv",
            width="stretch"
        )

    with col_clear:
        if st.button("🗑️ Clear All Logs", type="tertiary", width="stretch"):
            st.session_state.confirm_clear = True

    if st.session_state.get("confirm_clear", False):
        st.warning("⚠️ **WARNING:** This will permanently delete ALL checkout logs. This action cannot be undone.")
        col_confirm, col_cancel = st.columns(2)

        with col_confirm:
            if st.button("🚨 Yes, Delete ALL Logs", type="primary", width="stretch"):
                try:
                    # Delete all rows where id is not 0 (which is always true)
                    supabase.table('closing_logs').delete().neq('id', 0).execute()
                    st.success("All logs successfully deleted.")
                    st.session_state.confirm_clear = False
                    fetch_logs.clear()
                    st.rerun()
                except Exception as e:
                    st.error(f"Failed to delete logs: {str(e)}")

        with col_cancel:
            if st.button("Cancel", width="stretch"):
                st.session_state.confirm_clear = False
                st.rerun()

with tab2:
    st.subheader("🤖 AI Reference Standards")
    st.markdown(
        "Upload clean reference photos and set AI strictness levels. If a task has no reference photo, "
        "the AI still grades it using the task name and details (best judgment), so add a reference photo "
        "for stricter and more consistent grading."
    )

    # Fetch existing AI references (cached briefly; cleared whenever a reference is saved here)
    try:
        existing_refs = fetch_ai_references()
    except Exception as e:
        st.error(f"Failed to load AI references: {e}")
        existing_refs = {}

    station_tasks = fetch_station_tasks()

    # Select a station to configure
    selected_station = st.selectbox("Select Station to Configure", list(station_tasks.keys()))

    st.markdown(f"### {selected_station} Tasks")

    for idx, task_dict in enumerate(station_tasks[selected_station]):
        task = task_dict['task']
        task_key = f"{selected_station}_{task}"
        ui_key = f"{task_key}_{idx}"

        with st.expander(f"Task: {task}"):
            col_img, col_settings = st.columns(2)

            ref_data = existing_refs.get(task_key)
            current_strictness = (ref_data.get('strictness') if ref_data else None) or 5

            with col_img:
                st.markdown("**Current Reference Photos**")
                urls_to_show = parse_photo_urls(ref_data.get('photo_data')) if ref_data else []
                raw_photo_data = str((ref_data or {}).get('photo_data') or "").strip()
                if urls_to_show:
                    for i, url in enumerate(urls_to_show):
                        st.image(url, width="stretch", caption=f"Reference {i+1}" if len(urls_to_show) > 1 else None)
                elif raw_photo_data not in ("", "None"):
                    st.error("Invalid or legacy reference image format.")
                else:
                    st.info("No reference photos uploaded.")

            with col_settings:
                if st.button("⚙️ Configure AI Reference", width="stretch", key=f"btn_cfg_{ui_key}"):
                    ai_reference_dialog(task_key, current_strictness, ref_data)

                st.markdown("---")
                if st.button("🔬 Test AI Strictness", key=f"test_btn_{ui_key}", width="stretch"):
                    task_details_text = task_dict.get('details', '')
                    test_strictness_dialog(task_key, current_strictness, ref_data, task_details=task_details_text)

with tab3:
    st.subheader("⚙️ Station Requirements Management")
    if 'edit_task_id' not in st.session_state:
        st.session_state.edit_task_id = None

    current_roster = fetch_cook_roster()
    roster_label = f"🧑‍🍳 Manage Cook Roster ({len(current_roster)} cook{'s' if len(current_roster) != 1 else ''})"
    with st.expander(roster_label, expanded=False):
        st.caption(
            "Add your cooks (one per line or comma-separated) so they can tap their name from a dropdown "
            "instead of typing every shift. Leave blank for a free-text box. Cooks can still pick 'Other' for new hires."
        )
        if st.session_state.get("roster_saved_msg"):
            st.success(st.session_state.pop("roster_saved_msg"))

        with st.form(key="cook_roster_form"):
            roster_text = st.text_area(
                "Cook Names (one per line)",
                value="\n".join(current_roster),
                height=160,
                placeholder="Alex\nJordan\nMike",
            )
            submit_roster = st.form_submit_button("💾 Save Cook Roster", type="primary")
            if submit_roster:
                try:
                    saved = save_cook_roster(roster_text)
                    fetch_ai_references.clear()
                    if saved:
                        st.session_state.roster_saved_msg = f"✅ Saved {len(saved)} cook(s) to roster."
                    else:
                        st.session_state.roster_saved_msg = "✅ Cleared cook roster (Closer App will use free-text name input)."
                    st.rerun()
                except Exception as e:
                    st.error(f"Failed to save cook roster: {e}")

    st.markdown("---")
    st.markdown("Modify, add, or remove check-out stations and their specific tasks. Changes instantly reflect on the closer application.")

    # Reload fresh station tasks
    station_tasks = fetch_station_tasks()

    if not station_tasks:
        st.info("No stations or tasks found. Create a new station or restore defaults.")

    # Use expanders for existing stations
    for station, tasks in station_tasks.items():
        with st.expander(f"Station: {station}"):
            st.caption(f"🔗 QR / Direct Link suffix: `?{urlencode({'station': station})}` (append to your Closer App URL)")
            st.markdown(f"**Current Tasks for {station}**")

            # Display current tasks with a delete button for each
            for i, task_dict in enumerate(tasks):
                task = task_dict['task']
                task_id = task_dict.get('id', f"{station}_{i}")

                if st.session_state.edit_task_id == task_id:
                    with st.container(key=f"edit_card_{task_id}"):
                        edit_desc = st.text_input("Edit Task Description", value=task, key=f"edit_desc_{task_id}")
                        current_day = task_dict.get('day_of_week', "None")
                        day_options = ["None", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
                        edit_day = st.selectbox("Assign to specific Day (Optional)", day_options, index=day_options.index(current_day) if current_day in day_options else 0, key=f"edit_day_{task_id}")
                        edit_details = st.text_area("Task Details (Optional)", value=task_dict.get('details', ''), key=f"edit_det_{task_id}")

                        col_save, col_cancel = st.columns(2)
                        with col_save:
                            if st.button("💾 Save Changes", type="primary", key=f"save_edit_{task_id}"):
                                try:
                                    update_data = {"task": edit_desc.strip()}
                                    update_data["day_of_week"] = edit_day if edit_day != "None" else None
                                    update_data["details"] = edit_details.strip() if edit_details.strip() else None

                                    supabase.table('station_tasks').update(update_data).eq('id', task_id).execute()
                                    fetch_station_tasks.clear()
                                    st.session_state.edit_task_id = None
                                    st.rerun()
                                except Exception as e:
                                    # Fallback for PGRST204 (missing schema cache / columns)
                                    if 'PGRST204' in str(e) or 'could not find' in str(e).lower():
                                        try:
                                            fallback_data = {"task": edit_desc.strip()}
                                            supabase.table('station_tasks').update(fallback_data).eq('id', task_id).execute()
                                            fetch_station_tasks.clear()
                                            st.warning("Task updated, but 'day_of_week' and 'details' columns are missing in the database. Please run the SQL migration.")
                                            st.session_state.edit_task_id = None
                                            st.rerun()
                                        except Exception as e2:
                                            st.error(f"Error updating task: {e2}")
                                    else:
                                        st.error(f"Error updating task: {e}")

                        with col_cancel:
                            if st.button("❌ Cancel", key=f"cancel_edit_{task_id}"):
                                st.session_state.edit_task_id = None
                                st.rerun()
                else:
                    col_task, col_edit, col_del = st.columns([3, 1, 1])
                    with col_task:
                        st.write(f"- **{task}**")
                        if task_dict.get('day_of_week'):
                            st.caption(f"📅 Daily: {task_dict['day_of_week']}")
                        if task_dict.get('details'):
                            st.caption(f"ℹ️ Details: {task_dict['details'][:50]}...")
                    with col_edit:
                        if st.button("✏️ Edit", key=f"edit_task_{station}_{i}"):
                            st.session_state.edit_task_id = task_id
                            st.rerun()
                    with col_del:
                        if st.button("🗑️ Delete", key=f"del_task_{station}_{i}", type="tertiary"):
                            try:
                                supabase.table('station_tasks').delete().eq('id', task_id).execute()
                                fetch_station_tasks.clear()
                                st.success(f"Task '{task}' removed.")
                                st.rerun()
                            except Exception as e:
                                st.error(f"Error deleting task: {e}")

            st.markdown("---")
            st.markdown("**Add New Task**")
            # Form to add a new task to this station
            with st.form(key=f"add_task_form_{station}"):
                new_task_desc = st.text_input("New Task Description", placeholder="e.g., Sanitize countertops")
                new_day = st.selectbox("Assign to specific Day (Optional)", ["None", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"], key=f"day_{station}")
                new_details = st.text_area("Task Details (Optional)", placeholder="List items here...")
                submit_new_task = st.form_submit_button("➕ Add Task", type="primary")

                if submit_new_task:
                    if new_task_desc.strip():
                        try:
                            insert_data = {
                                "station": station,
                                "task": new_task_desc.strip()
                            }
                            if new_day != "None":
                                insert_data["day_of_week"] = new_day
                            if new_details.strip():
                                insert_data["details"] = new_details.strip()

                            supabase.table('station_tasks').insert(insert_data).execute()
                            fetch_station_tasks.clear()
                            st.success(f"Task added to {station}!")
                            st.rerun()
                        except Exception as e:
                            if 'PGRST204' in str(e) or 'could not find' in str(e).lower():
                                try:
                                    fallback_data = {
                                        "station": station,
                                        "task": new_task_desc.strip()
                                    }
                                    supabase.table('station_tasks').insert(fallback_data).execute()
                                    fetch_station_tasks.clear()
                                    st.warning("Task added, but 'day_of_week' and 'details' columns are missing in the database. Please run the SQL migration.")
                                    st.rerun()
                                except Exception as e2:
                                    st.error(f"Error adding task: {e2}")
                            else:
                                st.error(f"Error adding task: {e}")
                    else:
                        st.warning("Task description cannot be empty.")

            st.markdown("---")
            # Delete Entire Station
            if st.button("🚨 Delete Entire Station", type="tertiary", key=f"del_station_{station}"):
                try:
                    supabase.table('station_tasks').delete().eq('station', station).execute()
                    fetch_station_tasks.clear()
                    st.success(f"Station '{station}' completely removed.")
                    st.rerun()
                except Exception as e:
                    st.error(f"Error deleting station: {e}")

    st.markdown("---")
    st.markdown("### ➕ Create New Station")
    with st.form(key="create_station_form"):
        new_station_name = st.text_input("New Station Name", placeholder="e.g., Dining Room")
        new_station_task = st.text_input("Initial Task", placeholder="e.g., Wipe all tables")
        submit_new_station = st.form_submit_button("Create Station", type="primary")

        if submit_new_station:
            if new_station_name.strip() and new_station_task.strip():
                try:
                    supabase.table('station_tasks').insert({
                        "station": new_station_name.strip(),
                        "task": new_station_task.strip()
                    }).execute()
                    fetch_station_tasks.clear()
                    st.success(f"New station '{new_station_name.strip()}' created!")
                    st.rerun()
                except Exception as e:
                    st.error(f"Error creating station: {e}")
            else:
                st.warning("Both Station Name and Initial Task are required to create a new station.")

    st.markdown("---")
    st.markdown("### 🔄 Restore Default Tasks")
    st.warning("This will erase all current custom stations and tasks, and restore the original defaults.")

    with st.form(key="restore_defaults_form"):
        restore_pass_input = st.text_input("Enter Manager Access Code to confirm", type="password")
        submit_restore = st.form_submit_button("Restore Default Tasks", type="tertiary")

        if submit_restore:
            manager_pass = st.secrets.get("MANAGER_PASSWORD", "manager123")
            if restore_pass_input == manager_pass:
                try:
                    import json
                    with open("default_tasks.json", "r") as f:
                        default_data = json.load(f)

                    # First delete all existing to avoid duplicates if they click it multiple times
                    supabase.table('station_tasks').delete().neq('id', 0).execute()

                    insert_list = []
                    for station_name, tasks_list in default_data.items():
                        for task_dict in tasks_list:
                            insert_dict = {
                                "station": station_name,
                                "task": task_dict["task"],
                                "day_of_week": task_dict.get("day_of_week"),
                                "details": task_dict.get("details")
                            }
                            insert_list.append(insert_dict)

                    # Insert in chunks of 50 to avoid any potential Supabase request size limits
                    for i in range(0, len(insert_list), 50):
                        chunk = insert_list[i:i+50]
                        supabase.table('station_tasks').insert(chunk).execute()

                    fetch_station_tasks.clear()
                    st.success("Successfully restored default tasks to database!")
                    st.rerun()
                except Exception as e:
                    st.error(f"Failed to restore default tasks: {e}")
            else:
                st.error("Incorrect manager access code.")
