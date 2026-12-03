import pytest

import storage_utils as su


# ---------------------------------------------------------------------------
# parse_photo_urls
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("value,expected", [
    (None, []),
    ("", []),
    ("   ", []),
    ("None", []),
    ("not a url", []),
    ("[not json", []),
    ("https://x.test/a.jpg", ["https://x.test/a.jpg"]),
    ('["https://x.test/a.jpg", "https://x.test/b.jpg"]', ["https://x.test/a.jpg", "https://x.test/b.jpg"]),
    ('["https://x.test/a.jpg", "", 5, null]', ["https://x.test/a.jpg"]),
    ("[]", []),
])
def test_parse_photo_urls(value, expected):
    assert su.parse_photo_urls(value) == expected


# ---------------------------------------------------------------------------
# upload_photos
# ---------------------------------------------------------------------------
class FakeUploader:
    def __init__(self, fail_for=()):
        self.fail_for = set(fail_for)
        self.uploaded = []

    def __call__(self, photo_bytes, prefix):
        if photo_bytes in self.fail_for:
            raise RuntimeError("network down")
        self.uploaded.append(photo_bytes)
        return f"https://storage.test/{prefix}{len(self.uploaded)}.jpg"


def test_upload_deduplicates_identical_photos(monkeypatch):
    fake = FakeUploader()
    monkeypatch.setattr(su, "_upload_one", fake)

    urls = su.upload_photos([b"a", b"a", b"b", b"a"])

    assert sorted(fake.uploaded) == [b"a", b"b"]
    assert set(urls) == {su.photo_hash(b"a"), su.photo_hash(b"b")}


def test_upload_skips_photos_already_in_cache(monkeypatch):
    fake = FakeUploader()
    monkeypatch.setattr(su, "_upload_one", fake)
    cache = {su.photo_hash(b"a"): "https://storage.test/already.jpg"}

    su.upload_photos([b"a", b"b"], cache)

    assert fake.uploaded == [b"b"]
    assert cache[su.photo_hash(b"a")] == "https://storage.test/already.jpg"


def test_upload_partial_failure_keeps_successes_so_retry_only_resends_failures(monkeypatch):
    fake = FakeUploader(fail_for={b"bad"})
    monkeypatch.setattr(su, "_upload_one", fake)
    cache = {}

    with pytest.raises(su.UploadError):
        su.upload_photos([b"good", b"bad"], cache)

    assert su.photo_hash(b"good") in cache and su.photo_hash(b"bad") not in cache

    # Retry after the network recovers: only the failed photo is uploaded again.
    fake.fail_for.clear()
    fake.uploaded.clear()
    su.upload_photos([b"good", b"bad"], cache)
    assert fake.uploaded == [b"bad"]


def test_upload_nothing_to_do_returns_cache(monkeypatch):
    monkeypatch.setattr(su, "_upload_one", FakeUploader())
    assert su.upload_photos([]) == {}


# ---------------------------------------------------------------------------
# fetch_reference_map
# ---------------------------------------------------------------------------
def test_fetch_reference_map_downloads_images_and_defaults_strictness(monkeypatch):
    rows = [
        {"task_key": "Grill_A", "photo_data": '["https://x.test/1.jpg", "https://x.test/2.jpg"]', "strictness": 8},
        {"task_key": "Grill_B", "photo_data": "https://x.test/3.jpg", "strictness": None},
        {"task_key": "Grill_C", "photo_data": None, "strictness": 3},
    ]
    monkeypatch.setattr(su, "_fetch_reference_rows", lambda keys: rows)
    monkeypatch.setattr(su, "_download_one", lambda url: url.encode())

    refs = su.fetch_reference_map(["Grill_A", "Grill_B", "Grill_C"])

    assert refs["Grill_A"] == {"photo_data": [b"https://x.test/1.jpg", b"https://x.test/2.jpg"], "strictness": 8}
    assert refs["Grill_B"] == {"photo_data": [b"https://x.test/3.jpg"], "strictness": 5}
    assert refs["Grill_C"] == {"photo_data": [], "strictness": 3}


def test_fetch_reference_map_skips_failed_downloads(monkeypatch):
    rows = [{"task_key": "Grill_A", "photo_data": '["https://x.test/ok.jpg", "https://x.test/broken.jpg"]', "strictness": 5}]
    monkeypatch.setattr(su, "_fetch_reference_rows", lambda keys: rows)
    monkeypatch.setattr(su, "_download_one", lambda url: None if "broken" in url else b"ok")

    assert su.fetch_reference_map(["Grill_A"])["Grill_A"]["photo_data"] == [b"ok"]


def test_fetch_reference_map_with_no_keys_makes_no_queries(monkeypatch):
    def boom(keys):
        raise AssertionError("should not query")

    monkeypatch.setattr(su, "_fetch_reference_rows", boom)
    assert su.fetch_reference_map([]) == {}
    assert su.fetch_reference_urls([]) == {}


def test_fetch_reference_urls_parses_urls_without_downloading(monkeypatch):
    rows = [
        {"task_key": "Grill_A", "photo_data": '["https://x.test/1.jpg", "https://x.test/2.jpg"]', "strictness": 8},
        {"task_key": "Grill_B", "photo_data": None, "strictness": 5},
    ]
    monkeypatch.setattr(su, "_fetch_reference_rows", lambda keys: rows)
    monkeypatch.setattr(su, "_download_one", lambda url: (_ for _ in ()).throw(AssertionError("should not download")))

    urls = su.fetch_reference_urls(["Grill_A", "Grill_B"])

    assert urls == {"Grill_A": ["https://x.test/1.jpg", "https://x.test/2.jpg"], "Grill_B": []}


