# SPDX-License-Identifier: GPL-3.0-or-later
"""A session tab strip for independent Blender project files."""

import errno
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
from collections import Counter
from contextlib import contextmanager
from dataclasses import dataclass, field
from itertools import chain, islice
from types import SimpleNamespace
from uuid import uuid4

import bpy
from bpy.app.handlers import persistent
from bpy.props import BoolProperty, CollectionProperty, EnumProperty, IntProperty, StringProperty
from bpy.types import Operator, Panel, PropertyGroup

from ._untitled import contains_script_sources


@dataclass(eq=False)
class Project:
    path: str
    nickname: str = ""
    preload_assets: tuple[str, ...] = ()
    file_stamp: tuple[int, ...] | None = None
    draft_path: str = ""
    draft_stamp: tuple[int, ...] | None = None
    draft_dirty: bool = False
    draft_orphans: frozenset[tuple[str, str]] = frozenset()
    draft_script_safe: bool = False
    recovery_only: bool = False
    tab_id: str = field(default_factory=lambda: uuid4().hex)

    @property
    def file_label(self):
        return os.path.splitext(os.path.basename(self.path))[0] if self.path else "Untitled"

    @property
    def label(self):
        label = self.nickname or self.file_label
        return f"Recovery · {label}" if self.recovery_only else label


_tabs = []
_active = None
_recovered = False
_history_changed = False
_load_generation = 0
_load_target = None
_catalog_pending = False
_draft_directory = ""
_native_autosaves = {}
_preload_process = None
_preload_label = ""
_preload_status = ""
_tab_page = 0
_TABS_PER_PAGE = 12
_quit_review = None
_quit_keymap = None
_quit_menu = None
_reviewed_exit = False


def _project_path(path):
    # Keep the pathname selected in Blender. Resolving links can change both
    # the target of a native Save and the base for relative assets.
    return os.path.abspath(path) if path else ""


def _find(path, tab_id=""):
    if tab_id:
        return next((tab for tab in _tabs if tab.tab_id == tab_id), None)
    if _active is not None and _active.path == path:
        return _active
    return next((tab for tab in _tabs if tab.path == path and not tab.recovery_only), None)


@contextmanager
def _loading_tab(tab):
    global _load_target
    previous = _load_target
    _load_target = tab
    try:
        yield
    finally:
        _load_target = previous


def _file_stamp(path, *, follow_symlinks=True):
    try:
        if follow_symlinks:
            return _stat_stamp(os.stat(path))
        with _open_draft(path) as (_, opened):
            # Windows can report creation time for a path and change time
            # for its descriptor. Use the same API at every draft check.
            return _stat_stamp(opened)
    except OSError:
        return None


def _stat_stamp(info):
    if not stat.S_ISREG(info.st_mode) or not info.st_size:
        return None
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


@contextmanager
def _open_draft(path):
    entry = os.lstat(path)
    if not stat.S_ISREG(entry.st_mode):
        raise OSError("The project draft is not a regular file.")
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0)
    flags |= getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    descriptor = os.open(path, flags)
    with os.fdopen(descriptor, "rb") as original:
        opened = os.fstat(descriptor)
        if not stat.S_ISREG(opened.st_mode) or not os.path.samestat(entry, opened):
            raise OSError("The project draft changed before it could be copied.")
        yield original, opened


def _draft_root():
    path = bpy.utils.user_resource("CONFIG", path="project_tabs/drafts", create=True)
    if not path or not os.path.isdir(path):
        raise OSError("Could not create the Project Tabs draft folder.")
    return path


def _native_path_fits(path):
    max_length = bpy.ops.wm.open_mainfile.get_rna_type().properties["filepath"].length_max
    return not max_length or len(os.fsencode(path)) < max_length


def _check_original(tab):
    if tab.path and (tab.file_stamp is None or _file_stamp(tab.path) != tab.file_stamp):
        raise OSError(
            "The original project changed on disk. Use Save As to keep its edits at a new path."
        )


def _check_untitled(*, active=False):
    if bpy.context.preferences.app_template:
        raise OSError("Untitled drafts require Blender's default application template. Save the project first.")
    if active:
        library_paths = (lib.filepath for lib in bpy.data.libraries if lib.parent is None and not lib.packed_file)
        external_paths = bpy.utils.blend_paths(absolute=False, packed=False, local=True)
        if any(path.startswith("//") for path in chain(library_paths, external_paths)):
            raise OSError("Save this Untitled project first to anchor its relative external file paths.")


def _untitled_autoexec_enabled():
    override = bpy.app.autoexec_override
    return bpy.context.preferences.filepaths.use_scripts_auto_execute if override is None else override


