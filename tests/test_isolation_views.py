# SPDX-License-Identifier: GPL-3.0-or-later
"""Test state that Blender would otherwise leave in retained editor spaces."""
import json
import math
import os
import sys

import bpy

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _load

vs = _load.load()._view_state
assert bpy.app.background and "--factory-startup" in sys.argv
bpy.ops.wm.read_factory_settings(use_empty=False)
ctx = bpy.context
passed = []


def check(label, success):
    assert success, label
    passed.append(label)
    print("ok  ", label)


def editor(name, kind):
    return next(area.spaces.active for area in bpy.data.screens[name].areas if area.type == kind)


area = vs._areas(ctx.screen)[0]
view = area.spaces.active
other = editor("Modeling", "VIEW_3D")
text = editor("Scripting", "TEXT_EDITOR")
image = editor("UV Editing", "IMAGE_EDITOR")
camera = ctx.scene.camera
render = ctx.scene.render
border = render.use_border, render.border_min_x, render.border_max_x
text_a = bpy.data.texts.new("Notes A")
text_b = bpy.data.texts.new("Notes B")
image_a = bpy.data.images.new("Image A", 4, 4)
image_b = bpy.data.images.new("Image B", 4, 4)
text_a.write("First")
text_b.write("Second")
image_a.pixels[0] = 1
image_b.pixels[0] = 0


def configure(a):
    view.show_gizmo = not a
    view.show_object_select_mesh = not a
    view.overlay.show_overlays = not a
    view.overlay.show_face_orientation = a
    view.shading.type = "WIREFRAME" if a else "SOLID"
    view.shading.show_xray = a
    view.shading.color_type = "RANDOM" if a else "MATERIAL"
    view.shading.single_color = (1, 0, 0) if a else (0, 1, 0)
    view.use_render_border = a
    view.render_border_min_x = .27 if a else .13
    view.region_3d.view_location.x = 17 if a else -300
    other.region_3d.view_location.x = 34 if a else -600
    if hasattr(view.region_3d, "view_camera_roll"):
        view.region_3d.view_camera_roll = .35 if a else -.6
        view.region_3d.use_view_flip_x = a
    text.text = text_a if a else text_b
    image.image = image_a if a else image_b
    image.use_image_pin = a
    return vs.capture(ctx)


first = configure(True)
second = configure(False)
ctx.scene.camera.location.x = 88
vs.restore(ctx, first)
check("Viewport gizmos and object pickability are isolated", not view.show_gizmo and not view.show_object_select_mesh)
check("Overlay flags come from the selected project", not view.overlay.show_overlays and view.overlay.show_face_orientation)
check("Wireframe, X-ray and color source return together",
      view.shading.type == "WIREFRAME" and view.shading.show_xray and view.shading.color_type == "RANDOM")
check("Solid shading color does not leak from the other tab", tuple(view.shading.single_color) == (1, 0, 0))
check("Viewport cropping is remembered independently",
      view.use_render_border and math.isclose(view.render_border_min_x, .27, abs_tol=1e-6))
check("Viewport cropping does not modify the scene's output border",
      border == (render.use_border, render.border_min_x, render.border_max_x))
check("Local camera controls restore when supported",
      (not hasattr(view.region_3d, "view_camera_roll") or
       (math.isclose(view.region_3d.view_camera_roll, .35, abs_tol=1e-6) and view.region_3d.use_view_flip_x)))
check("Editor bindings and image pin restore together",
      image.image == image_a and image.use_image_pin and text.text == text_a)
vs.restore(ctx, second)
check("Returning to B restores its own bindings and shading",
      text.text == text_b and image.image == image_b and not image.use_image_pin and
      view.shading.type == "SOLID" and view.show_gizmo and view.overlay.show_overlays)
check("Editor switches never write text or image pixels", text_a.as_string() == "First" and text_b.as_string() == "Second"
      and image_a.pixels[0] == 1 and image_b.pixels[0] == 0)
check("A viewport restore does not rewind the camera object",
      ctx.scene.camera == camera and ctx.scene.camera.location.x == 88)

saved = json.loads(json.dumps(first, allow_nan=False))
window = saved[0]
window.pop("window")
window["screen"] = "Modeling"
window["other_screens"]["Layout"] = window["views"]
window["views"] = window["other_screens"].pop("Modeling")
vs.restore(ctx, saved)
check("Saved Layout and Modeling remain distinct when the visible workspace differs",
      view.region_3d.view_location.x == 17 and other.region_3d.view_location.x == 34)

for obj, prop, changed in ((view, "show_gizmo", True), (view.shading, "type", "SOLID"),
                           (view.overlay, "show_overlays", True), (text, "text", text_b),
                           (image, "image", image_b), (other.region_3d, "view_camera_zoom", 36)):
    before = vs.signature(ctx)
    setattr(obj, prop, changed)
    check(f"Late reader respects a change of {prop}", vs.signature(ctx) != before)
    vs.restore(ctx, first)

# Changing editors retains View3D in the space stack. Neither tab may inherit
# the other tab's live view just because the user briefly opened a text editor.
area.type = "TEXT_EDITOR"
stacked = vs.capture(ctx)
view.region_3d.view_location.x = -72
view.shading.type = "SOLID"
vs.restore(ctx, saved)
check("A saved viewport restores behind a different editor type", view.region_3d.view_location.x == 17)
view.region_3d.view_location.x = -72
vs.restore(ctx, stacked)
check("The hidden viewport restores without changing the current editor", area.type == "TEXT_EDITOR"
      and view.region_3d.view_location.x == 17 and view.shading.type == "WIREFRAME")
area.type = "VIEW_3D"
check("Revealing the hidden viewport shows its own geometry", area.spaces.active.region_3d.view_location.x == 17)

bpy.data.texts.remove(text_a, do_unlink=True)
bpy.data.images.remove(image_a, do_unlink=True)
vs.restore(ctx, second)
vs.restore(ctx, first)
check("Missing IDs clear the previous editor rather than leaving stale bindings",
      text.text is None and image.image is None and not image.use_image_pin)
vs.restore(ctx, second)
vs.restore(ctx, [])
check("No saved state clears retained text and image selections", text.text is None and image.image is None)
check("No saved state resets viewport filters without inheriting another tab's settings",
      view.overlay.show_overlays and view.show_gizmo and view.show_object_select_mesh and not view.use_render_border)
print(f"{len(passed)} checks passed")
