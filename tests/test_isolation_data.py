# SPDX-License-Identifier: GPL-3.0-or-later
"""Regression tests for silent changes, identical filenames and per-file data."""
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).parent))
import bpy
import _load

pt = _load.load()
_load.skip_before((5, 2, 0), "live drafts need Blender 5.2")
assert bpy.app.background and "--factory-startup" in sys.argv
root = Path(tempfile.mkdtemp(prefix="pt-data-"))
os.environ["BLENDER_USER_CONFIG"] = str(root / "config")
files = [root / folder / "Shot.blend" for folder in ("East", "West", "Export")]
passed = []


def check(name, ok):
    assert ok, name
    passed.append(name)
    print("ok  :", name)


def hashes():
    return [hashlib.sha256(path.read_bytes()).hexdigest() for path in files]


def go(tab):
    assert bpy.ops.project_tabs.switch(tab_id=tab.tab_id) == {"FINISHED"}
    assert pt._active is tab and bpy.data.filepath == tab.path


def paint(red):
    image = bpy.data.images.get("Paint") or bpy.data.images.new("Paint", 4, 4)
    image.use_fake_user = True
    image.pixels[:4] = [red, 1, 0, 1]
    assert image.is_dirty


def red_is(value):
    return abs(bpy.data.images["Paint"].pixels[0] - value) <= 1 / 255


for path in files:
    path.parent.mkdir()
    bpy.ops.wm.read_factory_settings(use_empty=False)
    image = bpy.data.images.new("Paint", 4, 4)
    image.use_fake_user = True
    image.generated_color = (.7, .3, .4, 1)
    bpy.ops.wm.save_as_mainfile(filepath=str(path))
initial = hashes()
bpy.ops.wm.read_factory_settings(use_empty=False)
pt.register()
# Model the native file flag after Blender's GUI has cleared it.
pt._file_modified = lambda: False
pt._undo_limit = lambda: 0
try:
    first = pt._active
    bpy.data.objects["Cube"].location.x = 42
    check("first Untitled catches an edit without an undo push", pt._active_unsaved())
    for path in files:
        assert bpy.ops.project_tabs.open(filepath=str(path)) == {"FINISHED"}
    a, b, c = pt._tabs[1:]
    go(first)
    check("opening another file keeps a modified startup project",
          not bpy.data.filepath and bpy.data.objects["Cube"].location.x == 42)
    go(a)
    labels = dict(pt._tab_labels(pt._tabs, limit=24))
    assert bpy.ops.project_tabs.move(tab_id=c.tab_id, direction="FIRST") == {"FINISHED"}
    check("identical names retain distinct suffixes after dragging",
          len(set(labels.values())) == 4 and labels == dict(pt._tab_labels(pt._tabs, limit=24)))
    paint(.33)
    go(b)
    check("same-named image in another file stays clean", red_is(.7) and not pt._active_unsaved())
    go(a)
    check("first paint is restored", red_is(.33))
    paint(.77)
    go(b)
    go(a)
    check("a second paint on the existing dirty buffer survives", red_is(.77))
    assert bpy.ops.project_tabs.new() == {"FINISHED"}
    blank = pt._active
    paint(.18)
    go(b)
    go(blank)
    check("Untitled keeps its pixels and blank destination", red_is(.18) and not bpy.data.filepath)
    go(b)
    paint_material = bpy.data.materials[0].name
    for label, change in (
        ("camera lens", lambda: setattr(bpy.data.cameras["Camera"], "lens", 74.0)),
        ("custom property", lambda: bpy.context.scene.__setitem__("tab_owner", "West")),
        ("render size", lambda: setattr(bpy.context.scene.render, "resolution_x", 961)),
        ("mesh vertices", lambda: setattr(bpy.data.objects["Cube"].data.vertices[0].co, "x", 7.0)),
        ("material color", lambda: setattr(bpy.data.materials[0], "diffuse_color", (.3, .5, .7, 1))),
    ):
        pt._settle_now()
        change()
        pt._evaluate_pending()
        check(label + " changed by script is detected", pt._active_unsaved() and not pt._untouched_since_load())
    bpy.data.materials.new("Loose")
    bpy.data.use_autopack = True
    go(a)
    check("other project has its original camera and data",
          bpy.data.cameras["Camera"].lens != 74.0 and "Loose" not in bpy.data.materials
          and "tab_owner" not in bpy.context.scene and not bpy.data.use_autopack and red_is(.77))
    record = next(e for e in json.loads((Path(pt._draft_directory) / pt._MANIFEST_FILE).read_text())["tabs"]
                  if e["path"] == b.path)
    check("recovery metadata retains Auto Pack and temporary orphan protection",
          record["autopack"] and ["materials", "Loose"] in record["draft_orphans"] and b.draft_dirty)
    go(b)
    check("all scripted changes return to their owner", bpy.data.cameras["Camera"].lens == 74
          and bpy.context.scene["tab_owner"] == "West" and bpy.context.scene.render.resolution_x == 961
          and bpy.data.objects["Cube"].data.vertices[0].co.x == 7
          and abs(bpy.data.materials[paint_material].diffuse_color[0] - .3) < .001
          and not bpy.data.materials["Loose"].use_fake_user and bpy.data.use_autopack)
    check("all original hashes unchanged before explicit Save As", hashes() == initial)
    b.nickname = "Writer"
    b.views = [{"test": "writer"}]
    c.nickname = "Old destination"
    c.views = [{"test": "retired"}]
    assert bpy.ops.wm.save_as_mainfile(filepath=str(files[-1]), check_existing=False) == {"FINISHED"}
    check("Save As over a clean tab keeps the writer's identity and view",
          pt._active is b and c not in pt._tabs and b.views == [{"test": "writer"}]
          and b.nickname == "Writer" and b.path == str(files[-1]))
    check("only the explicit destination changes", hashes()[:2] == initial[:2] and hashes()[2] != initial[2])
finally:
    pt.unregister()
    sys.modules.pop(pt._SESSION_KEY, None)
print(f"{len(passed)} checks passed")
