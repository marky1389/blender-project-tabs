"""Load the add-on in this repository as `project_tabs`, whatever the folder is called.

The repository root is the extension itself (`__init__.py`, `_view_state.py`,
`blender_manifest.toml`). Each test run imports it through this helper.
"""
import importlib.util
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def load():
    if "project_tabs" in sys.modules:
        return sys.modules["project_tabs"]
    spec = importlib.util.spec_from_file_location(
        "project_tabs", os.path.join(ROOT, "__init__.py"), submodule_search_locations=[ROOT]
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules["project_tabs"] = module
    spec.loader.exec_module(module)
    return module


def skip_before(version, reason):
    """End this test run early, successfully, on Blender versions before `version`."""
    import bpy

    if bpy.app.version < version:
        print(f"skip: Blender {bpy.app.version_string}: {reason}")
        sys.exit(0)
