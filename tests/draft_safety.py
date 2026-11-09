"""Exercise working-copy save identity in Blender 5.2+ using disposable files.

blender --background --factory-startup --python-exit-code 1 --python tests/draft_safety.py
"""

import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

import bpy

sys.path.insert(0, str(Path(__file__).resolve().parent))
from path_safety import digest, load_addon


def tab_op(operator, **properties):
    window = bpy.context.window_manager.windows[0]
    with bpy.context.temp_override(window=window):
        return operator(**properties)


def switch(tab):
    assert tab_op(bpy.ops.project_tabs.switch, tab_id=tab.tab_id) == {"FINISHED"}
    assert bpy.data.filepath == tab.path


def test_copy_integrity(root, addon):
    source = root / "source.blend"
    target = root / "target.blend"
    source.write_bytes(b"working copy")
    target.write_bytes(b"original target")
    stamp = addon._file_stamp(source, follow_symlinks=False)

    # A replacement can have the same size and modification time.
    replacement = root / "replacement.blend"
    replacement.write_bytes(b"changed copy")
    before = source.stat()
    os.utime(replacement, ns=(before.st_atime_ns, before.st_mtime_ns))
    replacement.replace(source)
    try:
        addon._copy_draft_bytes(source, target, stamp)
    except OSError as error:
        assert "changed before" in str(error), error
    else:
        raise AssertionError("Replaced draft was copied")
    assert target.read_bytes() == b"original target"

    stamp = addon._file_stamp(source, follow_symlinks=False)
    copy_bytes = addon.shutil.copyfileobj

    def change_source(original, destination, length):
        copy_bytes(original, destination, length=length)
        os.utime(source, ns=(before.st_atime_ns, before.st_mtime_ns + 3_000_000_000))

    with patch.object(addon.shutil, "copyfileobj", new=change_source):
        try:
            addon._copy_draft_bytes(source, target, stamp)
        except OSError as error:
            assert "changed while" in str(error), error
        else:
            raise AssertionError("Concurrent draft edit was accepted")


def test_drafts(root, addon):
    first = root / "First.blend"
    second = root / "Second.blend"
    for path in (first, second):
        bpy.context.scene.name = path.stem
        assert bpy.ops.wm.save_as_mainfile(filepath=str(path)) == {"FINISHED"}
    assert bpy.ops.wm.open_mainfile(filepath=str(first)) == {"FINISHED"}
    before = [digest(path) for path in (first, second)]

    addon.register()
    addon._draft_directory = str(root)
    try:
        first_tab = addon._active
        bpy.context.scene.frame_set(23)
        bpy.data.materials.new("Unsaved Orphan")
        bpy.ops.mesh.primitive_uv_sphere_add()
        bpy.context.object.name = "Unsaved Mesh"
        bpy.ops.ed.undo_push(message="Edit First")
        assert tab_op(bpy.ops.project_tabs.switch, filepath=str(second)) == {"FINISHED"}
        assert first_tab.draft_path and first_tab.draft_dirty
        second_tab = addon._active
        assert "Unsaved Mesh" not in bpy.data.objects
        bpy.context.scene.frame_set(51)
        switch(first_tab)
        assert bpy.context.scene.frame_current == 23
        assert "Unsaved Mesh" in bpy.data.objects
        assert not bpy.data.materials["Unsaved Orphan"].use_fake_user
        assert [digest(path) for path in (first, second)] == before

        copy = root / "Copy.blend"
        assert bpy.ops.wm.save_as_mainfile(filepath=str(copy), copy=True) == {"FINISHED"}
        assert addon._active is first_tab and first_tab.draft_dirty
        assert [digest(path) for path in (first, second)] == before
        assert bpy.ops.wm.save_mainfile() == {"FINISHED"}
        assert addon._active is first_tab and not first_tab.draft_path
        assert digest(first) != before[0] and digest(second) == before[1]
        switch(second_tab)
        assert bpy.context.scene.frame_current == 51

        assert tab_op(bpy.ops.project_tabs.new) == {"FINISHED"}
        untitled = addon._active
        bpy.context.scene.name = "Unsaved Untitled"
        switch(second_tab)
        switch(untitled)
        assert bpy.data.filepath == "" and bpy.context.scene.name == "Unsaved Untitled"
        destination = root / "New Project.blend"
        assert bpy.ops.wm.save_as_mainfile(filepath=str(destination)) == {"FINISHED"}
        assert addon._active is untitled and untitled.path == str(destination)
        assert digest(second) == before[1]

        # Invalidating the previous draft must leave the currently live file alone.
        second_draft = Path(second_tab.draft_path)
        second_draft.write_bytes(b"Invalid checkpoint")
        try:
            result = tab_op(bpy.ops.project_tabs.switch, tab_id=second_tab.tab_id)
        except RuntimeError as error:
            assert "draft is missing or changed" in str(error), error
        else:
            assert result == {"CANCELLED"}
        assert addon._active is untitled and bpy.data.filepath == str(destination)
        assert bpy.context.scene.name == "Unsaved Untitled"
        assert digest(second) == before[1]
    finally:
        addon.unregister()


if bpy.app.version >= (5, 2, 0):
    with TemporaryDirectory(prefix="project-tabs-draft-safety-") as directory:
        root = Path(directory)
        addon = load_addon()
        test_copy_integrity(root, addon)

        # CPython on Windows can report a different ctime through fstat()
        # than through stat() even for the exact same unchanged file.
        original_fstat = os.fstat

        def windows_style_fstat(fd):
            info = original_fstat(fd)
            return SimpleNamespace(
                st_mode=info.st_mode, st_dev=info.st_dev, st_ino=info.st_ino,
                st_size=info.st_size, st_mtime_ns=info.st_mtime_ns,
                st_ctime_ns=info.st_ctime_ns + 123_000_000,
            )

        with patch.object(os, "fstat", new=windows_style_fstat):
            test_drafts(root, addon)
    print("PASS replaced draft rejected, concurrent draft edits detected, and split stat/fstat timestamps accepted")
    print("PASS draft round-trip, orphan data, Save, Save Copy, Untitled, and invalid draft")
