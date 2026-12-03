"""
Shared Supabase Storage / reference-photo helpers used by both the closer and manager apps.

Performance notes
-----------------
* Reference images are downloaded in parallel and kept in a small in-process LRU cache, so the
  same reference photo is not re-downloaded for every submission.
* The ai_references table query is cached for a short TTL (Streamlit `cache_data`).
* Uploads are de-duplicated by content hash and run in parallel; successful uploads are
  remembered in a caller-supplied dict so a retry never re-uploads photos.
"""
import hashlib
import io
import json
import threading
import uuid
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from typing import Dict, Iterable, List, Optional

import requests
import streamlit as st
from PIL import Image, ImageOps

try:
    import pillow_heif
    pillow_heif.register_heif_opener()
except ImportError:
    pass

BUCKET = "closing-photos"
MAX_WORKERS = 6
DOWNLOAD_TIMEOUT_SECONDS = 10
IMAGE_CACHE_MAX_ENTRIES = 128
REFERENCE_ROWS_TTL_SECONDS = 60
IMAGE_MAX_EDGE = 1024
IMAGE_JPEG_QUALITY = 75
PASSTHROUGH_JPEG_MAX_BYTES = 450_000


class UploadError(Exception):
    """Raised when one or more photo uploads fail."""


def _supabase():
    # Imported lazily so this module (and its pure helpers) can be imported without Supabase secrets.
    from config import supabase
    return supabase


# ---------------------------------------------------------------------------
# Pure helpers
# ---------------------------------------------------------------------------
def photo_hash(photo_bytes: bytes) -> str:
    return hashlib.sha256(photo_bytes).hexdigest()


def normalize_image_bytes(
    raw_bytes: bytes,
    max_size: int = IMAGE_MAX_EDGE,
    quality: int = IMAGE_JPEG_QUALITY,
) -> bytes:
    """
    Ensure uploaded image bytes are a web/Gemini-ready JPEG resized to <= `max_size` px.

    Already-compressed JPEGs from the browser canvas pass straight through without re-encoding.
    HEIC/HEIF (e.g., Samsung High Efficiency / iPhone photos), PNG, WebP, or oversized raw JPEGs
    from the mobile fallback path are decoded via Pillow (+ pillow-heif), EXIF-oriented,
    resized, and encoded to JPEG.
    """
    if not raw_bytes:
        raise ValueError("Empty image data.")

    # Fast path: browser canvas already produced a reasonably sized JPEG.
    if raw_bytes[:3] == b"\xff\xd8\xff" and len(raw_bytes) <= PASSTHROUGH_JPEG_MAX_BYTES:
        return raw_bytes

    with Image.open(io.BytesIO(raw_bytes)) as img:
        img = ImageOps.exif_transpose(img)
        if img.mode != "RGB":
            img = img.convert("RGB")
        if max(img.size) > max_size:
            img.thumbnail((max_size, max_size), Image.Resampling.LANCZOS)
        out = io.BytesIO()
        img.save(out, format="JPEG", quality=quality, optimize=True)
        return out.getvalue()


def parse_photo_urls(value) -> List[str]:
    """
    Normalise a `photo_data` / `image_url` column value into a list of URLs.
    Accepts a JSON array string, a single http(s) URL, or empty/None/"None".
    """
    if value is None:
        return []
    text = str(value).strip()
    if text in ("", "None"):
        return []
    if text.startswith("["):
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError:
            return []
        return [u for u in parsed if isinstance(u, str) and u.strip()]
    if text.startswith("http"):
        return [text]
    return []


# ---------------------------------------------------------------------------
# Image downloads (parallel + in-process LRU cache)
# ---------------------------------------------------------------------------
_image_cache: "OrderedDict[str, bytes]" = OrderedDict()
_image_cache_lock = threading.Lock()


def _cache_get(url: str) -> Optional[bytes]:
    with _image_cache_lock:
        if url in _image_cache:
            _image_cache.move_to_end(url)
            return _image_cache[url]
    return None


