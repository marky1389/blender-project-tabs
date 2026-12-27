"""File and history isolation with real Blender writes, images and native undo."""

import hashlib
import os
from pathlib import Path
import sys
import tempfile
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import bpy
import _load

if bpy.app.version < (5, 2, 0):
    print("skip: cross-tab history requires Blender 5.2 or later")
    sys.exit(0)

pt = _load.load()
root = Path(tempfile.mkdtemp(prefix="pt-isolate-files-"))
os.environ["BLENDER_USER_CONFIG"] = str(root / "config")
passed = []


def check(name, condition):
    if not condition:
        raise AssertionError(name)
    passed.append(name)
    print("ok  :", name)


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).digest()


def value():
    return bpy.data.objects["Cube"].location.x


def edit(x):
    bpy.data.objects["Cube"].location.x = x
    bpy.ops.ed.undo_push(message=f"Move to {x}")


def copy_at(tab, x):
    bpy.data.objects["Cube"].location.x = x
    return pt._write_working_copy(tab, "undo-", durable=False)


def review_to_end():
    for _ in range(20):
        if pt._continue_review() is None:
            return
    raise AssertionError("Save review stalled")


bpy.ops.wm.read_factory_settings(use_empty=False)
project = root / "Studio.blend"
bpy.ops.wm.save_as_mainfile(filepath=str(project))
original = digest(project)
pt.register()

