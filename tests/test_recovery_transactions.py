"""Recovery-list write failures must preserve both live work and prior recovery files."""

import hashlib
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import bpy
import _load

pt = _load.load()
root = Path(tempfile.mkdtemp(prefix="pt-recovery-transactions-"))
os.environ["BLENDER_USER_CONFIG"] = str(root / "config")
passed = []


def check(name, condition):
    if not condition:
        raise AssertionError(name)
    passed.append(name)
    print("ok  :", name)


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def value():
    return bpy.data.objects["Cube"].location.x


def listed(folder):
    return json.loads((Path(folder) / pt._MANIFEST_FILE).read_text())


def make(path, location):
    bpy.ops.wm.read_factory_settings(use_empty=False)
    bpy.data.objects["Cube"].location.x = location
    bpy.ops.wm.save_as_mainfile(filepath=str(path))


def reject_manifest(source, destination):
    if Path(destination).name == pt._MANIFEST_FILE:
        raise PermissionError("injected recovery-list publication failure")
    return real_replace(source, destination)


first, second = root / "Alpha.blend", root / "Beta.blend"
make(first, 1.0)
make(second, 2.0)
bpy.ops.wm.open_mainfile(filepath=str(first))
pt.register()
pt._report_sink = []
native_dirty = [False]
pt._project_has_edits = lambda: pt._recovered or pt._history_changed or native_dirty[0]
pt._show_dialog = lambda *_args: True
real_replace = pt.os.replace
originals = digest(first), digest(second)