# ---------------------------------------------------------------------------
# download cache
# ---------------------------------------------------------------------------
def test_download_is_cached_and_evicts_oldest(monkeypatch):
    su.clear_image_cache()
    monkeypatch.setattr(su, "IMAGE_CACHE_MAX_ENTRIES", 2)
    calls = []

    class Resp:
        status_code = 200

        def __init__(self, url):
            self.content = url.encode()

    def fake_get(url, timeout):
        calls.append(url)
        return Resp(url)

    monkeypatch.setattr(su.requests, "get", fake_get)

    assert su._download_one("u1") == b"u1"
    assert su._download_one("u1") == b"u1"   # served from cache
    assert calls == ["u1"]

    su._download_one("u2")
    su._download_one("u3")                   # evicts u1 (oldest)
    su._download_one("u1")
    assert calls == ["u1", "u2", "u3", "u1"]
    su.clear_image_cache()


def test_download_non_200_is_none_and_not_cached(monkeypatch):
    su.clear_image_cache()

    class Resp:
        status_code = 404
        content = b"nope"

    monkeypatch.setattr(su.requests, "get", lambda url, timeout: Resp())
    assert su._download_one("missing") is None
    assert su._cache_get("missing") is None


# ---------------------------------------------------------------------------
# normalize_image_bytes (HEIC/PNG/oversized fallback normalization)
# ---------------------------------------------------------------------------
def test_normalize_small_jpeg_passes_through_unchanged():
    import io
    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (64, 64), "red").save(buf, format="JPEG")
    small_jpeg = buf.getvalue()

    assert su.normalize_image_bytes(small_jpeg) is small_jpeg


def test_normalize_converts_png_and_resizes_oversized_images():
    import io
    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGBA", (2000, 1000), (10, 20, 30, 128)).save(buf, format="PNG")
    out = su.normalize_image_bytes(buf.getvalue(), max_size=1024)

    assert out[:3] == b"\xff\xd8\xff"
    with Image.open(io.BytesIO(out)) as img:
        assert img.format == "JPEG"
        assert img.size == (1024, 512)


def test_normalize_decodes_heif_images_to_jpeg():
    import io
    from PIL import Image
    import pillow_heif

    heif = pillow_heif.from_pillow(Image.new("RGB", (1200, 600), "blue"))
    buf = io.BytesIO()
    heif.save(buf)

    out = su.normalize_image_bytes(buf.getvalue(), max_size=1024)
    assert out[:3] == b"\xff\xd8\xff"
    with Image.open(io.BytesIO(out)) as img:
        assert img.format == "JPEG"
        assert img.size == (1024, 512)


def test_normalize_rejects_empty_or_invalid_bytes():
    with pytest.raises(ValueError):
        su.normalize_image_bytes(b"")
    with pytest.raises(Exception):
        su.normalize_image_bytes(b"not an image at all")


# ---------------------------------------------------------------------------
# Cook roster helpers
# ---------------------------------------------------------------------------
def test_parse_cook_roster_dedupes_trims_and_sorts():
    assert su.parse_cook_roster(None) == []
    assert su.parse_cook_roster("") == []
    assert su.parse_cook_roster('["Mike", "alex", "MIKE", "  Jordan  R "]') == ["alex", "Jordan R", "Mike"]
    assert su.parse_cook_roster("Mike\nAlex, mike\n\nSam ") == ["Alex", "Mike", "Sam"]
    assert su.parse_cook_roster(["  Zoe ", "Ben", "ben"]) == ["Ben", "Zoe"]


def test_fetch_and_save_cook_roster_uses_reserved_key(monkeypatch):
    from types import SimpleNamespace

    su.clear_cook_roster_cache()
    rows = [{"task_key": "Grill_Wipe", "photo_data": '["https://img.test/a.jpg"]', "strictness": 5}]
    ops = []

    class FakeTable:
        def __init__(self):
            self._action = "select"
            self._payload = None

        def select(self, *a, **kw):
            self._action = "select"
            return self

        def eq(self, *a, **kw):
            return self

        def insert(self, payload):
            self._action = "insert"
            self._payload = payload
            return self

        def update(self, payload):
            self._action = "update"
            self._payload = payload
            return self

        def execute(self):
            ops.append((self._action, self._payload))
            if self._action == "insert":
                rows.append(dict(self._payload))
            elif self._action == "update":
                for r in rows:
                    if r.get("task_key") == su.ROSTER_CONFIG_KEY:
                        r.update(self._payload)
            return SimpleNamespace(data=list(rows))

    class FakeClient:
        def table(self, name):
            assert name == "ai_references"
            return FakeTable()

    monkeypatch.setattr(su, "_supabase", lambda: FakeClient())

    # Ignores unrelated reference rows when no roster row exists yet
    assert su.fetch_cook_roster() == []

    # First save inserts the reserved row
    saved = su.save_cook_roster("Mike\nAlex\nmike")
    assert saved == ["Alex", "Mike"]
    assert any(action == "insert" and p["task_key"] == su.ROSTER_CONFIG_KEY for action, p in ops)
    assert su.fetch_cook_roster() == ["Alex", "Mike"]

    # Second save updates in place instead of duplicating
    ops.clear()
    saved2 = su.save_cook_roster(["Jordan", "Alex"])
    assert saved2 == ["Alex", "Jordan"]
    assert any(action == "update" for action, _ in ops)
    assert su.fetch_cook_roster() == ["Alex", "Jordan"]
    su.clear_cook_roster_cache()
