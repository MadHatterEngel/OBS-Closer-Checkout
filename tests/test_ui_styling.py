"""
Tests for ui_styling.py, unified uploader CSS, and semantic button hierarchy (Part 2 items 1-5).
"""
import re
from pathlib import Path
from unittest.mock import MagicMock

import streamlit as st

import ui_styling

ROOT = Path(__file__).resolve().parent.parent
UPLOADER_HTML = ROOT / "components" / "bulk_uploader_comp" / "index.html"


def _capture_css(fn):
    chunks = []
    orig = st.markdown
    st.markdown = lambda body, **kwargs: chunks.append(body)
    try:
        fn()
    finally:
        st.markdown = orig
    return "\n".join(chunks)


def test_button_hierarchy_rules_exist_and_blanket_red_override_is_gone():
    css = _capture_css(ui_styling.apply_custom_css)

    # No blanket `.stButton>button` override forcing every button solid red
    assert ".stButton>button" not in css
    assert 'stBaseButton-primary' in css
    assert 'stBaseButton-secondary' in css
    assert 'stBaseButton-tertiary' in css
    assert 'stBaseButton-primaryFormSubmit' in css
    assert 'stBaseButton-secondaryFormSubmit' in css
    assert 'stBaseButton-tertiaryFormSubmit' in css
    assert ':disabled' in css


def test_invalid_contains_css_and_blanket_stalert_tint_removed():
    css = _capture_css(ui_styling.apply_custom_css)

    assert ":contains(" not in css
    # Do not paint all .stAlert boxes with a red border/tint
    assert not re.search(r"\.stAlert\s*\{", css)
    assert '[data-testid="stAlertContainer"]' in css


def test_brittle_dark_container_selector_replaced_with_stable_st_key_cards():
    css = _capture_css(ui_styling.apply_custom_css)

    assert 'style*="flex-direction: column;"' not in css
    assert "margin-bottom: -10px" not in css
    assert ".st-key-session_bar" in css
    assert 'st-key-task_card_' in css
    assert 'st-key-task_card_warn_' in css
    assert 'st-key-edit_card_' in css


def test_touch_targets_and_button_design_unified_with_bulk_uploader():
    custom_css = _capture_css(ui_styling.apply_custom_css)
    mobile_css = _capture_css(ui_styling.apply_mobile_tweaks)
    uploader_html = UPLOADER_HTML.read_text(encoding="utf-8")

    # Unified Outback Red (#E41B23) and hover (#C0141D) across both Streamlit and uploader iframe
    assert "#E41B23" in custom_css
    assert "#C0141D" in custom_css
    assert "#E41B23" in uploader_html
    assert "#C0141D" in uploader_html
    assert "#E2231A" not in uploader_html  # old mismatched red removed

    # Unified 8px border-radius and >=48px mobile touch target height
    assert "border-radius: 8px !important;" in custom_css
    assert "border-radius: 8px;" in uploader_html
    assert "min-height: 48px !important;" in mobile_css
    assert "min-height: 48px;" in uploader_html


def test_bottom_padding_clears_streamlit_cloud_manage_app_badge():
    custom_css = _capture_css(ui_styling.apply_custom_css)
    mobile_css = _capture_css(ui_styling.apply_mobile_tweaks)

    def _extract_padding_bottom_rem(css_text):
        match = re.search(r"padding-bottom:\s*([0-9.]+)rem", css_text)
        assert match, "expected padding-bottom in rem"
        return float(match.group(1))

    assert _extract_padding_bottom_rem(custom_css) >= 5.0
    assert _extract_padding_bottom_rem(mobile_css) >= 5.0


def test_closer_app_assigns_semantic_button_types(monkeypatch):
    """Verify primary CTAs, secondary actions, and tertiary destructive buttons in app_vers2.py."""
    from tests.test_closer_app import PHOTO_1, PHOTO_2, KEY_A, KEY_B, ok, start, button
    import sys
    import types
    import ai_validator
    import storage_utils

    supabase = MagicMock(name="supabase")
    station_tasks = {"Grill": [{"task": "Wipe table"}, {"task": "Empty trash"}]}

    config = types.ModuleType("config")
    config.supabase = supabase
    config.fetch_station_tasks = lambda: station_tasks
    monkeypatch.setitem(sys.modules, "config", config)

    components = types.ModuleType("components")
    components.bulk_uploader = lambda **kwargs: None
    components.clear_uploader_buffer = lambda key=None: None
    components.cook_memory = lambda **kwargs: None
    monkeypatch.setitem(sys.modules, "components", components)

    monkeypatch.setattr(
        ai_validator,
        "validate_bulk_photos_with_ai",
        lambda *a, **kw: (
            {KEY_A: ok(), KEY_B: {"status": "FAIL", "reason": "Dirty", "feedback": "Wipe it"}},
            {KEY_A: [PHOTO_1], KEY_B: [PHOTO_2]},
        ),
    )
    monkeypatch.setattr(storage_utils, "fetch_reference_map", lambda keys: {})
    monkeypatch.setattr(storage_utils, "fetch_reference_urls", lambda keys: {})
    monkeypatch.setattr(storage_utils, "fetch_cook_roster", lambda: [])

    # Mode 1 with staged photos: Process & Verify = primary, Switch Station = secondary,
    # Clear All Photos & remove thumbnails = tertiary
    at = start([PHOTO_1, PHOTO_2])
    assert button(at, "Process & Verify").proto.type == "primary"
    assert button(at, "Switch Station").proto.type == "secondary"
    assert button(at, "Clear All Photos").proto.type == "tertiary"
    assert button(at, "❌").proto.type == "tertiary"

    # Mode 2 with failed task: Re-Verify = primary, Flag for Manager Review = secondary
    button(at, "Process & Verify").click().run()
    assert not at.exception
    assert button(at, "Re-Verify").proto.type == "primary"
    assert button(at, "Flag for Manager Review").proto.type == "secondary"


def test_photo_match_diagnosis_badge_styles_present():
    css = _capture_css(ui_styling.apply_custom_css)
    assert ".photo-match-badge" in css
    assert ".photo-match-badge.missing" in css
