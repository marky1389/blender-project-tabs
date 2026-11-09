# SPDX-License-Identifier: GPL-3.0-or-later
"""Check for executable data before using Blender's Untitled startup loader."""

import os
import sys

import bpy


def contains_script_sources(data_blocks):
    # Libraries can change between inspection and recovery. Registered text
    # and Freestyle modules also need Blender's explicit trust workflow.
    if bpy.data.libraries or any(text.use_module for text in bpy.data.texts):
        return True
    for scene in bpy.data.scenes:
        for layer in scene.view_layers:
            settings = getattr(layer, "freestyle_settings", None)
            if settings and any(module.script for module in settings.modules):
                return True

    for data in data_blocks:
        # Main's ID iterator excludes embedded material, world, light and
        # texture node trees. Their drivers can also invoke Python.
        for block in (data, getattr(data, "node_tree", None)):
            animation = getattr(block, "animation_data", None)
            if animation and any(
                curve.driver.type == "SCRIPTED" and not curve.driver.is_simple_expression
                for curve in animation.drivers
            ):
                return True
    return False


if __name__ == "__main__":
    # The parent launches an isolated Blender with factory settings and
    # auto-execution disabled before reading the serialized checkpoint.
    path = sys.argv[sys.argv.index("--") + 1]
    if bpy.app.autoexec_override is not False:
        raise RuntimeError("The draft checker requires --disable-autoexec.")
    result = bpy.ops.wm.open_mainfile(filepath=path, load_ui=False, use_scripts=False)
    if "FINISHED" not in result or not os.path.samefile(bpy.data.filepath, path):
        raise RuntimeError("Could not read the requested Untitled draft.")
    if contains_script_sources(bpy.data.user_map()):
        raise RuntimeError("The Untitled draft requires an explicit trust choice.")
