### 🚀 Progress Summary & Current App State

**Primary Directive:**
Development is focused on the **new version** (`app_vers2.py`), which utilizes a bulk-upload workflow. The original version (`app.py` / sequential camera workflow) is kept as a legacy fallback; no new features should be applied to it unless explicitly requested. (The old `backup_v1/` snapshot was removed – it lives in git history, e.g. commit `81ed728`.)

**Modules**

| File | Role |
| :--- | :--- |
| `app_vers2.py` | Closer (employee) app: bulk photo upload → AI verify → retakes → log. |
| `reviewer_app.py` | Manager dashboard: review logs, AI reference/strictness setup, station config. |
| `ai_validator.py` | Gemini auditing. Structured JSON output, numeric task IDs, labelled image parts. |
| `storage_utils.py` | Shared helpers: photo URL parsing, cached/parallel reference downloads, deduplicated parallel uploads. |
| `config.py` | Supabase client + cached `fetch_station_tasks()` (JSON fallback). |
| `components/bulk_uploader_comp` | Custom HTML/JS multi-photo uploader with client-side compression (max edge 1024px, JPEG q0.7). |
| `tests/` | Offline pytest suite (see *Testing*). |

**Key behaviours to remember**

1. **Verification statuses:** every task result is `PASS`, `FAIL` or `ERROR`.
   - `ERROR` = the AI could not be reached / returned something unusable (or a task was missing from the reply). It is **never** treated as a pass. The closer app shows "Could not verify" and enables *Re-Verify* even with no new photos.
   - A `PASS` that doesn't point at a valid photo is downgraded to `FAIL`, so a passed task is never logged with an unrelated photo.
   - No `GEMINI_API_KEY` → `ERROR`, unless the local-dev secret `AI_SKIP_WITHOUT_KEY = true` is set (then everything auto-passes).
2. **Task matching:** Gemini grades tasks by numeric ID (position in the checklist), not by name. Results/references/logs are still keyed `"<station>_<task>"`, so `app_vers2.py` drops duplicate task names within a station.
3. **Retakes:** re-verify sends the NEW retake photos plus the earlier matched photos for the failed tasks (labelled `PREVIOUS ATTEMPT`, context only – the model is told NEW photos win).
4. **Uploader state:** Streamlit custom components keep their last value in the browser. The uploaders are therefore keyed with a counter (`uploader_nonce`, `retake_uploader_nonce`, `ref_nonce_<task>`) that is bumped after every consumed batch / reset so stale photos can never reappear. Use `reset_station_state()` for any full reset.
5. **Final logging:** distinct photos are uploaded once, in parallel (already-uploaded photos are remembered in `session_state.uploaded_urls` so a retry never re-sends them), then **one** `closing_logs` insert is made for the whole checkout (no partial/duplicate rows on retry).
6. **Storage:** photos are in the Supabase Storage bucket `closing-photos`; `closing_logs.image_url` and `ai_references.photo_data` both hold a **JSON array of public URLs** (a bare URL is also tolerated). The old Base64 `photo_data` support in `closing_logs` is gone. Note: *Clear All Logs* deletes rows only – the image files stay in the bucket.
7. **Caching:** reference rows (60 s) and downloaded reference images (in-process LRU) are cached for the closer app; the manager's log list and reference list are cached for 30 s (use *Refresh Logs*). Manager edits to references clear the manager process's caches immediately; the closer app picks them up within ~60 s.
8. **Manager dashboard:** logs load 200 rows at a time (*Load Older Logs*). Tasks flagged by cooks (`NEEDS_REVIEW: <reason>`) are pinned to the top of the feed with a filter toggle and count metric. Tab 3 shows each station's `?station=...` QR link suffix. Tasks without a reference photo are still graded by the AI from the task name/details.
9. **Cook UX (`app_vers2.py` & `bulk_uploader_comp`):** supports `?station=<name>` URL query params for wall QR codes; locks Name & Station once photos are staged (with a confirmed *Switch Station / Start Over* button); calls out Today's Deep Clean above the collapsed checklist; shows a progress bar with failed tasks first, manager reference examples (`👀 View Clean Example`), and passed tasks collapsed; enables direct rear-camera retakes (`capture="environment"`) + per-photo compression progress with double-tap lock; and offers a `🚩 Flag for Manager Review` escape hatch on failed tasks.
10. **Mobile layout:** we rely on native `st.columns` and accept Streamlit's vertical stacking on mobile (CSS-grid hacks were tried and reverted). The bulk-upload thumbnail gallery sits in a collapsed `st.expander`.
11. **Task management bugs fixed earlier:** no forced `ValueError` fallback when the DB is empty; *Restore Default Tasks* seeds empty DBs; the JSON fallback only runs when the query itself fails.

**Secrets** (`.streamlit/secrets.toml`, see `secrets.toml.example`)
- `[supabase] URL / KEY` (or `SUPABASE_URL` / `SUPABASE_KEY`)
- `GEMINI_API_KEY` – required for verification
- `MANAGER_PASSWORD` – manager dashboard code (falls back to `manager123`; set your own!)
- Optional: `GEMINI_MODEL` (default `gemini-3.1-flash-lite`), `AI_SKIP_WITHOUT_KEY` (local dev only)

**Testing**
```bash
pip install -r requirements-dev.txt
python -m pytest
```
- `tests/test_ai_validator.py` – response→result mapping, wrong-photo protection, ERROR handling, retake labelling.
- `tests/test_storage_utils.py` – URL parsing, dedup/parallel uploads, partial-failure retry, reference fetching, image cache.
- `tests/test_closer_app.py` – end-to-end closer flows via Streamlit `AppTest` (pass, service error + retry, retakes, upload failure + retry, Close Shift reset).
- `tests/test_reviewer_app.py` – dashboard smoke tests (rendering, caching, pagination, copy).

**Dependencies:** `requirements.txt` is pinned to the versions deployed on Streamlit Cloud (Python 3.14). `plotly` was removed (unused). Bump versions deliberately.

**Deprecations handled:** `use_container_width` → `width="stretch"` everywhere (requires Streamlit ≥ 1.50; pinned 1.68.0).