def _cache_put(url: str, data: bytes) -> None:
    with _image_cache_lock:
        _image_cache[url] = data
        _image_cache.move_to_end(url)
        while len(_image_cache) > IMAGE_CACHE_MAX_ENTRIES:
            _image_cache.popitem(last=False)


def clear_image_cache() -> None:
    with _image_cache_lock:
        _image_cache.clear()


def _download_one(url: str) -> Optional[bytes]:
    cached = _cache_get(url)
    if cached is not None:
        return cached
    try:
        resp = requests.get(url, timeout=DOWNLOAD_TIMEOUT_SECONDS)
        if resp.status_code != 200 or not resp.content:
            return None
        _cache_put(url, resp.content)
        return resp.content
    except Exception:
        return None


def download_images(urls: Iterable[str]) -> List[bytes]:
    """Download images in parallel (cached). Failed downloads are skipped; order is preserved."""
    urls = list(urls)
    if not urls:
        return []
    with ThreadPoolExecutor(max_workers=min(MAX_WORKERS, len(urls))) as pool:
        results = list(pool.map(_download_one, urls))
    return [r for r in results if r]


@st.cache_data(ttl=REFERENCE_ROWS_TTL_SECONDS, show_spinner=False)
def _fetch_reference_rows(task_keys: tuple) -> list:
    response = (
        _supabase()
        .table("ai_references")
        .select("task_key, photo_data, strictness")
        .in_("task_key", list(task_keys))
        .execute()
    )
    return response.data or []


def clear_reference_cache() -> None:
    """Call after changing ai_references so this process picks up the change immediately."""
    _fetch_reference_rows.clear()
    clear_image_cache()


def fetch_reference_urls(task_keys: Iterable[str]) -> Dict[str, List[str]]:
    """
    Return {task_key: [public_url, ...]} for the given task keys using the cached reference query,
    without downloading image bytes server-side.
    """
    task_keys = tuple(dict.fromkeys(task_keys))
    if not task_keys:
        return {}
    rows = _fetch_reference_rows(task_keys)
    return {row["task_key"]: parse_photo_urls(row.get("photo_data")) for row in rows}


def fetch_reference_map(task_keys: Iterable[str]) -> Dict[str, dict]:
    """
    Return {task_key: {"photo_data": [bytes, ...], "strictness": int}} for the given task keys.
    Raises on database errors (callers decide how to surface them).
    """
    task_keys = tuple(dict.fromkeys(task_keys))  # de-dupe, keep order, hashable for caching
    if not task_keys:
        return {}

    rows = _fetch_reference_rows(task_keys)

    # Download every row's images in one parallel batch.
    urls_by_key = {row["task_key"]: parse_photo_urls(row.get("photo_data")) for row in rows}
    unique_urls = list(dict.fromkeys(u for urls in urls_by_key.values() for u in urls))
    downloaded = dict(zip(unique_urls, _download_in_order(unique_urls)))

    references = {}
    for row in rows:
        key = row["task_key"]
        images = [downloaded[u] for u in urls_by_key[key] if downloaded.get(u)]
        strictness = row.get("strictness")
        references[key] = {"photo_data": images, "strictness": strictness if strictness is not None else 5}
    return references


def _download_in_order(urls: List[str]) -> List[Optional[bytes]]:
    if not urls:
        return []
    with ThreadPoolExecutor(max_workers=min(MAX_WORKERS, len(urls))) as pool:
        return list(pool.map(_download_one, urls))


# ---------------------------------------------------------------------------
# Uploads (de-duplicated + parallel)
# ---------------------------------------------------------------------------
def _upload_one(photo_bytes: bytes, prefix: str) -> str:
    client = _supabase()
    file_name = f"{prefix}{uuid.uuid4().hex}.jpg"
    client.storage.from_(BUCKET).upload(file_name, photo_bytes, {"content-type": "image/jpeg"})
    public_url = client.storage.from_(BUCKET).get_public_url(file_name)
    if not public_url or not isinstance(public_url, str) or len(public_url.strip()) < 10:
        raise UploadError("Invalid storage URL returned.")
    return public_url


