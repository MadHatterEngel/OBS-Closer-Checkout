import os
import streamlit as st
import streamlit.components.v1 as components

_component_func = components.declare_component(
    "native_camera",
    path=os.path.join(os.path.dirname(__file__), "native_camera")
)

def native_camera(key=None):
    return _component_func(key=key)

_bulk_uploader_func = components.declare_component(
    "bulk_uploader",
    path=os.path.join(os.path.dirname(__file__), "bulk_uploader_comp")
)


def _buffer_state_key(component_key):
    return f"_bulk_uploader_buf_{component_key or 'default'}"


def clear_uploader_buffer(key=None):
    """Free any chunked-upload reassembly buffer associated with `key`."""
    st.session_state.pop(_buffer_state_key(key), None)


def _apply_chunk(state_store, buf_key, raw):
    """
    Pure chunk-reassembly state machine for `chunked_v1` payloads.

    Returns `(photos_or_none, needs_ack_rerun)`:
    - `(list[str], False)` when a complete batch is ready (or legacy plain list received)
    - `(None, True)` when an intermediate chunk was absorbed and Python must rerun to send `ack_seq`
    - `(None, False)` when there is nothing new to process
    """
    if not raw:
        return None, False

    # Backward compatibility: legacy component or test stub returning a plain list of data URLs
    if isinstance(raw, list):
        return raw, False

    if not isinstance(raw, dict) or raw.get("protocol") != "chunked_v1":
        return None, False

    batch_id = str(raw.get("batch_id") or "")
    try:
        seq = int(raw.get("seq", -1))
    except (TypeError, ValueError):
        return None, False

    items = raw.get("items") or []
    done = bool(raw.get("done"))

    buf = state_store.get(buf_key)
    if not buf or buf.get("batch_id") != batch_id:
        buf = {"batch_id": batch_id, "last_seq": -1, "parts": {}, "completed": False, "result": None}
        state_store[buf_key] = buf

    if buf.get("completed"):
        return buf.get("result"), False

    if seq <= buf["last_seq"]:
        return None, False

    for item in items:
        p_idx = int(item["photo_index"])
        part_idx = int(item["part_index"])
        buf["parts"].setdefault(p_idx, {})[part_idx] = item["data"]
    buf["last_seq"] = seq

    if done:
        photos = []
        for p_idx in sorted(buf["parts"].keys()):
            part_map = buf["parts"][p_idx]
            photos.append("".join(part_map[k] for k in sorted(part_map.keys())))
        buf["parts"] = {}
        buf["completed"] = True
        buf["result"] = photos
        return photos, False

    return None, True


def bulk_uploader(
    key=None,
    show_camera=False,
    gallery_label="📁 Select Multiple Photos",
    camera_label="📷 Snap Photo Now",
    max_files=25,
):
    buf_key = _buffer_state_key(key)
    buf = st.session_state.get(buf_key)
    ack_batch = buf["batch_id"] if buf else ""
    ack_seq = buf["last_seq"] if buf else -1

    raw = _bulk_uploader_func(
        key=key,
        show_camera=show_camera,
        gallery_label=gallery_label,
        camera_label=camera_label,
        max_files=max_files,
        ack_batch=ack_batch,
        ack_seq=ack_seq,
    )

    photos, needs_ack_rerun = _apply_chunk(st.session_state, buf_key, raw)
    if needs_ack_rerun:
        st.rerun()
    return photos


_cook_memory_func = components.declare_component(
    "cook_memory",
    path=os.path.join(os.path.dirname(__file__), "cook_memory")
)


def cook_memory(save_name="", key="cook_memory"):
    """Persist and recall the cook's last used name in browser localStorage."""
    val = _cook_memory_func(save_name=(save_name or "").strip(), key=key, default=None)
    return val.strip() if isinstance(val, str) and val.strip() else None
