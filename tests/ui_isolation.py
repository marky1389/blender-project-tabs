# SPDX-License-Identifier: GPL-3.0-or-later
"""Real-window tab isolation across differently active Blender workspaces.

Use an isolated display, disposable HOME and BLENDER_USER_CONFIG. Start with
--factory-startup --python-exit-code 1 --python tests/ui_isolation.py and
check stdout for "UI ISOLATION PASSED". The test quits its own Blender.
"""
from hashlib import sha256
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import traceback

import bpy

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _load


def space(screen, kind="VIEW_3D"):
    return next(a.spaces.active for a in bpy.data.screens[screen].areas if a.type == kind)


def make_files(folder):
    for label, x in (("A", 10), ("B", 20)):
        bpy.ops.wm.read_factory_settings(use_empty=False)
        a = label == "A"
        bpy.context.scene.camera.location.x = x
        layout = space("Layout")
        layout.region_3d.view_location.x = x
        space("Modeling").region_3d.view_location.x = 10*x
        layout.show_gizmo = layout.overlay.show_overlays = not a
        layout.show_object_select_mesh = not a
        layout.shading.type = "WIREFRAME" if a else "SOLID"
        layout.shading.show_xray = a
        # Every file contains the same named IDs with different data.
        text = bpy.data.texts.new("Notes")
        text.write("Notes from " + label)
        text.use_fake_user = True
        space("Scripting", "TEXT_EDITOR").text = text
        image = bpy.data.images.new("Colors", 4, 4)
        image.use_fake_user = True
        image.pixels[:] = [float(a), float(not a), 0.0, 1.0] * 16
        image.pack()
        editor = space("UV Editing", "IMAGE_EDITOR")
        editor.image = image
        editor.use_image_pin = a
        bpy.context.view_layer.update()
        result = bpy.ops.wm.save_as_mainfile(filepath=str(folder / (label + ".blend")))
        assert result == {"FINISHED"}


def open_tab(label):
    path = folder / (label + ".blend")
    assert bpy.ops.project_tabs.open(filepath=str(path)) == {"FINISHED"}
    assert bpy.data.filepath == str(path)
    deadline = time.monotonic() + 40.0
    while pt._view_jobs:
        assert time.monotonic() < deadline, "Timeout waiting for saved views"
        yield .1
    yield .2


def verify(label, model_x, note=""):
    a = label == "A"
    x = 10 if a else 20
    layout = space("Layout")
    assert layout.region_3d.view_location.x == x
    assert space("Modeling").region_3d.view_location.x == model_x
    assert layout.show_gizmo == layout.overlay.show_overlays == (not a)
    assert layout.show_object_select_mesh == (not a)
    assert layout.shading.type == ("WIREFRAME" if a else "SOLID")
    assert layout.shading.show_xray == a
    assert bpy.context.scene.camera.location.x == x
    editor = space("Scripting", "TEXT_EDITOR")
    assert editor.text == bpy.data.texts["Notes"]
    assert editor.text.as_string() == "Notes from " + label + note
    image = space("UV Editing", "IMAGE_EDITOR")
    assert image.image == bpy.data.images["Colors"] and image.use_image_pin == a
    assert image.image.pixels[0] == float(a) and image.image.pixels[1] == float(not a)
    print(f"ok   {label} Layout X={x}, Modeling X={model_x}, shading, camera, text and pixels", flush=True)


def exercise():
    originals = {p: sha256(p.read_bytes()).digest() for p in folder.glob("*.blend")}
    assert len(originals) == 2
    yield from open_tab("A")
    verify("A", 100)
    bpy.context.window.workspace = bpy.data.workspaces["Modeling"]
    yield .3
    assert bpy.context.window.screen.name == "Modeling"
    space("Modeling").region_3d.view_location.x = 123
    bpy.data.texts["Notes"].write(" edited")
    bpy.ops.ed.undo_push(message="Edit A text")
    yield .1
    # B was saved with Layout active while Blender now displays Modeling.
    yield from open_tab("B")
    verify("B", 200)
    space("Modeling").region_3d.view_location.x = -234
    bpy.context.window.workspace = bpy.data.workspaces["Layout"]
    yield .3
    assert bpy.context.window.screen.name == "Layout"
    for _ in range(3):
        yield from open_tab("A")
        verify("A", 123, " edited")
        yield from open_tab("B")
        verify("B", -234)
    assert all(sha256(p.read_bytes()).digest() == digest for p, digest in originals.items())
    assert len(pt._tabs) == 2 and not pt._view_jobs
    print("UI ISOLATION PASSED", bpy.app.version, flush=True)


def tick():
    try:
        with bpy.context.temp_override(window=bpy.context.window_manager.windows[0]):
            return next(sequence)
    except StopIteration:
        pass
    except Exception:
        traceback.print_exc()
    pt.unregister()
    temporary.cleanup()
    bpy.ops.wm.quit_blender("EXEC_DEFAULT")
    return None


if bpy.app.background:
    make_files(Path(sys.argv[sys.argv.index("--") + 1]))
else:
    assert "--factory-startup" in sys.argv and os.environ.get("BLENDER_USER_CONFIG")
    assert not bpy.data.filepath and not bpy.data.is_dirty
    temporary = tempfile.TemporaryDirectory(prefix="tabs-isolation-")
    folder = Path(temporary.name)
    subprocess.run([bpy.app.binary_path, "--background", "--factory-startup", "--disable-autoexec",
                    "-t", "2", "--python-exit-code", "1", "--python", __file__, "--", str(folder)],
                   check=True, timeout=60)
    pt = _load.load()
    pt.register()
    sequence = exercise()
    bpy.app.timers.register(tick, persistent=True, first_interval=.5)