try:
    # Blender background mode never clears the dirty flag via the screen notifier.
    # Simulate that notification only, then modify a property without an undo push.
    tab = pt._active
    tab.undo_states.append(copy_at(tab, 1.0))
    bpy.data.objects["Cube"].location.x = 2.0
    pt._snapshot_active(dirty=True)
    assert "FINISHED" in pt._load_tab(tab)
    with patch.object(pt, "_blender_modified", return_value=False):
        bpy.context.scene["direct"] = "must survive redo"
        check("script edit is detected even without a native history step",
              not pt._untouched_since_load() and not pt._native_can(-1))
        check("cross-tab undo loads the older state", pt._history_step(-1) and value() == 1.0)
        check("redo restores both the recent state and a later script edit",
              pt._history_step(1) and value() == 2.0 and bpy.context.scene.get("direct") == "must survive redo")

    # Start an independent native stack on the file. Walking through native redo
    # during a failed cross-tab undo must not leave the newest state on screen.
    bpy.ops.wm.open_mainfile(filepath=str(project), load_ui=False, use_scripts=False)
    tab = pt._active
    older = copy_at(tab, 6.0)
    tab.undo_states.append(older)
    for position in (7.0, 8.0, 9.0):
        edit(position)
    assert pt._native_step(-1) and pt._native_step(-1)
    check("native redo is available before crossing the history boundary",
          value() == 7.0 and not pt._native_can(-1) and pt._native_can(1))

    real_write = pt._write_working_copy

    def reject_newest(*args, **kwargs):
        if value() == 9.0:
            raise OSError("simulated full disk")
        return real_write(*args, **kwargs)

    for failure, message in (
        (patch.object(pt, "_write_working_copy", side_effect=reject_newest), "simulated full disk"),
        (patch.object(pt, "_restore_draft", side_effect=RuntimeError("unreadable step")), "unreadable step"),
    ):
        files = set(Path(pt._draft_directory).glob("*_autosave.blend"))
        with failure:
            try:
                pt._history_step(-1)
            except (OSError, RuntimeError) as error:
                check(f"{message} is reported", message in str(error))
            else:
                raise AssertionError("Undo reported success despite " + message)
        check(f"{message} keeps the exact original native undo position",
              value() == 7.0 and not pt._native_can(-1) and pt._native_can(1))
        check(f"{message} keeps previous steps and removes failed temporary copies",
              tab.undo_states == [older] and set(Path(pt._draft_directory).glob("*_autosave.blend")) == files)
        check(f"{message} leaves native redo and undo usable",
              pt._native_step(1) and value() == 8.0 and pt._native_step(-1) and value() == 7.0)
    check("retry reaches the stored step and returns to the latest native state",
          pt._history_step(-1) and value() == 6.0 and pt._history_step(1) and value() == 7.0
          and pt._history_step(1) and value() == 9.0)
    check("history navigation never writes the original", digest(project) == original)

    pt._snapshot_active(dirty=True)
    tab.undo_states.append(copy_at(tab, 4.0))
    pt._captured = 1
    previous = tab.undo_states.copy()
    pt._replay_undo_history(tab, 0)
    check("a failed fast switch never consumes another tab's capture count",
          tab.undo_states == previous and Path(previous[-1][0]).is_file())
    pt._captured = 1
    with patch.object(pt, "_native_step", return_value=False):
        pt._replay_undo_history(tab, 1)
    check("a failed native replay restores the latest verified copy and keeps the timeline",
          pt._active is tab and value() == 9.0 and tab.undo_states == previous
          and digest(project) == original)

    # Clean visited files can carry a prior undo and redo timeline even when
    # they have no working copy. Neither stack belongs to a replacement file.
    bpy.ops.wm.read_factory_settings(use_empty=False)
    other = root / "Other.blend"
    saved = root / "Saved.blend"
    bpy.data.objects["Cube"].location.x = 9.0
    bpy.ops.wm.save_as_mainfile(filepath=str(other))
    bpy.data.objects["Cube"].location.x = 7.0
    bpy.ops.wm.save_as_mainfile(filepath=str(saved))
    tab = pt._active
    tab.undo_states.append(copy_at(tab, 3.0))
    tab.redo_states.append(copy_at(tab, 8.0))
    history = [Path(item[0]) for item in tab.undo_states + tab.redo_states]
    bpy.data.objects["Cube"].location.x = 7.0
    bpy.ops.wm.save_mainfile()
    pt._settle_now()
    with patch.object(pt, "_project_has_edits", return_value=False), \
            patch.object(pt, "_blender_modified", return_value=False):
        assert bpy.ops.project_tabs.open(filepath=str(other)) == {"FINISHED"}
        check("clean departure keeps the timeline without making another working copy",
              not tab.draft_path and tab.undo_states and tab.redo_states)
        saved.write_bytes(other.read_bytes())
        replacement = digest(saved)
        assert pt._original_changed(tab)
        assert bpy.ops.project_tabs.switch(tab_id=tab.tab_id) == {"FINISHED"}
        check("the replacement opens at its own save target", pt._active is tab and value() == 9.0
              and bpy.data.filepath == str(saved) and digest(saved) == replacement)
        check("the replacement never inherits the previous project's timeline",
              not tab.undo_states and not tab.redo_states and not any(path.exists() for path in history))

    # Force a real write error. A regular file in the path also fails for users
    # with sufficient privileges to bypass directory permission checks.
    bpy.ops.wm.read_factory_settings(use_empty=False)
    assets = root / "textures"
    assets.mkdir()
    texture = assets / "paint.png"
    image = bpy.data.images.new("Paint", width=4, height=4, alpha=True)
    image.pixels[:] = [0.25, 0.25, 0.25, 1] * 16
    image.filepath_raw = str(texture)
    image.file_format = "PNG"
    image.save()
    bpy.data.images.remove(image)
    image = bpy.data.images.load(str(texture))
    image.use_fake_user = True
    painted = root / "Painted.blend"
    bpy.ops.wm.save_as_mainfile(filepath=str(painted))
    tab = pt._active
    on_disk = digest(painted)
    image.pixels[:] = [1.0, 0.75, 0.5, 1] * 16
    assert image.is_dirty
    texture.unlink()
    assets.rmdir()
    assets.write_bytes(b"not a directory")
    pt._snapshot_active(dirty=True)
    draft = Path(tab.draft_path)
    old_copy = digest(draft)
    paused = []
    with patch.object(pt, "_popup_message", side_effect=lambda ctx, title, message: paused.append((title, message))):
        assert bpy.ops.project_tabs.close(tab_id=tab.tab_id, action="SAVE") == {"FINISHED"}
        review_to_end()
    check("saving an inaccessible external texture pauses the close review",
          bool(paused) and pt._review is None and tab in pt._tabs and pt._active is tab)
    check("failed image save retains the paint and original save destination",
          image.is_dirty and image.pixels[0] == 1.0 and bpy.data.filepath == str(painted))
    check("failed image save preserves the project and prior recovery copy",
          digest(painted) == on_disk and draft.exists() and digest(draft) == old_copy)
    assets.unlink()
    assets.mkdir()
    assert bpy.ops.project_tabs.close(tab_id=tab.tab_id, action="SAVE") == {"FINISHED"}
    review_to_end()
    check("successful retry writes the texture, closes the tab and retires its draft",
          texture.is_file() and texture.stat().st_size > 0 and tab not in pt._tabs and not draft.exists())

    # The save and the subsequent close are different timer callbacks. A new
    # edit in that interval needs its own decision, even during Save All.
    pt.unregister()
    sys.modules.pop(pt._SESSION_KEY, None)
    bpy.ops.wm.read_factory_settings(use_empty=False)
    recent = root / "Recent.blend"
    bpy.ops.wm.save_as_mainfile(filepath=str(recent))
    pt.register()
    tab = pt._active
    for action in ("CLOSE", "QUIT"):
        notices, exits = [], []
        edit(5.0)
        # Do not terminate the test Blender. Only the final quit call is stubbed.
        with patch.object(pt, "_popup_message", side_effect=lambda *_: notices.append(True)), \
                patch.object(pt, "_quit_now", side_effect=lambda *_: exits.append(True)):
            pt._begin_review([tab], action, closing=tab if action == "CLOSE" else None)
            if action == "QUIT":
                pt._review.answer = "SAVE"
            assert pt._continue_review() is not None and not pt._review.pending
            just_saved = digest(recent)
            edit(8.0)
            assert pt._active_unsaved()
            review_to_end()
        check(f"{action} stops if a new edit arrives immediately after saving",
              not exits and notices and tab in pt._tabs and pt._active is tab and pt._review is None)
        check(f"{action} leaves the late edit live and the confirmed save intact",
              value() == 8.0 and digest(recent) == just_saved and bpy.data.filepath == str(recent))

    # Backup restores and sync tools can preserve both file size and mtime.
    # A replacement with a different identity must not pass as the old file.
    pt._snapshot_active(dirty=True)
    entry = next(e for e in pt._manifest_entries() if e["path"] == tab.path)
    draft = Path(tab.draft_path)
    check("the original project is accepted before replacement",
          pt._restored_file_stamp(tab.path, entry) == tab.file_stamp)
    copied = pt._take_left_draft(str(draft.parent), entry)
    check("the original working copy is accepted before replacement", copied and copied[2])
    pt._remove_if_unchanged(copied[0], copied[1])

    def replace_with_equal_metadata(path):
        before = path.stat()
        other = path.with_suffix(".replacement")
        data = bytearray(path.read_bytes())
        data[-1] ^= 1
        other.write_bytes(data)
        os.utime(other, ns=(before.st_atime_ns, before.st_mtime_ns))
        os.replace(other, path)
        assert path.stat().st_size == before.st_size and path.stat().st_mtime_ns == before.st_mtime_ns

    replace_with_equal_metadata(recent)
    check("recovery detects a replaced project even with matching size and mtime",
          pt._restored_file_stamp(tab.path, entry) is None)
    replace_with_equal_metadata(draft)
    copied = pt._take_left_draft(str(draft.parent), entry)
    check("a replaced draft with matching size and mtime is only a conflict copy",
          copied and not copied[2] and digest(copied[0]) == digest(draft))
    pt._remove_if_unchanged(copied[0], copied[1])
finally:
    pt.unregister()
    sys.modules.pop(pt._SESSION_KEY, None)

print(f"\n{len(passed)} checks passed")
