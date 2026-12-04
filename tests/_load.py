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


def fake_blender(folder, body):
    """Write a stand-in for Blender's executable that runs `body` (Python) with this Python.

    A shell script on Linux and macOS, a .cmd file on Windows."""
    script = os.path.join(folder, "fake_blender.py")
    with open(script, "w", encoding="utf-8") as stream:
        stream.write("import sys, time\n" + body)
    if os.name == "nt":
        launcher = os.path.join(folder, "fake-blender.cmd")
        with open(launcher, "w", encoding="utf-8") as stream:
            stream.write(f'@"{sys.executable}" "{script}" %*\r\n')
    else:
        launcher = os.path.join(folder, "fake-blender")
        with open(launcher, "w", encoding="utf-8") as stream:
            stream.write(f'#!/bin/sh\nexec "{sys.executable}" "{script}" "$@"\n')
        os.chmod(launcher, 0o755)
    return launcher


def try_link(make, source, target):
    """Make a symbolic or hard link, or return False where the system does not allow it
    (Windows without Developer Mode or administrator rights)."""
    try:
        make(source, target)
    except (OSError, NotImplementedError):
        return False
    return True


def unregister_at_exit(pt):
    """Turn the add-on off when this run ends, if nothing else has.

    A full Blender unloads its own menus before Python's exit handlers run, so
    there is nothing left to take the add-on out of by then."""
    import atexit

    import bpy

    def cleanup():
        if pt._tabs and hasattr(bpy.types, "UI_MT_button_context_menu"):
            pt.unregister()
    atexit.register(cleanup)


def builds_as_module():
    """Whether this Blender is the Python module (bpy from PyPI), where a script
    may point Blender's executable path at a stand-in."""
    import bpy

    try:
        bpy.app.binary_path = bpy.app.binary_path
    except AttributeError:
        return False
    return True


def skip_before(version, reason):
    """End this test run early, successfully, on Blender versions before `version`."""
    import bpy

    if bpy.app.version < version:
        print(f"skip: Blender {bpy.app.version_string}: {reason}")
        sys.exit(0)