def upload_photos(photos: Iterable[bytes], url_cache: Optional[Dict[str, str]] = None, prefix: str = "") -> Dict[str, str]:
    """
    Upload photos to Supabase Storage in parallel, skipping duplicates and anything already in `url_cache`.

    Returns the (updated) {sha256: public_url} mapping. `url_cache` is mutated in place, and
    successful uploads are recorded there even if other uploads fail, so a retry only re-sends
    the photos that failed. Raises UploadError if any upload fails.
    """
    cache = url_cache if url_cache is not None else {}
    todo = {}
    for p in photos:
        h = photo_hash(p)
        if h not in cache and h not in todo:
            todo[h] = p
    if not todo:
        return cache

    errors = []
    with ThreadPoolExecutor(max_workers=min(MAX_WORKERS, len(todo))) as pool:
        futures = {h: pool.submit(_upload_one, data, prefix) for h, data in todo.items()}
        for h, future in futures.items():
            try:
                cache[h] = future.result()
            except Exception as e:
                errors.append(e)

    if errors:
        raise UploadError(f"{len(errors)} of {len(todo)} photo upload(s) failed: {str(errors[0])[:100]}")
    return cache


# ---------------------------------------------------------------------------
# Cook roster (stored in existing ai_references table under a reserved key
# so no manual database schema migration is required)
# ---------------------------------------------------------------------------
ROSTER_CONFIG_KEY = "__APP_CONFIG_COOK_ROSTER__"


def parse_cook_roster(raw_value) -> List[str]:
    """
    Normalise a cook roster from a JSON array string, a newline/comma-separated string,
    or a Python iterable into a sorted, case-insensitively deduplicated list of names.
    """
    if raw_value is None:
        return []

    if isinstance(raw_value, str):
        text = raw_value.strip()
        if not text or text == "None":
            return []
        if text.startswith("["):
            try:
                parsed = json.loads(text)
                candidates = parsed if isinstance(parsed, list) else []
            except json.JSONDecodeError:
                candidates = []
        else:
            candidates = [part for line in text.splitlines() for part in line.split(",")]
    elif isinstance(raw_value, Iterable):
        candidates = list(raw_value)
    else:
        return []

    seen_lower = set()
    cleaned: List[str] = []
    for item in candidates:
        if not isinstance(item, str):
            continue
        name = " ".join(item.split()).strip()
        if not name:
            continue
        lower = name.lower()
        if lower not in seen_lower:
            seen_lower.add(lower)
            cleaned.append(name)

    cleaned.sort(key=str.lower)
    return cleaned


@st.cache_data(ttl=REFERENCE_ROWS_TTL_SECONDS, show_spinner=False)
def fetch_cook_roster() -> List[str]:
    """Return the manager-configured cook roster, or [] if none is set or DB is unreachable."""
    try:
        response = (
            _supabase()
            .table("ai_references")
            .select("task_key, photo_data")
            .eq("task_key", ROSTER_CONFIG_KEY)
            .execute()
        )
        rows = response.data or []
        match = next((r for r in rows if r.get("task_key") == ROSTER_CONFIG_KEY), None)
        return parse_cook_roster(match.get("photo_data")) if match else []
    except Exception:
        return []


def clear_cook_roster_cache() -> None:
    """Clear the cached cook roster so changes appear immediately."""
    fetch_cook_roster.clear()


def save_cook_roster(names) -> List[str]:
    """Persist the normalized cook roster in `ai_references` and return the saved list."""
    cleaned = parse_cook_roster(names)
    payload = json.dumps(cleaned)
    client = _supabase()

    existing = (
        client.table("ai_references")
        .select("task_key")
        .eq("task_key", ROSTER_CONFIG_KEY)
        .execute()
    )
    has_row = any(r.get("task_key") == ROSTER_CONFIG_KEY for r in (existing.data or []))

    if has_row:
        client.table("ai_references").update({"photo_data": payload, "strictness": 1}).eq("task_key", ROSTER_CONFIG_KEY).execute()
    else:
        client.table("ai_references").insert({"task_key": ROSTER_CONFIG_KEY, "photo_data": payload, "strictness": 1}).execute()

    clear_cook_roster_cache()
    return cleaned
