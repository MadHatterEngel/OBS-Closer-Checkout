import os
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

def bulk_uploader(
    key=None,
    show_camera=False,
    gallery_label="📁 Select Multiple Photos",
    camera_label="📷 Snap Photo Now",
    max_files=25,
):
    return _bulk_uploader_func(
        key=key,
        show_camera=show_camera,
        gallery_label=gallery_label,
        camera_label=camera_label,
        max_files=max_files,
    )