try:
    # Updating a draft must publish the new recovery list before retiring its predecessor.
    bpy.data.objects["Cube"].location.x = 11.0
    native_dirty[0] = True
    pt._snapshot_active(dirty=True)
    tab = pt._active
    previous = Path(tab.draft_path)
    manifest = Path(pt._draft_directory) / pt._MANIFEST_FILE
    previous_list, previous_hash = manifest.read_bytes(), digest(previous)
    bpy.data.objects["Cube"].location.x = 21.0
    with patch.object(pt.os, "replace", side_effect=reject_manifest):
        try:
            result = bpy.ops.project_tabs.switch(filepath=str(second))
        except RuntimeError as error:
            assert "Could not update the list of unsaved tabs" in str(error), error
            result = {"CANCELLED"}
    check("failed list publication cancels the tab switch", result == {"CANCELLED"} and pt._active is tab)
    check("the current project and latest edit stay open", bpy.data.filepath == str(first) and value() == 21.0)
    check("the listed predecessor and its metadata survive", manifest.read_bytes() == previous_list
          and previous.exists() and digest(previous) == previous_hash and tab.draft_path == str(previous))
    pt._snapshot_active(dirty=True)
    check("retry publishes the replacement before retiring the old copy", not previous.exists()
          and listed(pt._draft_directory)["tabs"][0]["draft"] == Path(tab.draft_path).name)

    # Undo can finish loading before a list write fails. Keep the old listed bytes and usable Redo.
    previous = Path(tab.draft_path)
    previous_list, previous_hash = manifest.read_bytes(), digest(previous)
    bpy.data.objects["Cube"].location.x = 7.0
    older = pt._write_working_copy(tab, "undo-", durable=False, verified=True)
    bpy.data.objects["Cube"].location.x = 21.0
    tab.undo_states.append(older)
    with patch.object(pt, "_fsync_path", side_effect=OSError("injected undo-step flush failure")):
        try:
            pt._history_step(-1)
        except OSError as error:
            check("an undo-step flush failure is reported before loading", "undo-step flush failure" in str(error))
        else:
            raise AssertionError("a non-durable undo step was promoted")
    check("failed undo flush keeps the live state, history, and recovery list", value() == 21.0
          and tab.undo_states[-1] == older and previous.exists() and manifest.read_bytes() == previous_list)
    with patch.object(pt.os, "replace", side_effect=reject_manifest):
        changed = pt._history_step(-1)
    check("undo still loads the selected state when publication fails", changed and value() == 7.0)
    check("undo retains the previously listed recovery copy", previous.exists() and digest(previous) == previous_hash
          and manifest.read_bytes() == previous_list)
    check("redo is usable after the failed list write", pt._history_step(1) and value() == 21.0)
    check("undo is usable again after the list write recovers", pt._history_step(-1) and value() == 7.0)

    # Set up an abandoned session containing two real copies with changes absent from the originals.
    old = root / "abandoned-session"
    current = root / "restoring-session"
    old.mkdir()
    current.mkdir()
    saved = []
    for index, (project, location) in enumerate(((first, 31.0), (second, 32.0))):
        bpy.ops.wm.open_mainfile(filepath=str(project))
        bpy.data.objects["Cube"].location.x = location
        draft = old / f"copy-{index}_autosave.blend"
        bpy.ops.wm.save_auto_save()
        shutil.copyfile(pt._native_autosave_path(), draft)
        stamp, original = pt._file_stamp(str(draft), follow_symlinks=False), pt._file_stamp(str(project))
        saved.append({"path": str(project), "draft": draft.name, "draft_size": stamp[2],
                      "draft_mtime_ns": stamp[3], "file_size": original[2], "file_mtime_ns": original[3]})
    data = {"format": 1, "closed": False, "tabs": saved}
    (old / pt._MANIFEST_FILE).write_text(json.dumps(data))
    old_list = (old / pt._MANIFEST_FILE).read_bytes()
    old_hashes = [digest(old / entry["draft"]) for entry in saved]
    bpy.ops.wm.open_mainfile(filepath=str(first))
    pt._release_lock(pt._session_lock)
    pt._session_lock = None
    pt._tabs[:] = [pt.Project(str(first), file_stamp=pt._file_stamp(str(first)))]
    front = pt._active = pt._tabs[0]
    pt._draft_directory = str(current)
    pt._manifest_written = None
    pt._recovered = pt._history_changed = native_dirty[0] = False
    session = [(0, str(old), data, None)]
    with patch.object(pt, "_left_sessions", return_value=session), patch.object(pt.os, "replace", side_effect=reject_manifest):
        pt._reopen_left_tabs(bpy.context)
    check("failed startup adoption retains the old list and every original copy", (old / pt._MANIFEST_FILE).read_bytes() == old_list
          and [digest(old / entry["draft"]) for entry in saved] == old_hashes)
    check("failed adoption does not leave duplicate provisional tabs", pt._tabs == [front]
          and not list(current.glob("*_autosave.blend")) and value() == 1.0)

    real_copy = pt._copy_draft_bytes
    def reject_second(source, *args, **kwargs):
        if Path(source) == old / saved[1]["draft"]:
            raise PermissionError("injected second-copy failure")
        return real_copy(source, *args, **kwargs)

    real_unlink = pt.os.unlink
    retired = []
    def verify_publication(path, *args, **kwargs):
        if Path(path) in {old / entry["draft"] for entry in saved}:
            entries = listed(current)["tabs"]
            check("a retiring source already has a published replacement", all((current / entry["draft"]).is_file() for entry in entries)
                  and any(entry["path"] == str(first) for entry in entries))
            retired.append(Path(path))
        return real_unlink(path, *args, **kwargs)

    def verify_unique_list(source, destination):
        result = real_replace(source, destination)
        if Path(destination) == current / pt._MANIFEST_FILE:
            entries = listed(current)["tabs"]
            check("the recovery list never repeats a provisional front-tab copy", len(entries) == len({entry["draft"] for entry in entries}))
        return result

    with patch.object(pt, "_left_sessions", return_value=session), patch.object(pt, "_copy_draft_bytes", side_effect=reject_second), \
            patch.object(pt.os, "unlink", side_effect=verify_publication), patch.object(pt.os, "replace", side_effect=verify_unique_list):
        pt._reopen_left_tabs(bpy.context)
    check("partial startup adoption restores the front copy without duplicates", pt._tabs == [front] and value() == 31.0 and front.draft_dirty)
    check("partial startup adoption keeps the untransferred source and its list", (old / saved[1]["draft"]).is_file()
          and digest(old / saved[1]["draft"]) == old_hashes[1] and (old / pt._MANIFEST_FILE).is_file())
    check("only the untransferred draft remains eligible for retry", listed(old)["tabs"] == [saved[1]])
    check("the completed source was retired only after publication", retired == [old / saved[0]["draft"]])
    with patch.object(pt, "_left_sessions", return_value=session):
        pt._reopen_left_tabs(bpy.context)
    beta = pt._find(str(second))
    check("retry restores the remaining copy and retires the old session", beta is not None and beta.draft_dirty and not old.exists())
    check("the remaining restored project retains its unsaved data", bpy.ops.project_tabs.switch(tab_id=beta.tab_id) == {"FINISHED"} and value() == 32.0)
    check("the original project files were never overwritten", (digest(first), digest(second)) == originals)

    # A stale pathname stat must not certify different bytes read through the file descriptor.
    race_folder = root / "changed-source"
    race_folder.mkdir()
    race = race_folder / "changed_autosave.blend"
    race.write_bytes(b"prior")
    earlier = race.stat()
    race.write_bytes(b"later")
    os.utime(race, ns=(earlier.st_atime_ns, earlier.st_mtime_ns + 1_000_000_000))
    original_lstat = pt.os.lstat
    stale_read = [False]
    def stale_once(path, *args, **kwargs):
        if Path(path) == race and not stale_read[0]:
            stale_read[0] = True
            return earlier
        return original_lstat(path, *args, **kwargs)
    with patch.object(pt.os, "lstat", side_effect=stale_once):
        taken = pt._take_left_draft(str(race_folder), {"draft": race.name, "draft_size": earlier.st_size,
                                                    "draft_mtime_ns": earlier.st_mtime_ns})
    check("changed recovery bytes are verified against the descriptor actually copied", taken is not None
          and not taken[2] and Path(taken[0]).read_bytes() == b"later")
    check("inspecting the changed recovery copy retains its source", race.read_bytes() == b"later")
finally:
    pt.unregister()
    sys.modules.pop(pt._SESSION_KEY, None)

print(f"\n{len(passed)} checks passed")