def _verify_untitled_scripts(path, stamp):
    # read_homefile preserves the blank save target but cannot take
    # use_scripts=False. Inspect the actual file in a separate Blender so
    # even save-time changes made by other add-ons are included in the check.
    checker = os.path.join(os.path.dirname(__file__), "_untitled.py")
    try:
        result = subprocess.run(
            [bpy.app.binary_path, "--background", "--factory-startup", "--disable-autoexec",
             "-t", "1", "--python-exit-code", "37", "--python", checker, "--", path],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30, check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if result.returncode == 0 and stamp is not None and _file_stamp(path, follow_symlinks=False) == stamp:
            return
    except (OSError, subprocess.TimeoutExpired):
        pass
    raise OSError(
        "Could not verify the Untitled draft for Auto Run. Save As before switching, or use "
        "Open Draft Folder and open the working copy with Trusted Source off."
    )


def _native_autosave_path():
    # Blender 5.2 writes auto-saves next to its per-process temporary directory.
    # A normal Save Copy lacks the recovery metadata for the original filepath.
    session = os.path.normpath(bpy.app.tempdir)
    if not re.fullmatch(r"blender_.{6}", os.path.basename(session)) or not os.path.isdir(session):
        raise OSError("Could not verify Blender's temporary directory.")
    name = os.fsencode(os.path.basename(bpy.data.filepath))
    stem = os.fsdecode(name[:-6] if len(name) >= 6 else name)
    source = os.path.join(os.path.dirname(session), f"{stem}_{abs(os.getpid())}_autosave.blend")
    if not _native_path_fits(source + "@"):
        raise OSError("Blender's autosave filename is too long.")
    return source


def _native_autosave_belongs_to(source, origins):
    # The native autosave timer can replace our previous temp file. Ask
    # Blender in an isolated process to verify its embedded recovery path
    # before accepting it as an earlier autosave for an open project.
    check = (
        "import bpy, json, os, sys; source = sys.argv[sys.argv.index('--') + 1]; "
        "assert 'FINISHED' in bpy.ops.wm.recover_auto_save(filepath=source, use_scripts=False); "
        "assert os.path.abspath(bpy.data.filepath) in json.load(sys.stdin)"
    )
    try:
        result = subprocess.run(
            [bpy.app.binary_path, "--background", "--factory-startup", "--disable-autoexec",
             "-t", "1", "--python-exit-code", "37", "--python-expr", check, "--", source],
            input=json.dumps(origins).encode("ascii"),
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15, check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return result.returncode == 0


def _copy_draft_bytes(source, destination, stamp, *, sync=False):
    with _open_draft(source) as (original, opened):
        if stamp is None or _stat_stamp(opened) != stamp:
            raise OSError("The project draft changed before it could be copied.")
        with open(destination, "wb") as target:
            shutil.copyfileobj(original, target, length=1024 * 1024)
            target.flush()
            if sync:
                os.fsync(target.fileno())
            if os.fstat(target.fileno()).st_size != stamp[2]:
                raise OSError("Could not verify the copied project draft.")
        if _stat_stamp(os.fstat(original.fileno())) != stamp:
            raise OSError("The project draft changed while it was being copied.")
    if _file_stamp(source, follow_symlinks=False) != stamp:
        raise OSError("The project draft changed while it was being copied.")


def _sync_directory(path):
    if hasattr(os, "O_DIRECTORY"):
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
        try:
            try:
                os.fsync(fd)
            except OSError as error:
                if error.errno not in {errno.EINVAL, errno.ENOTSUP}:
                    raise
        finally:
            os.close(fd)


def _remove_reservation(path, reserved):
    try:
        if os.path.samestat(reserved, os.lstat(path)):
            os.unlink(path)
    except FileNotFoundError:
        pass


def _publish_draft(pending, prefix):
    fd, draft = tempfile.mkstemp(prefix=prefix, suffix="_autosave.blend", dir=_draft_directory)
    try:
        reserved = os.fstat(fd)
    finally:
        os.close(fd)
    try:
        if not _native_path_fits(draft):
            raise OSError("The recovery path is too long for Blender.")
        os.replace(pending, draft)
        _sync_directory(_draft_directory)
        signature = _file_stamp(draft, follow_symlinks=False)
        if signature is None:
            raise OSError("Could not verify the archived project draft.")
        return draft, signature
    finally:
        _remove_reservation(draft, reserved)


def _archive_autosave(source, stamp, prefix):
    fd, pending = tempfile.mkstemp(prefix=prefix, suffix=".part", dir=_draft_directory)
    os.close(fd)
    try:
        _copy_draft_bytes(source, pending, stamp, sync=True)
        return _publish_draft(pending, prefix)
    finally:
        if os.path.exists(pending):
            os.unlink(pending)


def _reserve_autosave(source, tab, prefix):
    # Even the native temp directory can be a project directory. Never let
    # Blender replace an open project's file, a link, or a foreign file here.
    old = _file_stamp(source, follow_symlinks=False)
    if os.path.lexists(source):
        for other in _tabs:
            if not other.path:
                continue
            try:
                same_file = os.path.samefile(source, other.path)
            except OSError:
                continue
            if same_file:
                raise OSError("Blender's autosave path is also an open project. Its file was left intact.")
        if old is None or old != _native_autosaves.get(source):
            # Blender's filename has no directory component from the
            # project path. Two open projects can share this autosave slot.
            name = os.path.basename(tab.path).casefold()
            origins = [other.path for other in _tabs if os.path.basename(other.path).casefold() == name]
            if old is None or not _native_autosave_belongs_to(source, origins):
                raise OSError(
                    "Blender's autosave path is already occupied. Choose a separate Blender "
                    "Temporary Files folder to continue."
                )
            _archive_autosave(source, old, prefix + "earlier-")
    stage = source + "@"
    reservation = os.open(stage, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    try:
        reserved = os.fstat(reservation)
    finally:
        os.close(reservation)
    return old, stage, reserved


def _snapshot_active(*, dirty=None):
    global _draft_directory

    tab = _active
    _check_original(tab)
    if not tab.path:
        _check_untitled(active=True)
    data_blocks = bpy.data.user_map()
    verify_scripts = not tab.path and _untitled_autoexec_enabled()
    if verify_scripts and contains_script_sources(data_blocks):
        raise OSError("Save this Untitled project first. Its scripts, drivers, or linked data require an explicit trust choice.")
    if not _draft_directory:
        root = _draft_root()
        _draft_directory = tempfile.mkdtemp(prefix="session-", dir=root)
        _sync_directory(root)

    prefix = ("".join(c if c.isalnum() else "_" for c in tab.file_label[:24]) or "project") + "-"
    orphans = []
    try:
        # A normal .blend write drops zero-user IDs. Retain local orphaned
        # datablocks in the draft and remove just the temporary flags on load.
        for data in data_blocks:
            if (data.users == 0 and data.library is None and data.is_editable
                    and not data.is_embedded_data and not data.is_runtime_data):
                data.use_fake_user = True
                orphans.append(data)
        retained = frozenset((data.bl_rna.identifier, data.name) for data in orphans)
        if tab.path:
            draft, signature = _write_native_autosave(tab, prefix)
        else:
            draft, signature = _write_untitled_copy(prefix)
    finally:
        for data in orphans:
            data.use_fake_user = False

    _check_original(tab)
    if verify_scripts:
        _verify_untitled_scripts(draft, signature)
    _clear_draft(tab)
    tab.draft_path, tab.draft_stamp = draft, signature
    tab.draft_dirty = _project_has_edits() if dirty is None else dirty
    tab.draft_orphans = retained
    tab.draft_script_safe = verify_scripts


def _write_native_autosave(tab, prefix):
    source = _native_autosave_path()
    old, stage, reserved = _reserve_autosave(source, tab, prefix)
    try:
        if _file_stamp(source, follow_symlinks=False) != old or (old is None and os.path.lexists(source)):
            raise OSError("Blender's autosave path changed before the draft could be written.")
        if "FINISHED" not in bpy.ops.wm.save_auto_save():
            raise OSError("Blender could not write its autosave.")
    finally:
        _remove_reservation(stage, reserved)
    written = _file_stamp(source, follow_symlinks=False)
    if written is None or written == old:
        raise OSError("Blender did not write a fresh autosave.")
    _native_autosaves[source] = written
    return _archive_autosave(source, written, prefix)


def _write_untitled_copy(prefix):
    # A native autosave of Untitled lacks a recovery path. A private copy
    # loaded as startup data has the same scene and retains the blank path.
    with tempfile.TemporaryDirectory(prefix="write-", dir=_draft_directory, ignore_cleanup_errors=True) as directory:
        source = os.path.join(directory, "Draft.blend")
        if not _native_path_fits(source + "@"):
            raise OSError("The recovery path is too long for Blender.")
        result = bpy.ops.wm.save_as_mainfile(
            "EXEC_DEFAULT", filepath=source, copy=True, relative_remap=False, compress=True,
        )
        stamp = _file_stamp(source, follow_symlinks=False)
        if "FINISHED" not in result or not stamp or bpy.data.filepath:
            raise OSError("Blender could not write an Untitled draft safely.")
        with open(source, "r+b") as stream:
            os.fsync(stream.fileno())
        if _file_stamp(source, follow_symlinks=False) != stamp:
            raise OSError("Blender's Untitled draft changed while it was being archived.")
        return _publish_draft(source, prefix)


def _clear_draft(tab, *, preserve=False):
    if tab.draft_path and not preserve:
        if _file_stamp(tab.draft_path, follow_symlinks=False) == tab.draft_stamp:
            try:
                os.unlink(tab.draft_path)
            except OSError:
                # A leftover recovery file is safe to keep.
                pass
    tab.draft_path = ""
    tab.draft_stamp = None
    tab.draft_dirty = False
    tab.draft_orphans = frozenset()
    tab.draft_script_safe = False


def _recovery_instructions(tab):
    folder, filename = os.path.split(tab.draft_path)
    archive = os.path.join(os.path.basename(folder), filename)
    return (f"Another tab replaced this project's file with Save As. Use Open Draft Folder to find "
            f"{archive}. Recover the draft, then use Save As to write it to a new path.")


def _check_draft(tab):
    if tab.recovery_only:
        raise OSError(_recovery_instructions(tab))
    try:
        _check_original(tab)
    except OSError as error:
        raise OSError(
            "The original project changed on disk. Use Open Draft Folder to recover "
            "its draft, then Save As to a new path."
        ) from error
    if tab.draft_stamp is None or _file_stamp(tab.draft_path, follow_symlinks=False) != tab.draft_stamp:
        raise OSError("The project draft is missing or changed. The current tab remains open.")


def _restore_draft(tab):
    _check_draft(tab)
    if not tab.path:
        _check_untitled()
    preferences = bpy.context.preferences
    files = preferences.filepaths
    old_load_ui = files.use_load_ui
    old_preferences_dirty = preferences.is_dirty
    # Read a verified private copy. Blender's load_pre handlers run after
    # this check and may move or replace the retained recovery file.
    with tempfile.TemporaryDirectory(prefix="read-", dir=_draft_directory, ignore_cleanup_errors=True) as directory:
        draft = os.path.join(directory, "Draft.blend")
        if not _native_path_fits(draft):
            raise OSError("The recovery path is too long for Blender.")
        _copy_draft_bytes(tab.draft_path, draft, tab.draft_stamp)
        _check_original(tab)
        if not tab.path and _untitled_autoexec_enabled() and not tab.draft_script_safe:
            _verify_untitled_scripts(draft, _file_stamp(draft, follow_symlinks=False))
        try:
            files.use_load_ui = True
            preferences.is_dirty = old_preferences_dirty
            if tab.path:
                result = bpy.ops.wm.recover_auto_save("EXEC_DEFAULT", filepath=draft, use_scripts=False)
            else:
                # Recover Auto Save adopts the draft pathname when the
                # original filepath was empty. Startup loads keep it empty.
                result = bpy.ops.wm.read_homefile("EXEC_DEFAULT", filepath=draft, load_ui=True)
        finally:
            preferences_dirty = preferences.is_dirty
            files.use_load_ui = old_load_ui
            preferences.is_dirty = preferences_dirty
    if "FINISHED" in result and _project_path(bpy.data.filepath) != tab.path:
        raise RuntimeError("Blender did not restore the original save path. Use Save As to choose a destination.")
    if "FINISHED" in result and tab.draft_orphans:
        for data in bpy.data.user_map():
            if data.library is None and (data.bl_rna.identifier, data.name) in tab.draft_orphans:
                data.use_fake_user = False
    return result


def _redraw_topbar():
    manager = bpy.context.window_manager
    if manager is not None and hasattr(manager, "project_tabs_drag_grips"):
        _sync_tab_drag_grips(manager)
    area = getattr(bpy.context, "area", None)
    if area and area.type == "TOPBAR":
        area.tag_redraw()


def _remember_preload_assets():
    tab = _active
    if tab is None or not tab.path:
        return

    # Blender stores library paths relative to the current project, including
    # indirect libraries. Image paths are relative to their owning library.
    libraries = (
        bpy.path.abspath(library.filepath)
        for library in islice(bpy.data.libraries, 128)
        if library.filepath and library.packed_file is None
    )
    textures = (
        bpy.path.abspath(image.filepath, library=image.library)
        for image in islice(bpy.data.images, 256)
        if image.source == "FILE" and image.filepath and image.packed_file is None
    )
    paths = {}
    for path in chain(libraries, textures):
        if not os.path.isabs(path) or len(os.fsencode(path)) > 1024:
            continue
        path = _project_path(path)
        if path != tab.path:
            paths[path] = None
        if len(paths) == 24:
            break
    tab.preload_assets = tuple(paths)


def _schedule_preload_assets():
    if not bpy.app.background and not bpy.app.timers.is_registered(_remember_preload_assets):
        bpy.app.timers.register(_remember_preload_assets, first_interval=0.25)


def _poll_preload():
    global _preload_process, _preload_status
    if _preload_process is None:
        return None
    result = _preload_process.poll()
    if result is None:
        return 0.25
    _preload_process = None
    if _preload_label:
        action = "Preloaded" if result == 0 else "Could not preload"
        _preload_status = f"{action} {_preload_label}"
        _redraw_topbar()
    return None


@persistent
def _stop_preload(_filepath=None):
    global _preload_label, _preload_status
    _preload_label = ""
    _preload_status = ""
    if _preload_process is not None and _preload_process.poll() is None:
        try:
            _preload_process.terminate()
        except OSError:
            pass


@persistent
def _stop_preload_before_save(_filepath):
    _stop_preload()
    if sys.platform == "win32" and _preload_process is not None:
        # Give Windows a chance to release file handles before Blender
        # replaces its save destination. Switches never wait on the reader.
        try:
            _preload_process.wait(timeout=0.25)
        except (OSError, subprocess.TimeoutExpired):
            pass


@persistent
def _load_post(filepath):
    global _active, _recovered, _history_changed, _load_generation, _catalog_pending, _tab_page, _quit_review

    if _load_target is None:
        _quit_review = None

    path = _project_path(bpy.data.filepath)
    target = _load_target if _load_target is not None and _load_target.path == path else None
    resumed = target is not None and bool(target.draft_path)
    _recovered = target.draft_dirty if resumed else bool(path and filepath and _project_path(filepath) != path)
    _history_changed = False
    _catalog_pending = False
    _load_generation += 1
    if _active is not None and _active is not target and not (_active.path or _active.draft_path):
        _tabs.remove(_active)
        _active = None
    tab = target or (_find(path) if path else None) or Project(path)
    if tab not in _tabs:
        _tabs.append(tab)
    if not resumed:
        if not _recovered:
            # Native Open/Revert explicitly requests the on-disk version.
            # Keep any displaced working copy for separate recovery.
            _clear_draft(tab, preserve=True)
        tab.file_stamp = _file_stamp(path)
    _active = tab
    _tab_page = _tabs.index(tab) // _TABS_PER_PAGE
    if _recovered and not bpy.app.background:
        _schedule_restored_dirty(_load_generation)
    _schedule_preload_assets()
    _redraw_topbar()


def _schedule_restored_dirty(generation):
    def mark_dirty():
        if generation != _load_generation or not _recovered or bpy.data.is_dirty:
            return None
        windows = bpy.context.window_manager.windows
        if windows:
            with bpy.context.temp_override(window=windows[0]):
                if bpy.ops.ed.undo_push.poll():
                    bpy.ops.ed.undo_push(message="Resume Project Tab")
        return None

    # Blender can reset the native dirty flag on its post-load UI update.
    bpy.app.timers.register(mark_dirty, first_interval=0.1)


@persistent
def _save_post(filepath):
    global _active, _recovered, _history_changed, _tab_page

    # Save Copy leaves this native path unchanged. Save As updates it.
    path = _project_path(bpy.data.filepath)
    if not path or _project_path(filepath) != path:
        return
    _recovered = False
    _history_changed = False
    _schedule_preload_assets()
    if _active is None:
        return
    _clear_draft(_active)

    tab = _find(path)
    if tab is not None and tab is not _active:
        if tab.draft_dirty:
            # The native Save As has already replaced the original. Keep
            # the displaced draft visible without reusing its save target.
            tab.recovery_only = True
        else:
            _clear_draft(tab, preserve=True)
            tab.nickname = _active.nickname or tab.nickname
            _tabs.remove(_active)
            _active = tab
    _active.path = path
    _active.file_stamp = _file_stamp(path)
    _tab_page = _tabs.index(_active) // _TABS_PER_PAGE
    _redraw_topbar()


def _initialize():
    if _active is None:
        _load_post("")


@persistent
def _mark_history_changed(_scene):
    # Blender can keep a clean file flag after undoing or redoing saved edits.
    global _history_changed
    _history_changed = True


def _project_has_edits():
    return _recovered or _history_changed or bpy.data.is_dirty


def _images_have_edits():
    return any(image.is_dirty for image in bpy.data.images)


def _draw_asset_browser(_header, context):
    global _catalog_pending
    if context.area.ui_type == "ASSETS" and bpy.ops.asset.catalog_new.poll():
        _catalog_pending = bpy.ops.asset.catalogs_save.poll()


def _catalogs_need_attention(context):
    for window in context.window_manager.windows:
        for area in window.screen.areas:
            if area.type == "FILE_BROWSER" and area.ui_type == "ASSETS":
                with context.temp_override(window=window, area=area):
                    if bpy.data.filepath and bpy.ops.asset.catalog_new.poll():
                        return bpy.ops.asset.catalogs_save.poll()
    # Catalog edits survive an editor type change. The native poll needs a
    # visible Local Asset Browser, so a hidden browser cannot certify clean.
    return _catalog_pending or any(
        space.type == "FILE_BROWSER" and space.browse_mode == "ASSETS"
        for window in context.window_manager.windows
        for area in window.screen.areas
        for space in area.spaces
    )


def _can_change(context):
    return context.window is not None and not context.window_manager.is_interface_locked


def _load(path, mode):
    if path:
        return bpy.ops.wm.open_mainfile(
            mode, filepath=path, display_file_selector=False, load_ui=True, use_scripts=False
        )
    return bpy.ops.wm.read_homefile(mode)


def _load_tab(tab):
    with _loading_tab(tab):
        if tab.draft_path:
            result = _restore_draft(tab)
        else:
            result = _load(tab.path, "EXEC_DEFAULT")
    if "FINISHED" in result and _active is not tab:
        raise RuntimeError("Blender loaded a different project than expected. Check the active project before saving.")
    return result


def _load_with_save_prompt(context, path):
    preferences = context.preferences
    view = preferences.view
    if view.use_save_prompt:
        return _load(path, "INVOKE_DEFAULT")

    # Blender's native prompt can detect pending asset catalogs that are
    # absent from bpy.data.is_dirty. It only checks this preference on invoke.
    was_dirty = preferences.is_dirty
    restored = False

    def restore(_filepath=None):
        nonlocal restored
        if restored:
            return
        dirty = preferences.is_dirty
        view.use_save_prompt = False
        preferences.is_dirty = dirty
        restored = True

    # Restore before other load handlers run on an immediate load. A prompt
    # returns before file loading starts, so finally handles that case.
    load_pre = bpy.app.handlers.load_pre
    load_pre.insert(0, restore)
    try:
        view.use_save_prompt = True
        preferences.is_dirty = was_dirty
        return _load(path, "INVOKE_DEFAULT")
    finally:
        if restore in load_pre:
            load_pre.remove(restore)
        restore()


def _validate_path(operator, path):
    if not _native_path_fits(path):
        operator.report({"ERROR"}, "This project path is too long for Blender to open safely.")
        return False
    if not path.lower().endswith(".blend") or not os.path.isfile(path):
        operator.report({"ERROR"}, f"Blender project not found: {path}")
        return False
    return True


class _DiscardConfirmation:
    discard_confirmed: BoolProperty(options={"HIDDEN", "SKIP_SAVE"})

    def _confirm_discard(self, context, title, action, lines):
        self.discard_confirmed = True
        self._discard_source = (_load_generation, bpy.data.filepath)
        self._discard_lines = lines
        return context.window_manager.invoke_props_dialog(
            self, width=440, title=title, confirm_text=action, cancel_default=True
        )

    def _discard_matches_project(self):
        source = getattr(self, "_discard_source", None)
        if source is not None and source != (_load_generation, bpy.data.filepath):
            self.report({"WARNING"}, "The active project changed. Retry the tab action.")
            return False
        return True

    def draw(self, _context):
        for line in getattr(self, "_discard_lines", ()):
            self.layout.label(text=line)


class _ProjectTransition(_DiscardConfirmation):
    @classmethod
    def poll(cls, context):
        return _can_change(context)

    def _run(self, context, tab, event=None):
        use_save_prompt = context.preferences.view.use_save_prompt
        if event is not None:
            self.discard_confirmed = False
        if _active is None:
            self.report({"WARNING"}, "Project Tabs is still starting. Try the tab again.")
            return {"CANCELLED"}
        if _catalogs_need_attention(context):
            self.report({"WARNING"}, "Check or save catalog edits in a visible Local Asset Browser before switching.")
            return {"CANCELLED"}
        can_suspend = bpy.app.version >= (5, 2, 0)
        if can_suspend and context.mode != "OBJECT":
            self.report({"WARNING"}, "Return to Object Mode before switching project tabs.")
            return {"CANCELLED"}
        dirty = _project_has_edits()
        images_dirty = _images_have_edits()
        if can_suspend and images_dirty:
            self.report({"WARNING"}, "Save or pack edited images before switching project tabs.")
            return {"CANCELLED"}
        if self.discard_confirmed:
            if not self._discard_matches_project():
                return {"CANCELLED"}
        elif not can_suspend:
            lines = ()
            if images_dirty:
                # Blender's native switch can continue after an image save
                # fails. Require an explicit discard or a separate image save.
                lines = (
                    "This project has unsaved image edits.",
                    "Cancel, save or pack the edited images, then save the project.",
                )
            elif _recovered:
                lines = ("This project has recovered changes. Cancel to save them first.",)
            elif _history_changed and not bpy.data.is_dirty:
                lines = ("Undo or Redo may have changed the project. Cancel to save first.",)
            elif not use_save_prompt and _project_has_edits():
                lines = ("This project has unsaved changes. Cancel to save them first.",)
            if lines:
                if event is None:
                    self.report({"WARNING"}, lines[0])
                    return {"CANCELLED"}
                return self._confirm_discard(
                    context, "Leave Project Without Saving?", "Discard and Continue", lines
                )
        source = _active
        generation = _load_generation
        try:
            if tab.draft_path:
                _check_draft(tab)
            if can_suspend:
                # A native notifier or a direct Python edit can leave Blender's
                # dirty flag clear even when the live file differs from disk.
                _stop_preload_before_save(None)
                _snapshot_active(dirty=dirty)
                result = _load_tab(tab)
            elif self.discard_confirmed:
                result = _load_tab(tab)
            else:
                result = _load_with_save_prompt(context, tab.path)
        except (OSError, RuntimeError) as error:
            self.report({"ERROR"}, str(error))
            return {"CANCELLED"}
        if "CANCELLED" in result:
            return {"CANCELLED"}
        if can_suspend and dirty and generation != _load_generation:
            self.report({"INFO"}, f"Unsaved changes kept in {source.label}. Save the tab when ready.")
        # Blender owns any native Save/Discard/Cancel popup and its continuation.
        return {"FINISHED"}


class PROJECT_TABS_OT_switch(_ProjectTransition, Operator):
    bl_idname = "project_tabs.switch"
    bl_label = "Switch Project Tab"
    bl_description = "Switch to this project's working state"
    bl_options = {"INTERNAL"}

    filepath: StringProperty(subtype="FILE_PATH", options={"HIDDEN", "SKIP_SAVE"})
    tab_id: StringProperty(options={"HIDDEN", "SKIP_SAVE"})

    @classmethod
    def description(cls, _context, properties):
        tab = _find(properties.filepath, properties.tab_id)
        path = properties.filepath or "Untitled project"
        if tab is not None and tab.recovery_only:
            return f"{path}\n{_recovery_instructions(tab)}"
        if tab is not None and (tab.draft_dirty or (tab is _active and _project_has_edits())):
            return f"{path}\nUnsaved changes. Use Save to write them to your project."
        return path

    def invoke(self, context, event):
        return self._switch(context, event)

    def execute(self, context):
        return self._switch(context)

    def _switch(self, context, event=None):
        path = _project_path(self.filepath)
        tab = _find(path, self.tab_id)
        if tab is not None and tab is _active:
            return {"FINISHED"}
        if self.tab_id and tab is None:
            return {"CANCELLED"}
        tab = tab or Project(path)
        if not tab.draft_path and not _validate_path(self, tab.path):
            return {"CANCELLED"}
        return self._run(context, tab, event)


class PROJECT_TABS_OT_open(Operator):
    bl_idname = "project_tabs.open"
    bl_label = "Open Project in a Tab"
    bl_description = "Choose a .blend file to open in the project tab strip"

    filepath: StringProperty(subtype="FILE_PATH", options={"SKIP_SAVE"})
    directory: StringProperty(subtype="DIR_PATH", options={"HIDDEN", "SKIP_SAVE"})
    filename: StringProperty(subtype="FILE_NAME", options={"HIDDEN", "SKIP_SAVE"})
    filter_glob: StringProperty(default="*.blend", options={"HIDDEN", "SKIP_SAVE"})
    filter_blender: BoolProperty(default=True, options={"HIDDEN", "SKIP_SAVE"})

    @classmethod
    def poll(cls, context):
        return _can_change(context)

    def invoke(self, context, _event):
        if self.filepath or (self.directory and self.filename):
            return self.execute(context)
        if bpy.data.filepath:
            self.filepath = os.path.dirname(bpy.data.filepath) + os.sep
        context.window_manager.fileselect_add(self)
        return {"RUNNING_MODAL"}

    def execute(self, _context):
        path = self.filepath
        if self.directory and self.filename:
            # The file picker can truncate its combined filepath. The
            # separate fields let the switch operator validate the full path.
            path = os.path.join(self.directory, self.filename)
        if not path:
            return {"CANCELLED"}
        try:
            return bpy.ops.project_tabs.switch("INVOKE_DEFAULT", filepath=path)
        except RuntimeError as error:
            self.report({"ERROR"}, str(error))
            return {"CANCELLED"}


class PROJECT_TABS_OT_new(_ProjectTransition, Operator):
    bl_idname = "project_tabs.new"
    bl_label = "New Project Tab"
    bl_description = "Start a new project using Blender's startup file"

    def invoke(self, context, event):
        return self._run(context, Project(""), event)

    def execute(self, context):
        return self._run(context, Project(""))


class PROJECT_TABS_OT_close(_DiscardConfirmation, Operator):
    bl_idname = "project_tabs.close"
    bl_label = "Close Project Tab"
    bl_description = "Close this project's tab"
    bl_options = {"INTERNAL"}

    filepath: StringProperty(subtype="FILE_PATH", options={"HIDDEN", "SKIP_SAVE"})
    tab_id: StringProperty(options={"HIDDEN", "SKIP_SAVE"})

    @classmethod
    def poll(cls, context):
        return _can_change(context)

    def invoke(self, context, event):
        self.discard_confirmed = False
        tab = _find(_project_path(self.filepath), self.tab_id)
        if tab is not None and tab is _active:
            dirty = _project_has_edits() or _images_have_edits() or _catalogs_need_attention(context)
            if dirty and bpy.app.version >= (5, 2, 0):
                try:
                    _check_quit_context(context)
                except RuntimeError as error:
                    self.report({"WARNING"}, str(error))
                    return {"CANCELLED"}
                return self._confirm_discard(
                    context, "Close Tab and Keep Draft?", "Keep Draft and Close",
                    ("Its unsaved working copy stays in the draft folder.",),
                )
            return self._confirm_discard(
                context,
                "Close Project Without Saving?" if dirty else "Close Project Tab?",
                "Discard and Close" if dirty else "Close Tab",
                ("Save project, image, and asset catalog changes before closing.",),
            )
        if tab is not None and tab.draft_dirty:
            return self._confirm_discard(
                context, "Close Suspended Tab?", "Close Tab",
                ("Its unsaved working copy stays in the draft folder.",),
            )
        return self.execute(context)

    def execute(self, context):
        tab = _find(_project_path(self.filepath), self.tab_id)
        if tab is None:
            return {"CANCELLED"}
        if self.discard_confirmed and not self._discard_matches_project():
            return {"CANCELLED"}
        if tab is not _active:
            if tab.draft_dirty and not self.discard_confirmed:
                self.report({"WARNING"}, "Confirm closing the unsaved tab, or switch back and save it first.")
                return {"CANCELLED"}
            _tabs.remove(tab)
            _redraw_topbar()
            return {"FINISHED"}
        if _project_has_edits() or _images_have_edits() or _catalogs_need_attention(context):
            if not self.discard_confirmed:
                self.report({"WARNING"}, "Confirm closing the unsaved tab or save the current project first.")
                return {"CANCELLED"}
            if bpy.app.version >= (5, 2, 0):
                try:
                    _quit_checkpoint(context)
                except (OSError, RuntimeError) as error:
                    self.report({"ERROR"}, str(error))
                    return {"CANCELLED"}

        index = _tabs.index(tab)
        neighbors = _tabs[index + 1:] + list(reversed(_tabs[:index]))
        skipped = 0
        for neighbor in [*neighbors, Project("")]:
            if neighbor.path and not neighbor.draft_path and not os.path.isfile(neighbor.path):
                skipped += 1
                continue
            generation = _load_generation
            try:
                result = _load_tab(neighbor)
                if "FINISHED" in result:
                    break
            except (OSError, RuntimeError) as error:
                if generation != _load_generation or neighbor not in _tabs and not neighbor.path:
                    self.report({"ERROR"}, str(error))
                    return {"CANCELLED"}
            if generation != _load_generation:
                return {"CANCELLED"}
            skipped += 1
        else:
            return {"CANCELLED"}

        if tab in _tabs and tab is not _active:
            _tabs.remove(tab)
        if skipped:
            self.report({"WARNING"}, "Skipped unavailable project tabs while closing.")
        _redraw_topbar()
        return {"FINISHED"}


class PROJECT_TABS_OT_nickname(Operator):
    bl_idname = "project_tabs.nickname"
    bl_label = "Nickname Tab"
    bl_description = "Set a display name for this project tab"
    bl_options = {"INTERNAL"}

    filepath: StringProperty(subtype="FILE_PATH", options={"HIDDEN", "SKIP_SAVE"})
    tab_id: StringProperty(options={"HIDDEN", "SKIP_SAVE"})
    nickname: StringProperty(name="Nickname", maxlen=80, options={"SKIP_SAVE"})

    @classmethod
    def poll(cls, context):
        return _can_change(context)

    def invoke(self, context, _event):
        tab = _find(_project_path(self.filepath), self.tab_id)
        if tab is None:
            return {"CANCELLED"}
        self._tab = tab
        self.nickname = tab.nickname
        return context.window_manager.invoke_props_dialog(self)

    def draw(self, _context):
        field = self.layout.row()
        field.activate_init = True
        field.prop(self, "nickname")
        self.layout.label(text="Leave blank to use the file name.")

    def execute(self, _context):
        tab = getattr(self, "_tab", None)
        if tab is None:
            tab = _find(_project_path(self.filepath), self.tab_id)
        if tab is None or tab not in _tabs:
            return {"CANCELLED"}
        tab.nickname = self.nickname.strip()
        _redraw_topbar()
        return {"FINISHED"}


class PROJECT_TABS_OT_preload(Operator):
    bl_idname = "project_tabs.preload"
    bl_label = "Preload Tab Files"
    bl_description = "Read ahead up to 512 MiB of the project, linked libraries, and textures"
    bl_options = {"INTERNAL"}

    filepath: StringProperty(subtype="FILE_PATH", options={"HIDDEN", "SKIP_SAVE"})
    cancel: BoolProperty(options={"HIDDEN", "SKIP_SAVE"})

    @classmethod
    def poll(cls, context):
        return _can_change(context)

    def execute(self, _context):
        global _preload_process, _preload_label, _preload_status
        if self.cancel:
            _stop_preload()
            return {"FINISHED"}
        tab = _find(_project_path(self.filepath))
        if tab is None or not tab.path or not _validate_path(self, tab.path):
            return {"CANCELLED"}

        _poll_preload()
        if _preload_process is not None:
            self.report({"INFO"}, "A tab preload is already running.")
            return {"CANCELLED"}

        python = sys.executable
        if not python or not os.path.basename(python).lower().startswith("python"):
            self.report({"WARNING"}, "Blender's standalone Python executable is unavailable.")
            return {"CANCELLED"}

        if tab is _active:
            _remember_preload_assets()
        worker = os.path.join(os.path.dirname(__file__), "_preload.py")
        path = tab.draft_path or tab.path
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        flags |= getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0)
        try:
            _preload_process = subprocess.Popen(
                [python, "-I", "-B", worker, path, *tab.preload_assets],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=flags,
            )
        except OSError as error:
            self.report({"WARNING"}, f"Could not start file read-ahead: {error}")
            return {"CANCELLED"}
        _preload_label = tab.label
        _preload_status = f"Preloading {_preload_label}…"
        if not bpy.app.timers.is_registered(_poll_preload):
            bpy.app.timers.register(_poll_preload, first_interval=0.25, persistent=True)
        self.report({"INFO"}, _preload_status)
        return {"FINISHED"}


class PROJECT_TABS_OT_draft_folder(Operator):
    bl_idname = "project_tabs.draft_folder"
    bl_label = "Open Draft Folder"
    bl_description = "Find suspended working copies for Blender File > Recover > Auto Save"
    bl_options = {"INTERNAL"}

    def execute(self, _context):
        try:
            return bpy.ops.wm.path_open(filepath=_draft_root())
        except (OSError, RuntimeError) as error:
            self.report({"ERROR"}, str(error))
            return {"CANCELLED"}


@dataclass
class _QuitReview:
    pending: list[Project]
    total: int
    source: tuple
    save_action: str = ""
    reviewed: set[Project] = field(default_factory=set)


def _quit_source():
    return _active, _load_generation, _project_path(bpy.data.filepath)


def _unsaved_tabs():
    pending = [tab for tab in _tabs if tab is not _active and tab.draft_dirty]
    if _active is not None and (
        _project_has_edits() or _images_have_edits() or _catalog_pending
    ):
        pending.insert(0, _active)
    return pending


def _check_quit_source(review):
    if review is not _quit_review or review.source != _quit_source():
        raise RuntimeError("The active project changed. Start Quit again to review the current tabs.")


def _check_quit_context(context):
    if context.mode != "OBJECT":
        raise RuntimeError("Return to Object Mode before checkpointing the current tab.")
    if _images_have_edits():
        raise RuntimeError("Save or pack edited images first.")
    if _catalogs_need_attention(context):
        raise RuntimeError("Check or save asset catalogs in the Local Asset Browser first.")


def _quit_checkpoint(context):
    _check_quit_context(context)
    _stop_preload_before_save(None)
    _snapshot_active(dirty=_project_has_edits() or _active.draft_dirty)


def _begin_quit_review(pending):
    global _quit_review
    _quit_review = _QuitReview(pending, len(pending), _quit_source())
    try:
        if "RUNNING_MODAL" not in bpy.ops.project_tabs.quit_step("INVOKE_DEFAULT"):
            raise RuntimeError("Blender could not display the quit review.")
    except RuntimeError:
        _quit_review = None
        raise


def _schedule_quit_review():
    if not bpy.app.timers.is_registered(_continue_quit_review):
        bpy.app.timers.register(_continue_quit_review, first_interval=0.1)


def _advance_quit_review(review):
    review.reviewed.add(review.pending.pop(0))
    review.source = _quit_source()
    review.save_action = ""
    _schedule_quit_review()


def _continue_quit_review():
    global _quit_review, _reviewed_exit
    review = _quit_review
    if review is None:
        return None
    context = bpy.context
    window = next((win for win in context.window_manager.windows if win.parent is None), None)
    if window is None:
        _quit_review = None
        return None
    areas = window.screen.areas
    area = next((item for item in areas if item.type == "VIEW_3D"), areas[0] if areas else None)
    region = next((item for item in area.regions if item.type == "WINDOW"), None) if area else None
    with context.temp_override(window=window, area=area, region=region):
        try:
            _check_quit_source(review)
            if not _can_change(context):
                raise RuntimeError("Blender is busy. Quit again after it finishes.")
            if review.save_action:
                tab = review.pending[0]
                if tab is not _active:
                    raise RuntimeError("The project selected for saving is no longer active.")
                _check_quit_context(context)
                if not tab.path or review.save_action == "SAVE_AS":
                    result = bpy.ops.project_tabs.quit_save_as("INVOKE_DEFAULT")
                    if "RUNNING_MODAL" not in result:
                        raise RuntimeError("Blender could not open Save As.")
                else:
                    _check_original(tab)
                    if os.path.lexists(tab.path + "@"):
                        raise OSError("Blender's temporary save path is occupied. Use Save As to keep your work.")
                    before = tab.file_stamp
                    result = bpy.ops.wm.save_mainfile("EXEC_DEFAULT", filepath=tab.path)
                    if "FINISHED" not in result or tab.file_stamp is None or tab.file_stamp == before:
                        raise RuntimeError("Blender did not confirm the save. Your quit review was paused.")
                    # A running timer must return an interval to run again.
                    _advance_quit_review(review)
                    return 0.1
            else:
                if not review.pending:
                    review.pending.extend(tab for tab in _unsaved_tabs() if tab not in review.reviewed)
                    review.total += len(review.pending)
                if not review.pending:
                    _check_quit_context(context)
                    if _project_has_edits():
                        # Another window or add-on can edit the active file while
                        # a review dialog is open. Retain its latest state.
                        _quit_checkpoint(context)
                    _quit_review = None
                    _reviewed_exit = "FINISHED" in bpy.ops.wm.quit_blender("EXEC_DEFAULT")
                    return None
                result = bpy.ops.project_tabs.quit_step("INVOKE_DEFAULT")
                if "RUNNING_MODAL" not in result:
                    raise RuntimeError("Blender could not display the quit review.")
        except (OSError, RuntimeError) as error:
            _quit_review = None
            message = str(error).strip()
            context.window_manager.popup_menu(
                lambda menu, _: menu.layout.label(text=message), title="Quit Paused", icon="ERROR"
            )
    return None


class PROJECT_TABS_OT_quit(Operator):
    bl_idname = "project_tabs.quit"
    bl_label = "Review Tabs and Quit"
    bl_description = "Review unsaved project tabs before quitting Blender"
    bl_options = {"INTERNAL"}

    @classmethod
    def poll(cls, context):
        return _can_change(context)

    def execute(self, context):
        if _quit_review is not None:
            self.report({"WARNING"}, "Finish or cancel the current quit review first.")
            return {"CANCELLED"}
        if bpy.app.version < (5, 2, 0) or _active is None:
            return bpy.ops.wm.quit_blender("INVOKE_DEFAULT")
        try:
            if _images_have_edits() or _catalogs_need_attention(context):
                _check_quit_context(context)
            pending = _unsaved_tabs()
            if not pending:
                return bpy.ops.wm.quit_blender("INVOKE_DEFAULT")
            _begin_quit_review(pending)
        except (OSError, RuntimeError, ValueError) as error:
            self.report({"ERROR"}, str(error))
            return {"CANCELLED"}
        return {"FINISHED"}


class PROJECT_TABS_OT_quit_step(Operator):
    bl_idname = "project_tabs.quit_step"
    bl_label = "Review Unsaved Tab"
    bl_options = {"INTERNAL"}

    action: EnumProperty(
        items=(
            ("SAVE", "Save", "Save the project to its current path, or name an Untitled project"),
            ("SAVE_AS", "Save As", "Save the project to a new .blend file"),
            ("KEEP", "Keep Draft", "Keep the local recovery draft without writing the project file"),
        ),
        options={"SKIP_SAVE"},
    )

    def invoke(self, context, _event):
        review = _quit_review
        if review is None or not review.pending:
            return {"CANCELLED"}
        self._review = review
        self._tab = review.pending[0]
        self.action = "SAVE"
        step = review.total - len(review.pending) + 1
        return context.window_manager.invoke_props_dialog(
            self, width=495, title=f"Unsaved Tab {step} of {review.total}",
            confirm_text="Continue", cancel_default=True,
        )

    def draw(self, _context):
        self.layout.label(text=self._tab.label, icon="FILE_BLEND", translate=False)
        self.layout.label(text=self._tab.path or "Untitled project", translate=False)
        self.layout.prop(self, "action", expand=True)

    def execute(self, context):
        global _quit_review
        review = getattr(self, "_review", None)
        if review is None or review is not _quit_review:
            return {"CANCELLED"}
        tab = self._tab
        try:
            _check_quit_source(review)
            if tab not in _tabs or review.pending[0] is not tab:
                raise RuntimeError("The tab list changed. Start Quit again to review it.")
            if self.action == "KEEP":
                if tab is _active:
                    _quit_checkpoint(context)
                elif tab.draft_stamp is None or _file_stamp(tab.draft_path, follow_symlinks=False) != tab.draft_stamp:
                    raise OSError("The draft is missing or changed. Use Open Draft Folder to check recovery files.")
                _advance_quit_review(review)
            else:
                if tab is not _active:
                    _check_draft(tab)
                    _quit_checkpoint(context)
                    if "FINISHED" not in _load_tab(tab):
                        raise RuntimeError("Blender could not restore the tab for saving.")
                    review.source = _quit_source()
                review.save_action = self.action
                _schedule_quit_review()
        except (OSError, RuntimeError) as error:
            _quit_review = None
            self.report({"ERROR"}, str(error))
            return {"CANCELLED"}
        return {"FINISHED"}

    def cancel(self, _context):
        global _quit_review
        if getattr(self, "_review", None) is _quit_review:
            _quit_review = None


class PROJECT_TABS_OT_quit_save_as(Operator):
    bl_idname = "project_tabs.quit_save_as"
    bl_label = "Save Tab As"
    bl_options = {"INTERNAL"}

    filepath: StringProperty(subtype="FILE_PATH", options={"SKIP_SAVE"})
    directory: StringProperty(subtype="DIR_PATH", options={"HIDDEN", "SKIP_SAVE"})
    filename: StringProperty(subtype="FILE_NAME", options={"HIDDEN", "SKIP_SAVE"})
    filter_glob: StringProperty(default="*.blend", options={"HIDDEN", "SKIP_SAVE"})
    filter_blender: BoolProperty(default=True, options={"HIDDEN", "SKIP_SAVE"})
    check_existing: BoolProperty(default=True, options={"HIDDEN", "SKIP_SAVE"})

    def invoke(self, context, _event):
        self._review = _quit_review
        if self._review is None or not self._review.save_action:
            return {"CANCELLED"}
        if _active.path:
            self.filepath = _active.path
        else:
            self.filename = "Untitled.blend"
        context.window_manager.fileselect_add(self)
        return {"RUNNING_MODAL"}

    def execute(self, context):
        global _quit_review
        review = getattr(self, "_review", None)
        if review is None or review is not _quit_review:
            return {"CANCELLED"}
        try:
            _check_quit_source(review)
            _check_quit_context(context)
            path = os.path.join(self.directory, self.filename) if self.directory and self.filename else self.filepath
            if not path:
                raise OSError("Choose a new .blend destination before continuing.")
            path = bpy.path.ensure_ext(_project_path(path), ".blend")
            if not _native_path_fits(path + "@") or os.path.lexists(path) or os.path.lexists(path + "@"):
                raise OSError("Choose a new .blend path that is available and fits Blender's path limit.")
            result = bpy.ops.wm.save_as_mainfile("EXEC_DEFAULT", filepath=path, relative_remap=True)
            if "FINISHED" not in result or _active.path != path or _active.file_stamp is None:
                raise RuntimeError("Blender did not confirm Save As. Your quit review was paused.")
            _advance_quit_review(review)
        except (OSError, RuntimeError) as error:
            _quit_review = None
            self.report({"ERROR"}, str(error))
            return {"CANCELLED"}
        return {"FINISHED"}

    def cancel(self, _context):
        global _quit_review
        if getattr(self, "_review", None) is _quit_review:
            _quit_review = None


@persistent
def _checkpoint_on_native_exit(is_user_exit):
    # Native window and OS quit requests bypass Python operators. The exit
    # callback cannot delay shutdown, but it can keep a fresh private copy.
    if not is_user_exit:
        return
    try:
        if not _reviewed_exit and _active is not None and _project_has_edits():
            _quit_checkpoint(bpy.context)
    except (OSError, RuntimeError) as error:
        print(f"Project Tabs could not checkpoint the active tab before native exit: {error}")


class _QuitMenuLayout:
    def __init__(self, layout):
        object.__setattr__(self, "_layout", layout)

    def __getattr__(self, name):
        return getattr(self._layout, name)

    def __setattr__(self, name, value):
        setattr(self._layout, name, value)

    def operator(self, operator, *args, **kwargs):
        if operator == "wm.quit_blender":
            operator = PROJECT_TABS_OT_quit.bl_idname
        return self._layout.operator(operator, *args, **kwargs)


def _register_quit_routes():
    global _quit_keymap, _quit_menu
    keyconfig = bpy.context.window_manager.keyconfigs.addon
    if keyconfig is not None:
        keymap = keyconfig.keymaps.new(name="Window", space_type="EMPTY")
        item = keymap.keymap_items.new(PROJECT_TABS_OT_quit.bl_idname, "Q", "PRESS", ctrl=True, head=True)
        _quit_keymap = keymap, item

    # Preserve Blender's current File menu and every third-party callback.
    callbacks = bpy.types.TOPBAR_MT_file._dyn_ui_initialize()
    for index, original in enumerate(callbacks):
        if getattr(original, "__qualname__", "") != "TOPBAR_MT_file.draw":
            continue

        def draw(menu, context):
            original(SimpleNamespace(layout=_QuitMenuLayout(menu.layout)), context)

        callbacks[index] = draw
        _quit_menu = callbacks, original, draw
        break


def _unregister_quit_routes():
    global _quit_keymap, _quit_menu, _quit_review, _reviewed_exit
    if _quit_keymap is not None:
        keymap, item = _quit_keymap
        keymap.keymap_items.remove(item)
        _quit_keymap = None
    if _quit_menu is not None:
        callbacks, original, draw = _quit_menu
        if draw in callbacks:
            callbacks[callbacks.index(draw)] = original
        _quit_menu = None
    if bpy.app.timers.is_registered(_continue_quit_review):
        bpy.app.timers.unregister(_continue_quit_review)
    _quit_review = None
    _reviewed_exit = False


def _draw_tab_context_menu(self, context):
    button = getattr(context, "button_operator", None)
    if button is None or button.bl_rna.identifier != "PROJECT_TABS_OT_switch":
        return
    tab = _find(button.filepath, button.tab_id)
    if tab is None:
        return
    row = self.layout.row()
    row.operator_context = "INVOKE_DEFAULT"
    if tab is not _active:
        row.operator(PROJECT_TABS_OT_close.bl_idname, text="Close Tab", icon="X").tab_id = tab.tab_id
        row = self.layout.row()
        row.operator_context = "INVOKE_DEFAULT"
    row.operator(
        PROJECT_TABS_OT_nickname.bl_idname, text="Nickname Tab…", icon="GREASEPENCIL"
    ).tab_id = tab.tab_id
    if tab.path and not tab.recovery_only:
        row = self.layout.row()
        row.operator(PROJECT_TABS_OT_preload.bl_idname, icon="IMPORT").filepath = tab.path
    self.layout.separator()


def _visible_tab_dirty(tab, active_dirty):
    return tab.draft_dirty or (tab is _active and active_dirty)


def _tab_button(layout, context, tab, label, active_dirty):
    dirty = _visible_tab_dirty(tab, active_dirty)
    button = layout.operator(
        PROJECT_TABS_OT_switch.bl_idname,
        text=f"{label} *" if dirty else label,
        depress=tab is _active,
        translate=False,
    )
    button.filepath = tab.path
    button.tab_id = tab.tab_id
    if len(_tabs) > 1:
        grip = context.window_manager.project_tabs_drag_grips.get(tab.tab_id)
        if grip is not None:
            position = layout.row(align=True)
            position.ui_units_x = 1.6 if len(_tabs) < 100 else 2.4
            position.prop(grip, "position", text="")


def _close_button(layout, tab):
    layout.operator(PROJECT_TABS_OT_close.bl_idname, text="", icon="X").tab_id = tab.tab_id


def _sync_tab_drag_grips(manager):
    # Keep a stable RNA property for each tab across UI redraws. The grip
    # stores its tab ID only. Position always comes from the current order.
    grips = manager.project_tabs_drag_grips
    current = {tab.tab_id for tab in _tabs}
    for index in range(len(grips) - 1, -1, -1):
        if grips[index].name not in current:
            grips.remove(index)
    for tab_id in current.difference(grip.name for grip in grips):
        grips.add().name = tab_id


def _get_tab_position(grip):
    return next((index for index, tab in enumerate(_tabs, 1) if tab.tab_id == grip.name), 1)


def _set_tab_position(grip, position):
    tab = _find("", grip.name)
    if tab is None or _quit_review is not None or not _can_change(bpy.context):
        return
    source = _tabs.index(tab)
    target = min(position, len(_tabs)) - 1
    if source != target:
        _tabs.insert(target, _tabs.pop(source))
        _redraw_topbar()


class PROJECT_TABS_PG_drag_grip(PropertyGroup):
    position: IntProperty(
        name="Tab Position",
        description="Hold and drag left or right to rearrange this tab, or type its new position",
        min=1,
        soft_max=1024,
        get=_get_tab_position,
        set=_set_tab_position,
        options={"SKIP_SAVE"},
    )


def _page_count():
    return max(1, (len(_tabs) + _TABS_PER_PAGE - 1) // _TABS_PER_PAGE)


def _get_tab_page(_wm):
    return min(_tab_page + 1, _page_count())


def _set_tab_page(_wm, value):
    global _tab_page
    _tab_page = min(value, _page_count()) - 1


def _tab_labels(tabs, limit=None):
    def shorten(text, width):
        return text[:width - 1] + "…" if width is not None and len(text) > width else text

    names = [shorten(tab.label, limit) for tab in tabs]
    counts = Counter(names)
    used = set(names)
    numbers = Counter()
    for tab, name in zip(tabs, names):
        if counts[name] > 1:
            while True:
                numbers[name] += 1
                suffix = f" ({numbers[name]})"
                width = limit - len(suffix) if limit is not None else None
                label = shorten(tab.label, width) + suffix
                if label not in used:
                    break
            used.add(label)
            yield tab, label
        else:
            yield tab, name


class TOPBAR_PT_project_tabs(Panel):
    bl_idname = "TOPBAR_PT_project_tabs"
    bl_label = "Project Tabs"
    bl_description = "Show all project tabs and create or open projects"
    bl_space_type = "TOPBAR"
    bl_region_type = "HEADER"
    bl_ui_units_x = 19

    def draw(self, context):
        layout = self.layout
        dirty = _project_has_edits()
        layout.operator_context = "INVOKE_DEFAULT"
        actions = layout.row(align=True)
        actions.operator(PROJECT_TABS_OT_open.bl_idname, text="Open Project", icon="FILE_FOLDER")
        actions.operator(PROJECT_TABS_OT_new.bl_idname, text="New Project", icon="ADD")
        layout.operator(PROJECT_TABS_OT_draft_folder.bl_idname, icon="RECOVER_LAST")
        if bpy.app.version >= (5, 2, 0):
            unsaved = sum(_visible_tab_dirty(tab, dirty) for tab in _tabs)
            if unsaved > 1:
                layout.label(text=f"{unsaved} unsaved project tabs", icon="INFO", translate=False)
            layout.operator(PROJECT_TABS_OT_quit.bl_idname, icon="QUIT")
        layout.separator()

        column = layout.column(align=True)
        start = (_get_tab_page(context.window_manager) - 1) * _TABS_PER_PAGE
        for tab, label in islice(_tab_labels(_tabs), start, start + _TABS_PER_PAGE):
            row = column.row(align=True)
            _tab_button(row, context, tab, label, dirty)
            _close_button(row, tab)
        if _page_count() > 1:
            pages = layout.row(align=True)
            pages.prop(context.window_manager, "project_tabs_page", text="Page")
            pages.label(text=f"of {_page_count()}", translate=False)
        if _preload_status:
            status = layout.row(align=True)
            status.label(text=_preload_status, translate=False)
            if _preload_process is not None:
                status.operator(PROJECT_TABS_OT_preload.bl_idname, text="", icon="X").cancel = True


def _draw_topbar(self, context):
    if context.region.alignment == "RIGHT" or _active is None:
        return

    layout = self.layout
    row = layout.row(align=True)
    row.operator_context = "INVOKE_DEFAULT"
    row.popover(panel=TOPBAR_PT_project_tabs.bl_idname, text="")
    row.operator(PROJECT_TABS_OT_open.bl_idname, text="", icon="ADD")

    # Keep the full list in the popover, even when the header is narrow.
    available_width = context.region.width / max(context.preferences.system.ui_scale, 0.1)
    count = min(len(_tabs), 4 if available_width >= 1450 else 3 if available_width >= 1000 else 2)
    index = _tabs.index(_active)
    start = max(0, min(index - count // 2, len(_tabs) - count))
    dirty = _project_has_edits()
    labels = list(_tab_labels(_tabs, limit=17))
    for tab, label in labels[start:start + count]:
        item = row.row(align=True)
        _tab_button(item, context, tab, label, dirty)
        if tab is _active:
            _close_button(item, tab)
    layout.separator()


_CLASSES = (
    PROJECT_TABS_PG_drag_grip,
    PROJECT_TABS_OT_switch,
    PROJECT_TABS_OT_open,
    PROJECT_TABS_OT_new,
    PROJECT_TABS_OT_close,
    PROJECT_TABS_OT_nickname,
    PROJECT_TABS_OT_preload,
    PROJECT_TABS_OT_draft_folder,
    PROJECT_TABS_OT_quit,
    PROJECT_TABS_OT_quit_step,
    PROJECT_TABS_OT_quit_save_as,
    TOPBAR_PT_project_tabs,
)


def register():
    for cls in _CLASSES:
        bpy.utils.register_class(cls)
    bpy.types.WindowManager.project_tabs_page = IntProperty(
        min=1, get=_get_tab_page, set=_set_tab_page, options={"SKIP_SAVE"}
    )
    bpy.types.WindowManager.project_tabs_drag_grips = CollectionProperty(
        type=PROJECT_TABS_PG_drag_grip, options={"SKIP_SAVE"}
    )
    bpy.app.handlers.load_pre.append(_stop_preload)
    bpy.app.handlers.save_pre.append(_stop_preload_before_save)
    bpy.app.handlers.load_post.append(_load_post)
    bpy.app.handlers.save_post.append(_save_post)
    bpy.app.handlers.undo_post.append(_mark_history_changed)
    bpy.app.handlers.redo_post.append(_mark_history_changed)
    bpy.types.TOPBAR_HT_upper_bar.prepend(_draw_topbar)
    bpy.types.FILEBROWSER_HT_header.append(_draw_asset_browser)
    bpy.types.UI_MT_button_context_menu.prepend(_draw_tab_context_menu)
    if bpy.app.version >= (5, 2, 0) and not bpy.app.background:
        _register_quit_routes()
        bpy.app.handlers.exit_pre.append(_checkpoint_on_native_exit)
    if hasattr(bpy.data, "filepath"):
        _initialize()
    else:
        # Blender restricts access to the current file while enabling add-ons.
        bpy.app.timers.register(_initialize, first_interval=0.0)


def unregister():
    global _active, _recovered, _history_changed, _catalog_pending, _tab_page

    bpy.types.UI_MT_button_context_menu.remove(_draw_tab_context_menu)
    bpy.types.TOPBAR_HT_upper_bar.remove(_draw_topbar)
    bpy.types.FILEBROWSER_HT_header.remove(_draw_asset_browser)
    _unregister_quit_routes()
    if hasattr(bpy.app.handlers, "exit_pre") and _checkpoint_on_native_exit in bpy.app.handlers.exit_pre:
        bpy.app.handlers.exit_pre.remove(_checkpoint_on_native_exit)
    if bpy.app.timers.is_registered(_initialize):
        bpy.app.timers.unregister(_initialize)
    if bpy.app.timers.is_registered(_remember_preload_assets):
        bpy.app.timers.unregister(_remember_preload_assets)
    _stop_preload()
    bpy.app.handlers.save_pre.remove(_stop_preload_before_save)
    bpy.app.handlers.load_pre.remove(_stop_preload)
    bpy.app.handlers.save_post.remove(_save_post)
    bpy.app.handlers.load_post.remove(_load_post)
    bpy.app.handlers.undo_post.remove(_mark_history_changed)
    bpy.app.handlers.redo_post.remove(_mark_history_changed)
    del bpy.types.WindowManager.project_tabs_page
    del bpy.types.WindowManager.project_tabs_drag_grips
    for cls in reversed(_CLASSES):
        bpy.utils.unregister_class(cls)
    _tabs.clear()
    _active = None
    _recovered = False
    _history_changed = False
    _catalog_pending = False
    _tab_page = 0
    _redraw_topbar()
