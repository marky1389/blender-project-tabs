# SPDX-License-Identifier: GPL-3.0-or-later
"""A session tab strip for independent Blender project files."""

import errno
import fnmatch
import json
import os
import re
import shutil
import stat
import sys
import tempfile
import textwrap
import time
import traceback
import types
from collections import Counter
from contextlib import contextmanager
from dataclasses import dataclass, field
from itertools import chain, count as _counter, islice
from types import SimpleNamespace
from uuid import uuid4

import bpy
from bpy.app.handlers import persistent
from bpy.props import BoolProperty, EnumProperty, FloatProperty, IntProperty, StringProperty
from bpy.types import AddonPreferences, Menu, Operator

from . import _tab_motion, _view_state


_tab_numbers = _counter(1)


@dataclass(eq=False)
class Project:
    path: str
    nickname: str = ""
    file_stamp: tuple[int, ...] | None = None
    draft_path: str = ""
    draft_stamp: tuple[int, ...] | None = None
    draft_dirty: bool = False
    draft_orphans: frozenset[tuple[str, str]] = frozenset()
    recovery_only: bool = False
    # A confirmed close or Don't Save removes this tab from crash recovery.
    declined: bool = False
    views: list | None = None
    # A draft written before the first view arrives contains temporary
    # framing. Only the original, unchanged source knows the saved camera.
    pending_view: tuple | None = None
    # File > External Data > Automatically Pack Resources as the tab was left.
    # Blender's autosave recovery drops this setting.
    autopack: bool | None = None
    # A new file starts in the current Blender project. Pin that choice
    # until Save As gives Blender a real path to derive the project from.
    untitled_root: str = ""
    undo_states: list = field(default_factory=list)
    redo_states: list = field(default_factory=list)
    tab_id: str = field(default_factory=lambda: uuid4().hex)
    # A fixed number for the tab strip, which identifies entries by integer.
    number: int = field(default_factory=lambda: next(_tab_numbers))

    @property
    def file_label(self):
        return os.path.splitext(os.path.basename(self.path))[0] if self.path else "Untitled"

    @property
    def label(self):
        label = self.nickname or self.file_label
        return f"Conflict · {label}" if self.recovery_only else label


_tabs = []
_active = None
_recovered = False
_history_changed = False
_load_generation = 0
_load_target = None
_legacy_view_request = None
_draft_directory = ""
_visited_project_paths = set()
_view_jobs = {}
_review = None
_report_sink = None
_pressed_tab = ""
_grabbing = False
_drag = None
_motion = None
_strip_anchor = None
_SLIDE_MS = 140
_strip_flip = 0
_strip_window = (0, 0)
_strip_items = []
_TAB_UNITS = 6.5
_strings = {}
_walking = False
_captured = 0
_touched = True
_settled_signature = None
_resumed_from = None
_last_copy_seconds = 0.0
_path_limit = None
_id_collections = None
_SESSION_KEY = "_project_tabs_session"
_UNDO_STEPS = 8
# Keep the most recent undo even on slow storage. Budget the remaining
# steps against the whole save phase, including the mandatory live snapshot.
_UNDO_SECONDS = 0.20
_DRAFT_RETENTION_DAYS = 30
_file_keymap_items = []
_file_menu_hooks = []
_reviewed_exit = False
_exiting = False
_session_lock = None
_manifest_written = None
_tagged = None
_dialogs = {}
_answers = []
_restore_attempts = 0
# Whether the project in front was untouched when Project Tabs' file browser opened.
_browse_baseline = None
# What the last tab load could not do, for the command that asked for it to report,
# and the tab whose color note it is, if it is one.
_load_notice = ""
_load_notice_tab = ""
# Tabs already told that their Blender project's colors apply on the next open.
_color_notices = set()


def _project_path(path):
    # Keep the pathname selected in Blender. Resolving links can change both
    # the target of a native Save and the base for relative assets.
    return os.path.abspath(path) if path else ""


def _same_path(first, second):
    # One file must never get two tabs because of how its path was typed.
    # Windows and macOS ignore letter case by default, macOS also accepts
    # either Unicode form of a name, and links can lead to the same file.
    if first == second:
        return True
    if not first or not second:
        return False
    if os.path.normcase(first) == os.path.normcase(second):
        return True
    try:
        return os.path.samefile(first, second)
    except (OSError, ValueError):
        return False


def _fsync(descriptor):
    # On macOS, fsync leaves data in the drive's own cache; only F_FULLFSYNC
    # makes it survive a power cut.
    if sys.platform == "darwin":
        try:
            import fcntl

            fcntl.fcntl(descriptor, fcntl.F_FULLFSYNC)
            return
        except (AttributeError, ImportError, OSError):
            pass
    os.fsync(descriptor)


def _fsync_path(path):
    # Windows only flushes a file opened for writing.
    with open(path, "r+b") as stream:
        _fsync(stream.fileno())


def _find(path, tab_id=""):
    if tab_id:
        return next((tab for tab in _tabs if tab.tab_id == tab_id), None)
    if _active is not None and _same_path(_active.path, path):
        return _active
    return next((tab for tab in _tabs if _same_path(tab.path, path) and not tab.recovery_only), None)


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
    global _path_limit
    if _path_limit is None:
        _path_limit = bpy.ops.wm.open_mainfile.get_rna_type().properties["filepath"].length_max
    return not _path_limit or len(os.fsencode(path)) < _path_limit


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


def _trusted(path):
    # Follow the user's Auto Run Python Scripts preference and its excluded
    # folders, the same decision Blender makes for File > Open Recent.
    override = getattr(bpy.app, "autoexec_override", None)
    if override is not None:
        return override
    preferences = bpy.context.preferences
    if not preferences.filepaths.use_scripts_auto_execute:
        return False
    if not path:
        return True
    is_autoexec = getattr(bpy.path, "is_autoexec", None)
    if is_autoexec is not None:
        return is_autoexec(path, canonicalize=True, strip_filename=True)
    folder = os.path.normcase(os.path.dirname(path)) + os.sep
    for entry in preferences.autoexec_paths:
        excluded = os.path.normcase(bpy.path.abspath(entry.path)) if entry.path else ""
        if not excluded:
            continue
        if entry.use_glob:
            if fnmatch.fnmatchcase(folder, excluded) or fnmatch.fnmatchcase(folder.rstrip(os.sep), excluded):
                return False
        elif folder.startswith(excluded.rstrip(os.sep) + os.sep):
            return False
    return True


def _native_autosave_path(filepath=None):
    # Blender 5.2 writes auto-saves next to its per-process temporary directory.
    # A normal Save Copy lacks the recovery metadata for the original filepath.
    session = os.path.normpath(bpy.app.tempdir)
    if not re.fullmatch(r"blender_.{6}", os.path.basename(session)) or not os.path.isdir(session):
        raise OSError("Could not verify Blender's temporary directory.")
    filepath = bpy.data.filepath if filepath is None else filepath
    prefix = ""
    if filepath:
        name = os.fsencode(os.path.basename(filepath))
        prefix = os.fsdecode(name[:-6] if len(name) >= 6 else name) + "_"
    source = os.path.join(os.path.dirname(session), f"{prefix}{abs(os.getpid())}_autosave.blend")
    if not _native_path_fits(source + "@"):
        raise OSError("Blender's autosave filename is too long.")
    return source


def _copy_draft_bytes(source, destination, stamp, *, sync=False):
    with _open_draft(source) as (original, opened):
        if stamp is None or _stat_stamp(opened) != stamp:
            raise OSError("The project draft changed before it could be copied.")
        with open(destination, "wb") as target:
            shutil.copyfileobj(original, target, length=1024 * 1024)
            target.flush()
            if sync:
                _fsync(target.fileno())
            if os.fstat(target.fileno()).st_size != stamp[2]:
                raise OSError("Could not verify the copied project draft.")
        if _stat_stamp(os.fstat(original.fileno())) != stamp:
            raise OSError("The project draft changed while it was being copied.")
    if _file_stamp(source, follow_symlinks=False) != stamp:
        raise OSError("The project draft changed while it was being copied.")


def _sync_directory(path):
    # Makes a rename or a new name in `path` permanent. Windows has no
    # equivalent, and its file system journals the change itself.
    if hasattr(os, "O_DIRECTORY"):
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
        try:
            try:
                _fsync(fd)
            except OSError as error:
                if error.errno not in {errno.EINVAL, errno.ENOTSUP, errno.EBADF}:
                    raise
        finally:
            os.close(fd)


def _remove_reservation(path, reserved):
    try:
        if os.path.samestat(reserved, os.lstat(path)):
            os.unlink(path)
    except FileNotFoundError:
        pass


def _publish_draft(pending, prefix, durable=True):
    fd, draft = tempfile.mkstemp(prefix=prefix, suffix="_autosave.blend", dir=_draft_directory)
    try:
        reserved = os.fstat(fd)
    finally:
        os.close(fd)
    try:
        if not _native_path_fits(draft):
            raise OSError("The recovery path is too long for Blender.")
        os.replace(pending, draft)
        if durable:
            _sync_directory(_draft_directory)
        signature = _file_stamp(draft, follow_symlinks=False)
        if signature is None:
            raise OSError("Could not verify the archived project draft.")
        return draft, signature
    finally:
        _remove_reservation(draft, reserved)


def _take_autosave(source, destination, stamp, durable):
    """Move Blender's fresh autosave into the session folder. Returns False when it has to be copied."""
    try:
        if _file_stamp(source, follow_symlinks=False) != stamp:
            return False
        os.replace(source, destination)
    except OSError:
        # Another volume, or a scanner still holding the file.
        return False
    with _open_draft(destination) as (_, moved):
        if (moved.st_dev, moved.st_ino, moved.st_size) != stamp[:3]:
            raise OSError("The project draft changed while it was being archived.")
    if durable:
        _fsync_path(destination)
    return True


def _archive_autosave(source, stamp, prefix, durable=True):
    fd, pending = tempfile.mkstemp(prefix=prefix, suffix=".part", dir=_draft_directory)
    os.close(fd)
    try:
        # The autosave was written a moment ago for this purpose. Renaming it
        # costs nothing, where copying reads and writes the whole project again.
        if not _take_autosave(source, pending, stamp, durable):
            _copy_draft_bytes(source, pending, stamp, sync=durable)
        return _publish_draft(pending, prefix, durable)
    finally:
        if os.path.exists(pending):
            os.unlink(pending)


def _reserve_autosave(source):
    # Blender replaces its own autosave for this project here. Even the native
    # temp directory can be a project directory, so never let it replace a
    # project's file, a link, or anything other than a regular file.
    old = _file_stamp(source, follow_symlinks=False)
    if os.path.lexists(source):
        if old is None and not (os.path.isfile(source) and not os.path.islink(source)):
            raise OSError(
                "Blender's autosave path is occupied by something other than a file. "
                "Choose a separate Temporary Files folder in Preferences > File Paths."
            )
        for path in _visited_project_paths.union(other.path for other in _tabs if other.path):
            try:
                same_file = os.path.samefile(source, path)
            except OSError:
                continue
            if same_file:
                raise OSError("Blender's autosave path is also a project file. Its file was left intact.")
    stage = source + "@"
    if os.path.lexists(stage):
        # Left behind by a crash during an autosave. Only a plain file is
        # cleared; a link here could point Blender's write elsewhere.
        if os.path.islink(stage) or not os.path.isfile(stage):
            raise OSError("Blender's autosave staging path is occupied by something other than a file.")
        os.unlink(stage)
    reservation = os.open(stage, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    try:
        reserved = os.fstat(reservation)
    finally:
        os.close(reservation)
    return old, stage, reserved


def _process_alive(pid):
    """Whether a process still runs. Errs on the side of yes."""
    if pid <= 0:
        return False
    if pid == os.getpid():
        return True
    if sys.platform == "win32":
        # Never os.kill on Windows: it terminates the process.
        try:
            import ctypes
            from ctypes import wintypes

            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
            kernel32.OpenProcess.restype = wintypes.HANDLE
            kernel32.GetExitCodeProcess.argtypes = (wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD))
            kernel32.GetExitCodeProcess.restype = wintypes.BOOL
            kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
            handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
            if not handle:
                return ctypes.get_last_error() == 5  # Access denied: it exists.
            try:
                code = wintypes.DWORD()
                return not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)) or code.value == 259
            finally:
                kernel32.CloseHandle(handle)
        except (AttributeError, OSError, ValueError):
            return True
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except OSError:
        return True
    return True


_OWNER_FILE = "owner"
_LOCK_FILE = "lock"
_LOCKING_FILE = "locking"
_MANIFEST_FILE = "tabs.json"
_SESSION_FILES = frozenset({_OWNER_FILE, _LOCK_FILE, _LOCKING_FILE})


def _try_lock(path, *, create=False):
    """Lock `path` for this process. Returns the descriptor, or None when another process holds it.

    The operating system lets go of the lock when its process ends, even in a
    crash, so a held lock means a Blender that is still running."""
    flags = os.O_RDWR | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
    descriptor = os.open(path, flags | (os.O_CREAT if create else 0), 0o600)
    try:
        if sys.platform == "win32":
            import msvcrt

            os.lseek(descriptor, 0, os.SEEK_SET)
            msvcrt.locking(descriptor, msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os.close(descriptor)
        return None
    except BaseException:
        os.close(descriptor)
        raise
    return descriptor


def _release_lock(descriptor):
    if descriptor is not None:
        try:
            os.close(descriptor)
        except OSError:
            pass


def _session_directory():
    """This session's private folder, created again if something removed it."""
    global _draft_directory, _session_lock, _manifest_written
    if not _draft_directory or not os.path.isdir(_draft_directory):
        root = _draft_root()
        directory = tempfile.mkdtemp(prefix="session-", dir=root)
        _release_lock(_session_lock)
        _session_lock = None
        lock = os.path.join(directory, _LOCK_FILE)
        try:
            # Held until Blender ends. Another Blender restoring or pruning
            # sessions can tell from it that this one still runs.
            _session_lock = _try_lock(lock, create=True)
            # Only trust the lock where the file system enforces it: a second
            # lock on the same file must fail, even from this process.
            second = _try_lock(lock) if _session_lock is not None else None
            if _session_lock is not None and second is None:
                with open(os.path.join(directory, _LOCKING_FILE), "wb"):
                    pass
            _release_lock(second)
        except OSError:
            pass
        try:
            # Also for older versions of Project Tabs, which go by the process id.
            with open(os.path.join(directory, _OWNER_FILE), "w", encoding="ascii") as stream:
                stream.write(str(os.getpid()))
        except OSError:
            pass
        _sync_directory(root)
        _draft_directory = directory
        _manifest_written = None
    return _draft_directory


def _session_owner_gone(path):
    """Whether the Blender that made session folder `path` has ended.

    Returns (ended, lock). While `lock` is held, no other Blender can claim the
    session; the caller releases it."""
    if os.path.isfile(os.path.join(path, _LOCKING_FILE)):
        try:
            lock = _try_lock(os.path.join(path, _LOCK_FILE))
        except OSError:
            lock = None
            # The lock file is gone. Fall back to the process id below.
        else:
            return lock is not None, lock
    try:
        with open(os.path.join(path, _OWNER_FILE), encoding="ascii") as stream:
            owner = int(stream.read(32).strip() or 0)
    except (OSError, ValueError):
        owner = 0
    # A process id can be reused, so this errs on the side of "still running".
    return not (owner and _process_alive(owner)), None


def _draft_prefix(tab):
    return ("".join(c if c.isalnum() else "_" for c in tab.file_label[:24]) or "project") + "-"


def _datablock_collections():
    # The names of bpy.data's collections never change while Blender runs.
    # Interface data and library references are never orphans worth keeping.
    global _id_collections
    if _id_collections is None:
        skip = {"window_managers", "screens", "workspaces", "libraries", "all_ids"}
        _id_collections = tuple(
            prop.identifier for prop in bpy.data.bl_rna.properties
            if prop.type == "COLLECTION" and prop.identifier not in skip
        )
    return _id_collections


def _write_working_copy(tab, prefix, durable=True, verified=False):
    """Write the live project to a private file. Returns (path, stamp, orphans).

    A tab's working copy is its only record of unsaved work, so it is forced
    to disk. Undo steps are a convenience and skip that wait."""
    global _last_copy_seconds

    started = time.monotonic()
    if not verified:
        _check_original(tab)
        if not tab.path:
            _check_untitled(active=True)
    _session_directory()

    orphans = []
    try:
        # A normal .blend write drops zero-user IDs. Retain local orphaned
        # datablocks in the draft and remove just the temporary flags on load.
        retained = set()
        for collection in _datablock_collections():
            for data in getattr(bpy.data, collection):
                if (data.users == 0 and data.library is None and data.is_editable
                        and not data.is_runtime_data):
                    data.use_fake_user = True
                    orphans.append(data)
                    retained.add((collection, data.name))
        retained = frozenset(retained)
        # Save Copy omits unsaved paint buffers. Native autosave includes them
        # even for Untitled, which we reopen as startup data to retain a blank path.
        if tab.path or _images_have_edits():
            draft, signature = _write_native_autosave(tab, prefix, durable)
        else:
            draft, signature = _write_untitled_copy(prefix, durable)
    finally:
        for data in orphans:
            data.use_fake_user = False
    _last_copy_seconds = time.monotonic() - started
    return draft, signature, retained


def _snapshot_active(*, dirty=None, keep_previous=False, stale_ok=False):
    """Make the live project the tab's working copy.

    `stale_ok` writes it even when the project file changed on disk. The copy
    is then only ever opened as a Conflict tab, never over the newer file."""
    tab = _active
    if dirty is None:
        dirty = _active_unsaved()
    # Only a copy that holds unsaved work has to survive a power cut.
    draft, signature, retained = _write_working_copy(
        tab, _draft_prefix(tab), durable=bool(dirty), verified=stale_ok
    )
    if not stale_ok:
        _check_original(tab)
    previous = tab.draft_path, tab.draft_stamp, tab.draft_dirty, tab.draft_orphans
    tab.draft_path, tab.draft_stamp = draft, signature
    if not tab.path:
        tab.untitled_root = _active_project_root()
    previous_pack = tab.autopack
    tab.autopack = bpy.data.use_autopack
    tab.draft_dirty = dirty
    tab.draft_orphans = retained
    # The list of unsaved tabs on disk names the new copy before the old one
    # goes, so a crash at any point leaves one of them listed.
    try:
        _sync_manifest(required=True)
    except OSError:
        # Keep the copy that the existing list still names. The newly written
        # copy also stays available for manual recovery, and the live project
        # remains open because its transition has not begun.
        tab.draft_path, tab.draft_stamp, tab.draft_dirty, tab.draft_orphans = previous
        tab.autopack = previous_pack
        raise
    if previous[0] and previous[0] != draft and not keep_previous:
        _remove_if_unchanged(previous[0], previous[1])


def _remove_if_unchanged(path, stamp):
    if stamp is not None and _file_stamp(path, follow_symlinks=False) == stamp:
        try:
            os.unlink(path)
        except OSError:
            # A leftover recovery file is safe to keep.
            pass


def _write_native_autosave(tab, prefix, durable=True):
    source = _native_autosave_path()
    old, stage, reserved = _reserve_autosave(source)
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
    return _archive_autosave(source, written, prefix, durable)


def _write_untitled_copy(prefix, durable=True):
    # A native autosave of Untitled lacks a recovery path. A private copy
    # loaded as startup data has the same scene and retains the blank path.
    with tempfile.TemporaryDirectory(prefix="write-", dir=_draft_directory, ignore_cleanup_errors=True) as directory:
        source = os.path.join(directory, "Draft.blend")
        if not _native_path_fits(source + "@"):
            raise OSError("The recovery path is too long for Blender.")
        # A private copy needs no preview image, which can mean a full
        # render of the scene on every write.
        preferences = bpy.context.preferences
        files = preferences.filepaths
        preview = getattr(files, "file_preview_type", None)
        dirty_preferences = preferences.is_dirty
        try:
            if preview not in (None, "NONE"):
                files.file_preview_type = "NONE"
            result = bpy.ops.wm.save_as_mainfile(
                "EXEC_DEFAULT", filepath=source, copy=True, relative_remap=False, compress=True,
            )
        finally:
            if preview not in (None, "NONE"):
                files.file_preview_type = preview
                preferences.is_dirty = dirty_preferences
        stamp = _file_stamp(source, follow_symlinks=False)
        if "FINISHED" not in result or not stamp or bpy.data.filepath:
            raise OSError("Blender could not write an Untitled draft safely.")
        if durable:
            _fsync_path(source)
        if _file_stamp(source, follow_symlinks=False) != stamp:
            raise OSError("Blender's Untitled draft changed while it was being archived.")
        return _publish_draft(source, prefix, durable)


def _clear_draft(tab, *, preserve=False):
    if tab.draft_path and not preserve:
        _remove_if_unchanged(tab.draft_path, tab.draft_stamp)
    tab.draft_path = ""
    tab.draft_stamp = None
    tab.draft_dirty = False
    tab.draft_orphans = frozenset()


# ---------------------------------------------------------------------------
# The list of unsaved tabs on disk. Each session folder holds one, naming the
# working copies that hold unsaved work. Only an interrupted session should
# reopen. Orderly shutdown preserves unreviewed copies for manual use.


def _manifest_entries():
    entries = []
    listed = set()
    folder = os.path.normcase(_draft_directory)
    for tab in _tabs:
        if (not tab.draft_path or tab.draft_stamp is None or tab.declined
                or not (tab.draft_dirty or tab.recovery_only)
                or os.path.normcase(os.path.dirname(tab.draft_path)) != folder):
            continue
        draft = os.path.normcase(tab.draft_path)
        if draft in listed:
            # During front-tab recovery the provisional tab and the loaded
            # tab briefly share one copy. A restart must restore it only once.
            continue
        listed.add(draft)
        entries.append({
            "path": tab.path,
            "nickname": tab.nickname,
            "draft": os.path.basename(tab.draft_path),
            "autopack": tab.autopack,
            "untitled_root": tab.untitled_root if not tab.path else "",
            "draft_orphans": sorted(tab.draft_orphans),
            "draft_ino": tab.draft_stamp[1],
            "draft_ctime_ns": tab.draft_stamp[4],
            "draft_size": tab.draft_stamp[2],
            "draft_mtime_ns": tab.draft_stamp[3],
            # How the project file looked when this tab last read it.
            "file_ino": tab.file_stamp[1] if tab.file_stamp else None,
            "file_ctime_ns": tab.file_stamp[4] if tab.file_stamp else None,
            "file_size": tab.file_stamp[2] if tab.file_stamp else None,
            "file_mtime_ns": tab.file_stamp[3] if tab.file_stamp else None,
            "recovery": tab.recovery_only,
        })
    return entries


def _write_manifest(folder, content):
    """Durably replace this list, or retire it if it has no entries."""
    path = os.path.join(folder, _MANIFEST_FILE)
    if content is None:
        try:
            os.unlink(path)
        except FileNotFoundError:
            return
    else:
        fd, pending = tempfile.mkstemp(prefix="tabs-", suffix=".part", dir=folder)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                stream.write(content)
                stream.flush()
                _fsync(stream.fileno())
            os.replace(pending, path)
        except BaseException:
            try:
                os.unlink(pending)
            except OSError:
                pass
            raise
    _sync_directory(folder)


def _sync_manifest(*, required=False):
    """Write this session's list of unsaved tabs, or remove it when there are none."""
    global _manifest_written
    if not _draft_directory or not _can_suspend():
        return True
    # The tab in front does not affect restoration. Omitting it avoids a
    # durable rewrite on every switch between otherwise unchanged drafts.
    entries = _manifest_entries()
    # "closed" tells the next start whether Blender ended normally or crashed.
    content = json.dumps({"format": 1, "pid": os.getpid(), "closed": _exiting, "tabs": entries},
                         sort_keys=True, indent=1)
    path = os.path.join(_draft_directory, _MANIFEST_FILE)
    if content == _manifest_written and (not entries or os.path.isfile(path)):
        return True
    try:
        _write_manifest(_draft_directory, content if entries else None)
        _manifest_written = content
        return True
    except OSError as error:
        # A rename may have succeeded even if the parent directory flush failed.
        _manifest_written = None
        # The working copies themselves are safe; only reopening them after a
        # crash depends on this list.
        print(f"Project Tabs could not update its list of unsaved tabs: {error}")
        if required:
            raise OSError("Could not update the list of unsaved tabs. The previous recovery copies were kept.") from error
        return False


def _finish_manifest():
    """Disarm automatic recovery even if replacing tabs.json failed on exit."""
    if _sync_manifest() or not _draft_directory:
        return
    # Disk full may prevent writing a new file. A rename within this folder
    # avoids allocating a new file, keeps the list available for inspection
    # and takes it out of discovery. Never remove working copies here.
    try:
        os.rename(os.path.join(_draft_directory, _MANIFEST_FILE),
                  os.path.join(_draft_directory, f"closed-{uuid4().hex}.json"))
        _sync_directory(_draft_directory)
    except FileNotFoundError:
        pass
    except OSError as error:
        print(f"Project Tabs could not mark its session closed: {error}")


# ---------------------------------------------------------------------------
# Undo across tab switches. Blender clears its undo history whenever a file
# loads and offers no way to keep it. So before a project is left, its last
# few undo steps are walked back and each one is kept as a working copy.
# After returning, Ctrl+Z at the start of Blender's (empty) history loads
# those copies one by one, and Ctrl+Shift+Z walks forward again.


def _addon_setting(name, fallback):
    try:
        addon = bpy.context.preferences.addons.get(__package__)
        return getattr(addon.preferences, name, fallback) if addon is not None else fallback
    except (AttributeError, KeyError):
        return fallback


def _undo_limit():
    return int(_addon_setting("undo_steps", _UNDO_STEPS)) if _can_suspend() else 0


def _discard_states(states):
    for path, stamp, _orphans in states:
        if _file_stamp(path, follow_symlinks=False) == stamp:
            try:
                os.unlink(path)
            except OSError:
                pass
    states.clear()


def _native_step(direction):
    """Take one step in Blender's own undo history, if there is one."""
    operator = bpy.ops.ed.undo if direction < 0 else bpy.ops.ed.redo
    try:
        return bool(operator.poll()) and "FINISHED" in operator()
    except RuntimeError:
        return False


def _native_can(direction):
    try:
        return bool((bpy.ops.ed.undo if direction < 0 else bpy.ops.ed.redo).poll())
    except RuntimeError:
        return False


def _history_may_be_trimmed(depth):
    """Whether Blender may have dropped the oldest steps of a history `depth` steps deep.

    Blender trims to Undo Steps before each new step, so a full history is
    exactly that deep, or less under a memory limit. A shorter history left
    after trimming, undoing and editing again is not caught here; that gap
    is in Blender's own history as well."""
    edit = bpy.context.preferences.edit
    return edit.undo_memory_limit > 0 or depth + 1 >= edit.undo_steps


def _capture_undo_states(tab, base=None):
    """Keep the departing project's latest undo steps. Returns how far history was walked back.

    `base` is the working copy this visit started from. Blender's history
    ends at exactly that state, so it is reused there instead of written again."""
    global _walking, _history_changed, _captured

    _captured = 0
    _discard_states(tab.redo_states)
    limit = _undo_limit()
    if limit <= 0:
        _discard_states(tab.undo_states)
        if base is not None:
            _discard_states([base])
        return 0
    budget = float(_addon_setting("undo_seconds", _UNDO_SECONDS))
    prefix = _draft_prefix(tab) + "undo-"
    captured = []
    rewound = 0
    changed = _history_changed
    # Each additional step costs both the native undo and a full file write.
    # A slow project must not incur a separate multi-second history budget
    # after its safety copy. Never interrupt an in-flight save.
    deadline = time.monotonic() + max(0.0, budget - _last_copy_seconds)
    estimate = 0.0
    _walking = True
    try:
        # Every step costs one more save of the project, so heavy projects
        # keep fewer steps instead of making the switch slow. The latest
        # step is always kept: undoing the last change is the common case.
        while len(captured) < limit:
            started = time.monotonic()
            if captured and started + estimate > deadline:
                break
            if not _native_step(-1):
                break
            rewound += 1
            if (base is not None and not _native_can(-1) and not _history_may_be_trimmed(rewound)
                    and _file_stamp(base[0], follow_symlinks=False) == base[1]):
                captured.append(base)
                base = None
            else:
                captured.append(_write_working_copy(tab, prefix, durable=False, verified=True))
            estimate = max(estimate, time.monotonic() - started)
    except (OSError, RuntimeError) as error:
        print(f"Project Tabs stopped keeping undo steps for {tab.label}: {error}")
    finally:
        _walking = False
        _history_changed = changed
    if base is not None:
        _discard_states([base])
    if len(captured) != rewound or _native_can(-1) or _history_may_be_trimmed(rewound):
        # The walk stopped short, or Blender itself dropped the oldest steps.
        # States kept on earlier visits would now skip over steps that were
        # not kept, and undo never skips.
        _discard_states(tab.undo_states)
    # Otherwise those are older than anything in Blender's current history,
    # so the new ones go after them.
    tab.undo_states.extend(reversed(captured))
    while len(tab.undo_states) > limit:
        _discard_states([tab.undo_states.pop(0)])
    _captured = min(len(captured), len(tab.undo_states))
    return rewound


def _replay_undo_history(tab, steps):
    # The switch did not happen. Put the project back where the user left it.
    # Its steps are in Blender's own history again, so the copies just kept
    # would only repeat them later.
    global _walking, _history_changed, _captured
    kept, _captured = _captured, 0
    if not steps:
        # A fast departure may have skipped capture entirely. In that case
        # the last capture count can belong to a different tab.
        return
    changed = _history_changed
    _walking = True
    try:
        for _ in range(steps):
            if not _native_step(1):
                break
        else:
            while kept and tab.undo_states:
                _discard_states([tab.undo_states.pop()])
                kept -= 1
            return
    finally:
        _walking = False
        _history_changed = changed

    # Native redo was interrupted. Restore the verified pre-switch copy,
    # retaining the captured undo states since the native stack will reset.
    if (not tab.draft_path or _active is not tab
            or "FINISHED" not in _load_tab(tab, remember=False)):
        raise RuntimeError(f"Could not replay Undo. The pre-switch copy is at {tab.draft_path}")


def _history_available(context, direction):
    tab = _active
    if (tab is None or tab.recovery_only or _review_busy() or _grabbing or _walking
            or _undo_limit() <= 0 or not _can_change(context)):
        return False
    if direction < 0:
        # Only where Blender's own history ends.
        return bool(tab.undo_states) and not _native_can(-1)
    # Redo is offered while the project is exactly as the last step left it.
    return bool(tab.redo_states) and not _native_can(1) and not _native_can(-1)


def _history_step(direction):
    """Load the stored state before (-1) or after (+1) the live one."""
    global _walking, _history_changed
    tab = _active
    source = tab.undo_states if direction < 0 else tab.redo_states
    if not source:
        return False
    if _original_changed(tab):
        _discard_states(tab.undo_states)
        _discard_states(tab.redo_states)
        raise OSError("This project's file changed on disk, so its earlier undo steps were dropped.")
    path, stamp, orphans = source[-1]
    if _file_stamp(path, follow_symlinks=False) != stamp:
        source.pop()
        _discard_states(source)
        raise OSError("That undo step is no longer available.")
    # Cached undo steps are initially written without a disk flush. Make this
    # one durable before loading it can publish it as the tab's recovery copy.
    _fsync_path(path)

    prefix = _draft_prefix(tab) + "undo-"
    # Keep the way back: the state on screen, and, when the user has newer
    # steps in Blender's own history, the newest of those as well.
    reused = (tab.draft_path and _resumed_from == (tab.draft_path, tab.draft_stamp) and _history_pristine()
              and _untouched_since_load() and _file_stamp(tab.draft_path, follow_symlinks=False) == tab.draft_stamp)
    if reused:
        # The state on screen is the working copy it was loaded from.
        kept = [(tab.draft_path, tab.draft_stamp, tab.draft_orphans)]
    else:
        kept = [_write_working_copy(tab, prefix, durable=False)]
    generation = _load_generation
    previous = tab.draft_path, tab.draft_stamp, tab.draft_dirty, tab.draft_orphans
    tab.autopack = bpy.data.use_autopack
    walked = 0
    changed = _history_changed
    try:
        if direction < 0 and _native_can(1):
            _walking = True
            try:
                while _native_step(1):
                    walked += 1
                kept.insert(0, _write_working_copy(tab, prefix, durable=False, verified=True))
            finally:
                _walking = False
                _history_changed = changed
        tab.draft_path, tab.draft_stamp, tab.draft_dirty, tab.draft_orphans = path, stamp, True, orphans
        _remember_tab_view()
        with _loading_tab(tab):
            result = _restore_draft(tab)
        if "FINISHED" not in result or _active is not tab:
            raise RuntimeError("Blender could not load that undo step.")
    except (OSError, RuntimeError):
        tab.draft_path, tab.draft_stamp, tab.draft_dirty, tab.draft_orphans = previous
        # Only rewind the native stack that we actually traversed. A failed
        # write must never leave a future redo state on the screen.
        if _load_generation == generation and _active is tab:
            _walking = True
            try:
                for _ in range(walked):
                    if not _native_step(-1):
                        raise RuntimeError(f"Could not restore the undo position. Copy kept at {kept[-1][0]}")
            finally:
                _walking = False
                _history_changed = changed
            if not reused:
                _discard_states(kept)
        raise
    if walked:
        _discard_states(tab.redo_states)
    source.pop()
    (tab.redo_states if direction < 0 else tab.undo_states).extend(kept)
    published = _sync_manifest()
    if published and not reused and previous[0] and previous[0] != path:
        _remove_if_unchanged(previous[0], previous[1])
    limit = max(_undo_limit(), 1)
    while len(tab.undo_states) > limit:
        _discard_states([tab.undo_states.pop(0)])
    _restore_tab_view(tab)
    _settle_now()
    return True


def _draft_display_path(tab):
    folder, filename = os.path.split(tab.draft_path)
    return os.path.join(os.path.basename(folder), filename)


def _recovery_instructions(tab):
    return (f"This copy conflicts with its project and is kept separate. Use Open Recovery Folder "
            f"in the tab menu to find {_draft_display_path(tab)}. Open it with File > Recover > "
            f"Auto Save, then use Save As to write it to a new path.")


def _settle_lost_draft(tab):
    """Deal with a tab whose working copy was removed or replaced outside Project Tabs.

    Returns (tab to load or None, message for the user or "")."""
    if not tab.draft_path or tab.recovery_only:
        return tab, ""
    if tab.draft_stamp is not None and _file_stamp(tab.draft_path, follow_symlinks=False) == tab.draft_stamp:
        return tab, ""
    _discard_states(tab.undo_states)
    _discard_states(tab.redo_states)
    unsaved = tab.draft_dirty
    replaced = os.path.lexists(tab.draft_path)
    has_file = bool(tab.path) and os.path.isfile(tab.path)
    if replaced:
        # Never load an unknown file as this project. Keep it for inspection.
        tab.recovery_only = True
        if not has_file:
            return None, "This tab's working copy was changed outside Project Tabs, so it is kept as a Conflict tab."
        editable = Project(tab.path, nickname=tab.nickname)
        _tabs.insert(_tabs.index(tab), editable)
        return editable, ("This tab's working copy was changed outside Project Tabs. The saved file is open, "
                          "and the copy is kept as a Conflict tab.")
    tab.draft_path, tab.draft_stamp, tab.draft_dirty, tab.draft_orphans = "", None, False, frozenset()
    if not has_file:
        if tab in _tabs and tab is not _active:
            _tabs.remove(tab)
        _redraw_topbar()
        return None, "This Untitled tab's working copy was removed from the recovery folder, so the tab was closed."
    if not unsaved:
        return tab, ""
    return tab, "This tab's unsaved working copy was removed from the recovery folder. The saved file is open instead."


def _check_draft(tab):
    if tab.recovery_only:
        raise OSError(_recovery_instructions(tab))
    try:
        _check_original(tab)
    except OSError as error:
        raise OSError(
            "This project's file changed on disk while its tab was in the background. "
            "Use Open Recovery Folder in the tab menu to recover the tab's copy, then Save As to a new path."
        ) from error
    if tab.draft_stamp is None or _file_stamp(tab.draft_path, follow_symlinks=False) != tab.draft_stamp:
        raise OSError("This tab's working copy is missing or changed. The current tab remains open.")


def _restore_draft(tab):
    _clear_load_notice()
    _check_project_settings()
    _check_draft(tab)
    if not tab.path:
        _check_untitled()
    # The working copy sits in this session's private folder under a random
    # name and was verified just above, so Blender reads it where it is.
    draft = tab.draft_path
    if not _native_path_fits(draft):
        raise OSError("The recovery path is too long for Blender.")
    if tab.path:
        # Recover Auto Save reads Load UI from preferences. Keep this
        # override local to the synchronous recovery operation.
        preferences = bpy.context.preferences
        files = preferences.filepaths
        old_load_ui = files.use_load_ui
        old_preferences_dirty = preferences.is_dirty
        linked = _link_into_project(tab, draft)
        try:
            files.use_load_ui = False
            preferences.is_dirty = old_preferences_dirty
            result = bpy.ops.wm.recover_auto_save(
                "EXEC_DEFAULT", filepath=linked[1] if linked else draft, use_scripts=_trusted(tab.path)
            )
        finally:
            preferences_dirty = preferences.is_dirty
            files.use_load_ui = old_load_ui
            preferences.is_dirty = preferences_dirty
            if linked:
                _remove_project_link(linked[0], draft)
    else:
        # Recover Auto Save adopts the draft pathname when the
        # original filepath was empty. Startup loads keep it empty.
        _restore_untitled_project(tab)
        result = bpy.ops.wm.read_homefile("EXEC_DEFAULT", filepath=draft, load_ui=False)
    if "FINISHED" in result and not _same_path(_project_path(bpy.data.filepath), tab.path):
        raise RuntimeError("Blender did not restore the original save path. Use Save As to choose a destination.")
    if "FINISHED" in result:
        for collection, name in tab.draft_orphans:
            data = getattr(bpy.data, collection).get((name, None))
            if data is not None:
                data.use_fake_user = False
        if tab.autopack is not None and bpy.data.use_autopack != tab.autopack:
            bpy.data.use_autopack = tab.autopack
        if tab.path:
            _reattach_project(tab)
    return result


# ---------------------------------------------------------------------------
# Blender projects (Blender 5.3 and later). A folder that holds a
# `.blender_project` folder is a project, and Blender picks the project, with
# its color configuration, from the path of each file it reads or saves.
# Recover Auto Save goes by the path of the file it reads. Read from this
# session's folder, outside every project, a tab would come back without its
# project (no Project menu, path variables or asset libraries) and with
# Blender's default colors, which Blender would then offer to save over the
# project's. So a project tab's working copy is read through a second name for
# it inside the project, and only where that cannot be made is the project
# reconnected afterwards.

_BLENDER_PROJECT_FOLDER = ".blender_project"
_PROJECT_LINK_PREFIX = "project-tabs-"
_PROJECT_LINK_STALE_SECONDS = 3600


def _blender_projects_supported():
    return hasattr(bpy.data, "project")


def _project_root_of(path):
    """The Blender project folder that holds the file at `path`, found the way Blender finds it, or ""."""
    if not path or not _blender_projects_supported():
        return ""
    folder = os.path.dirname(path)
    while folder:
        if os.path.isdir(os.path.join(folder, _BLENDER_PROJECT_FOLDER)):
            return folder
        parent = os.path.dirname(folder)
        if parent == folder:
            break
        folder = parent
    return ""


def _link_into_project(tab, draft):
    """Let Blender see the correct project without changing the draft's stamp.

    Even briefly creating a hard link changes the original's ctime. A
    symbolic link leaves its identity untouched. If links are unavailable
    the ordinary reconnect path still works, including on read-only media.
    """
    root = _project_root_of(tab.path)
    if not root:
        return None
    meta = os.path.join(root, _BLENDER_PROJECT_FOLDER)
    token = uuid4().hex
    folder = os.path.join(meta, _PROJECT_LINK_PREFIX + token)
    link = os.path.join(folder, token + ".blend")
    try:
        if (not _native_path_fits(link) or not stat.S_ISDIR(os.lstat(meta).st_mode)
                or os.path.isjunction(meta)):
            return None
        _tidy_project_links(meta)
        os.mkdir(folder, mode=0o700)
    except (OSError, ValueError):
        return None
    try:
        os.symlink(os.path.abspath(draft), link)
        if (not os.path.samestat(os.stat(link), os.lstat(draft))
                or _file_stamp(draft, follow_symlinks=False) != tab.draft_stamp):
            raise OSError("The linked draft changed.")
    except (OSError, NotImplementedError, ValueError):
        _remove_project_link(folder, draft)
        return None
    return folder, link


def _remove_project_link(folder, expected=None):
    # The project tree belongs to the user. Only unlink the precise symbolic
    # link we made. A replacement file or any extra contents must survive.
    meta, name = os.path.split(folder)
    token = name.removeprefix(_PROJECT_LINK_PREFIX)
    if not name.startswith(_PROJECT_LINK_PREFIX) or not re.fullmatch("[0-9a-f]{32}", token):
        return
    link = os.path.join(folder, token + ".blend")
    try:
        if any(not stat.S_ISDIR(os.lstat(p).st_mode) or os.path.isjunction(p) for p in (meta, folder)):
            return
        if os.path.lexists(link):
            if not stat.S_ISLNK(os.lstat(link).st_mode):
                return
            target = os.readlink(link)
            if expected is not None:
                if not _same_path(target, os.path.abspath(expected)):
                    return
            else:
                # A stale link is ours only if the target also points into
                # one of our session folders. Never follow it during cleanup.
                session = os.path.dirname(target)
                if (not os.path.basename(session).startswith("session-")
                        or os.path.normcase(os.path.dirname(session)) != os.path.normcase(_draft_root())):
                    return
            os.unlink(link)
        elif expected is None:
            return
        os.rmdir(folder)
    except OSError:
        pass


def _tidy_project_links(meta):
    # Only a link left after a crash is eligible, never a directory by
    # name or age alone. Do not traverse metadata symlinks or junctions.
    limit = time.time() - _PROJECT_LINK_STALE_SECONDS
    try:
        if not stat.S_ISDIR(os.lstat(meta).st_mode) or os.path.isjunction(meta):
            return
        with os.scandir(meta) as entries:
            stale = [entry.path for entry in entries
                     if entry.name.startswith(_PROJECT_LINK_PREFIX) and entry.is_dir(follow_symlinks=False)
                     and entry.stat(follow_symlinks=False).st_mtime < limit]
    except OSError:
        return
    for folder in stale:
        _remove_project_link(folder)


def _active_project_root():
    project = getattr(bpy.data, "project", None)
    return project.root_path if project is not None else ""


def _check_project_settings():
    # A project's config is separate from the .blend. A draft cannot
    # checkpoint these settings or the paths of project asset libraries.
    if getattr(getattr(bpy.data, "project", None), "is_dirty", False):
        raise RuntimeError("Save the changes to the Blender project configuration before continuing.")


def _restore_untitled_project(tab):
    # read_homefile always inherits the current project, even when given a
    # draft from a completely different project. Restore the right context
    # first. Project Open/Close itself loads a blank file. Give it a separate
    # identity, so a failed second load cannot bind a blank scene to a draft.
    root = tab.untitled_root
    if not _blender_projects_supported() or _same_path(_active_project_root(), root):
        return
    if root and not os.path.isdir(os.path.join(root, _BLENDER_PROJECT_FOLDER)):
        raise OSError(f"The Blender project for this Untitled tab is unavailable at {root}. Its draft is kept.")
    preferences = bpy.context.preferences
    files = preferences.filepaths
    load_ui, dirty = files.use_load_ui, preferences.is_dirty
    try:
        files.use_load_ui = False
        preferences.is_dirty = dirty
        with _loading_tab(Project("")):
            if root:
                result = bpy.ops.project.open("EXEC_DEFAULT", directory=root, skip_save_check=True)
            else:
                result = bpy.ops.project.close("EXEC_DEFAULT", skip_save_check=True)
    finally:
        dirty = preferences.is_dirty
        files.use_load_ui = load_ui
        preferences.is_dirty = dirty
    if "FINISHED" not in result or not _same_path(_active_project_root(), root):
        raise RuntimeError("Blender could not restore the Untitled tab's project. Its draft is kept.")
    _check_draft(tab)


def _reattach_project(tab):
    """Give a tab restored from its working copy the Blender project its file belongs to.

    Blender activates the project of the open file's path whenever it saves,
    Save Copy included. A copy saved into this session's folder, and removed
    again, is enough. Returns whether the tab is in its project."""
    global _load_notice
    root = _project_root_of(tab.path)
    if not root or _same_path(_active_project_root(), root):
        return True
    preferences = bpy.context.preferences
    files = preferences.filepaths
    preview = getattr(files, "file_preview_type", None)
    dirty_preferences = preferences.is_dirty
    autopack = bpy.data.use_autopack
    error = ""
    try:
        with tempfile.TemporaryDirectory(prefix="project-", dir=_session_directory(),
                                         ignore_cleanup_errors=True) as directory:
            copy = os.path.join(directory, "Project.blend")
            if not _native_path_fits(copy + "@"):
                raise OSError("The recovery path is too long for Blender.")
            try:
                # The copy is thrown away: no preview render, and no packing
                # of external files into the open project on its account.
                if preview not in (None, "NONE"):
                    files.file_preview_type = "NONE"
                if autopack:
                    bpy.data.use_autopack = False
                bpy.ops.wm.save_as_mainfile(
                    "EXEC_DEFAULT", filepath=copy, copy=True, relative_remap=False, compress=False,
                )
            finally:
                if autopack:
                    bpy.data.use_autopack = True
                if preview not in (None, "NONE"):
                    files.file_preview_type = preview
                    preferences.is_dirty = dirty_preferences
    except (OSError, RuntimeError) as failure:
        error = str(failure).strip()
    if _same_path(_active_project_root(), root):
        _note_project_colors(tab)
        return True
    print(f"Project Tabs could not reconnect {tab.label} to its Blender project {root}: {error}".rstrip(": "))
    _load_notice = (f"{tab.label} belongs to the Blender project in {root}, but Blender did not reconnect "
                    f"it after restoring its unsaved changes. Save the tab to reconnect it.")
    return False


def _note_project_colors(tab):
    """Say once per tab when its project has its own color configuration.

    Blender loads a project's OpenColorIO configuration while it reads a file
    from the project. The working copy was read outside it, with Blender's
    own configuration, and Blender adjusted the scene's display and view
    settings to that one. Reconnecting the project afterwards does not reload
    colors; only opening the saved file does."""
    global _load_notice, _load_notice_tab
    project = getattr(bpy.data, "project", None)
    try:
        own_colors = project is not None and project.ocio_config != "BLENDER"
    except (AttributeError, TypeError):
        own_colors = False
    if not own_colors or tab.tab_id in _color_notices:
        return
    _load_notice_tab = tab.tab_id
    _load_notice = (f"{tab.label}'s Blender project uses its own color configuration, which Blender applies "
                    f"only when it opens a file. This tab came back with Blender's default colors, and its "
                    f"display and view settings may have changed. Saving it makes Blender ask whether to "
                    f"overwrite the file with the colors in use now: that keeps your changes. File > Revert "
                    f"then shows it with the project's colors; check its display and view settings there.")


def _clear_load_notice():
    global _load_notice, _load_notice_tab
    _load_notice, _load_notice_tab = "", ""


def _take_load_notice(operator=None):
    """Hand over what the last tab load could not do, reported through `operator` if given.

    The caller shows it, so a color note counts as given from here on."""
    notice, tab_id = _load_notice, _load_notice_tab
    _clear_load_notice()
    if notice and tab_id:
        _color_notices.add(tab_id)
    if notice and operator is not None:
        _tell(operator, "WARNING", notice)
    return notice


def _redraw_topbar():
    # A shortcut, deferred answer or timer usually has no top bar in context.
    # Invalidate headers in all windows, without repainting the viewports.
    manager = getattr(bpy.context, "window_manager", None)
    current = getattr(bpy.context, "area", None)
    if current is not None and current.type == "TOPBAR":
        current.tag_redraw()
    for window in manager.windows if manager is not None else ():
        for area in getattr(window, "global_areas", ()):
            if area.type == "TOPBAR" and area != current:
                area.tag_redraw()


def _redraw_every_topbar():
    """Redraw the tab strip of every window from a timer.

    The top bar is one of a window's global areas, which Python cannot reach:
    `Screen.areas` leaves them out. Tabs reopened after a crash did not show
    until the pointer passed over the top bar. Writing a workspace setting
    back unchanged makes Blender redraw every region of its windows, and
    changes nothing else: not the file, the scene or the undo history."""
    try:
        manager = bpy.context.window_manager
        for window in (manager.windows if manager is not None else ()):
            workspace = window.workspace
            if workspace is not None:
                workspace.use_filter_by_owner = workspace.use_filter_by_owner
    except (AttributeError, ReferenceError, RuntimeError, TypeError):
        pass


def _can_suspend():
    # Blender 5.2 added the autosave operator that lets a background tab keep
    # its unsaved state together with its original save path.
    return bpy.app.version >= (5, 2, 0)


@persistent
def _load_post(filepath):
    global _active, _recovered, _history_changed, _load_generation, _review
    global _legacy_view_request, _touched, _settled_signature, _resumed_from, _geometry_changed

    _stop_motion()
    if _load_target is None:
        _review = None
        # A native Open or Revert supersedes any delayed first-visit view.
        if _active is not None:
            _drop_view_reader(_active)

    path = _project_path(bpy.data.filepath)
    loaded_path = _project_path(filepath)
    restore_legacy_view = False
    if _legacy_view_request is not None:
        request_path, generation, windows = _legacy_view_request
        manager = bpy.context.window_manager
        restore_legacy_view = (
            (path, _load_generation) == (request_path, generation)
            and manager is not None
            and any(window.as_pointer() in windows for window in manager.windows)
        )
    _legacy_view_request = None
    target = _load_target if _load_target is not None and _same_path(_load_target.path, path) else None
    if target is not None:
        # Keep Blender's own spelling of the path from here on.
        target.path = path
    resumed = target is not None and bool(target.draft_path)
    _recovered = target.draft_dirty if resumed else bool(path and loaded_path and not _same_path(loaded_path, path))
    _history_changed = False
    _load_generation += 1
    # Until Project Tabs has settled the load, assume the scene differs from
    # what was loaded. A load Blender made itself is never settled.
    _touched = True
    _settled_signature = None
    _geometry_changed = False
    _resumed_from = (target.draft_path, target.draft_stamp) if resumed else None
    if (_active is not None and _active is not target and not (_active.path or _active.draft_path)
            and _active in _tabs):
        # An Untitled project that was left without a working copy has
        # nothing to come back to.
        _drop_view_reader(_active)
        _tabs.remove(_active)
        _active = None
    tab = target or (_find(path) if path else None) or Project(path)
    if target is None and tab.draft_path and tab.draft_dirty and (
        not _same_path(loaded_path, tab.draft_path)
        or _file_stamp(loaded_path, follow_symlinks=False) != tab.draft_stamp
    ):
        # Native Open/Revert can replace the working state without using our
        # switch operator. Keep the displaced draft available as a separate tab.
        tab.recovery_only = True
        _discard_states(tab.undo_states)
        _discard_states(tab.redo_states)
        editable = Project(path, nickname=tab.nickname)
        _tabs.insert(_tabs.index(tab), editable)
        tab = editable
    if tab not in _tabs:
        _tabs.append(tab)
    if not resumed:
        if not _recovered:
            # Native Open/Revert requests the on-disk version. Leave any
            # clean checkpoint on disk for separate recovery.
            _clear_draft(tab, preserve=True)
        if target and _original_changed(tab):
            # A clean tab can still own undo history from the old file.
            _discard_states(tab.undo_states)
            _discard_states(tab.redo_states)
            tab.views = None
            tab.pending_view = None
        tab.file_stamp = _file_stamp(path)
    _active = tab
    if path:
        _visited_project_paths.add(path)
    elif not resumed:
        tab.untitled_root = _active_project_root()
    if target is None:
        # Blender loaded this project itself, so undo steps kept for the tab
        # no longer lead to what is on screen.
        _discard_states(tab.undo_states)
        _discard_states(tab.redo_states)
        _settled_signature = _content_signature()
    _watch_load_flags(_load_generation, target is not None)
    if _recovered and not bpy.app.background:
        # Tell Blender itself that this project has unsaved changes: for the
        # title bar, and for its own prompt when its window is closed.
        _schedule_restored_dirty(_load_generation)
    if restore_legacy_view and not bpy.app.background:
        generation = _load_generation

        def restore_after_load():
            if generation == _load_generation and _active is tab:
                _restore_tab_view(tab)
            return None

        # Native Open can reset Local Collections after load_post.
        bpy.app.timers.register(restore_after_load, first_interval=0.0)
    _sync_manifest()
    _redraw_topbar()


_geometry_changed = False


@persistent
def _mark_touched(_scene=None, depsgraph=None):
    # Any re-evaluation of the scene or change of frame, including edits made
    # from scripts that Blender does not count as unsaved changes.
    global _touched, _geometry_changed
    _touched = True
    # A script can change vertices without pushing Undo. Notice an update
    # to the mesh itself, without hashing every vertex or treating selection,
    # camera navigation or a modifier evaluation as mesh edits.
    if (not _geometry_changed and not _walking and _settled_signature is not None
            and depsgraph is not None and depsgraph.id_type_updated("MESH")):
        _geometry_changed = any(isinstance(change.id, bpy.types.Mesh) and change.is_updated_geometry
                                for change in depsgraph.updates)


def _evaluate_pending():
    # Evaluate every window's scene now, as the next pass of the main loop
    # would, so the update callbacks for changes already made run here.
    manager = bpy.context.window_manager
    for window in (manager.windows if manager is not None else ()):
        try:
            with bpy.context.temp_override(window=window):
                bpy.context.evaluated_depsgraph_get()
        except (AttributeError, ReferenceError, RuntimeError, TypeError):
            pass


def _props_digest(owner):
    try:
        return hash(repr(owner.id_properties_ensure().to_dict()))
    except (AttributeError, RuntimeError, TypeError, ValueError):
        return hash(tuple(owner.keys()))


def _content_signature():
    """A fingerprint of the changes Blender reports through no update at all.

    Scripts can set custom properties (`obj["key"] = value`), write to texts,
    and add datablocks without an undo step, a modified flag or a scene
    update. Supplement Blender’s own signals for common direct writes."""
    counts = []
    props = [bpy.data.use_autopack]
    for collection in _datablock_collections():
        items = getattr(bpy.data, collection)
        counts.append(len(items))
        for data in items:
            props.append(data.name)
            if collection == "objects" and data.animation_data is None:
                rotation = (data.rotation_quaternion if data.rotation_mode == "QUATERNION" else
                            data.rotation_axis_angle if data.rotation_mode == "AXIS_ANGLE" else data.rotation_euler)
                props.append((tuple(data.location), tuple(rotation), tuple(data.scale)))
            elif collection == "scenes":
                render = data.render
                props.append((data.camera.name if data.camera else None, render.engine, render.filepath,
                              render.resolution_x, render.resolution_y, render.resolution_percentage))
            elif collection == "cameras" and data.animation_data is None:
                props.append((data.type, data.lens, data.shift_x, data.shift_y, data.ortho_scale,
                              data.clip_start, data.clip_end))
            elif collection == "materials" and data.animation_data is None:
                props.append((tuple(data.diffuse_color), data.roughness, data.metallic))
            elif collection == "worlds" and data.animation_data is None:
                props.append(tuple(data.color))
            if data.keys():
                props.append((collection, data.name, _props_digest(data)))
            if collection == "objects" and data.type == "ARMATURE" and data.pose is not None:
                for bone in data.pose.bones:
                    if bone.keys():
                        props.append((data.name, bone.name, _props_digest(bone)))
    texts = tuple((text.name, hash(text.as_string())) for text in bpy.data.texts)
    return tuple(counts), hash(tuple(props)), texts


def _settle_now():
    """Treat what is on screen as exactly what Project Tabs just loaded.

    Loading evaluates the scene, and so does what follows it here: objects
    saved in Edit Mode, the restored view, local view. None of that is a
    change, so it is evaluated before the slate is wiped. Any change after
    this point counts, however soon it comes."""
    global _touched, _settled_signature, _geometry_changed
    _evaluate_pending()
    _geometry_changed = False
    _touched = False
    _settled_signature = _content_signature()


_loading_flags = None


def _watch_load_flags(generation, managed):
    # The notifier that clears Blender's file flag runs after load_post. In a
    # burst of switches that flag can still describe the previous project.
    global _loading_flags
    _loading_flags = None
    if not managed or bpy.app.background:
        return
    _loading_flags = generation

    def finish():
        global _loading_flags, _history_changed
        if generation == _load_generation and _loading_flags == generation:
            _loading_flags = None
            # An undo push made in the very same event as the load can have
            # its dirty flag cleared by that same notifier.
            if _native_can(-1):
                _history_changed = True
        return None

    bpy.app.timers.register(finish, first_interval=0.0)


def _file_modified():
    if _loading_flags == _load_generation:
        return _native_can(-1)
    return bpy.data.is_dirty


def _blender_modified():
    # Blender's own unsaved-changes flag, apart from the one Project Tabs set
    # for a tab that came back with unsaved changes. Changes made after that
    # still show up as undo steps or scene updates.
    return _file_modified() and _tagged != _load_generation


def _untouched_since_load():
    if (_touched or _geometry_changed or _history_changed or _blender_modified()
            or _native_can(-1) or _images_have_edits()):
        return False
    return _settled_signature is not None and _content_signature() == _settled_signature


def _leave_active(source, dirty, *, undo=True):
    """Record the project being left. Returns how many undo steps were walked back."""
    _check_project_settings()
    source.autopack = bpy.data.use_autopack
    stale = _original_changed(source)
    if stale and not dirty:
        # Nothing unsaved, and the file on disk is newer. There is nothing to
        # protect, so the tab simply reopens that file.
        _clear_draft(source)
        _discard_states(source.undo_states)
        _discard_states(source.redo_states)
        return 0
    if (not dirty or _resumed_from is not None) and _untouched_since_load():
        if (_resumed_from is not None and source.draft_path
                and _resumed_from == (source.draft_path, source.draft_stamp)
                and _file_stamp(source.draft_path, follow_symlinks=False) == source.draft_stamp):
            # Nothing happened since this tab came forward. Its working copy
            # still holds exactly what is on screen, so nothing is written.
            return 0
        if source.path and not dirty and _resumed_from is None:
            # Opened from its file and only looked at: the file is the working copy.
            _clear_draft(source)
            return 0
    if stale:
        # Something else rewrote the file while it had unsaved changes. Keep
        # those changes; coming back opens them as a Conflict tab beside the
        # newer file. Its undo steps belonged to the old file.
        _discard_states(source.undo_states)
        _discard_states(source.redo_states)
        _snapshot_active(dirty=dirty, stale_ok=True)
        return 0
    # When this visit started from the tab's working copy, that file is the
    # state at the bottom of Blender's undo history. Hand it to the undo
    # states rather than deleting it and writing the same thing again.
    base = None
    if undo and source.draft_path and _resumed_from == (source.draft_path, source.draft_stamp):
        base = (source.draft_path, source.draft_stamp, source.draft_orphans)
    if not undo and not _history_pristine():
        # This visit's own steps are not kept, so steps kept on earlier visits
        # no longer lead back from the state being saved now. Undo never skips.
        _discard_states(source.undo_states)
        _discard_states(source.redo_states)
    _snapshot_active(dirty=dirty, keep_previous=base is not None)
    return _capture_undo_states(source, base) if undo else 0


def _history_pristine():
    # Undo history is exactly where the last load left it.
    return not (_history_changed or _blender_modified() or _native_can(-1) or _native_can(1))


def _tag_modified():
    """Set Blender's own unsaved-changes flag without adding an undo step.

    Blender marks a file modified at the start of every undo push, and only
    then checks its Undo Steps preference. With that briefly at 0, the push
    marks the file and stops there, so Ctrl+Z still reaches the steps kept
    from before a switch. Returns whether the flag is now set."""
    global _tagged, _walking, _history_changed
    if bpy.data.is_dirty:
        return True
    if not bpy.ops.ed.undo_push.poll():
        return False
    preferences = bpy.context.preferences
    edit = preferences.edit
    steps, preferences_dirty = edit.undo_steps, preferences.is_dirty
    could_undo = _native_can(-1)
    try:
        edit.undo_steps = 0
        bpy.ops.ed.undo_push(message="Unsaved Project Tab")
    finally:
        edit.undo_steps = steps
        preferences.is_dirty = preferences_dirty
    if _native_can(-1) and not could_undo:
        # This version of Blender added a step after all. Take it back.
        changed, _walking = _history_changed, True
        try:
            _native_step(-1)
        finally:
            _walking = False
            _history_changed = changed
    # Only where Blender records every change as an undo step can its flag be
    # set aside for telling whether the user changed something since.
    if steps > 0 and edit.use_global_undo:
        _tagged = _load_generation
    return bpy.data.is_dirty


def _modal_running():
    manager = bpy.context.window_manager
    try:
        return any(window.modal_operators for window in manager.windows)
    except (AttributeError, ReferenceError):
        return False


def _schedule_restored_dirty(generation):
    attempts = [0]

    def mark_dirty():
        if generation != _load_generation or not _recovered or bpy.data.is_dirty:
            return None
        manager = bpy.context.window_manager
        windows = [window for window in manager.windows if window.parent is None] if manager else []
        if not windows:
            return None
        if _modal_running() or manager.is_interface_locked:
            # Never in the middle of a brush stroke or another tool: they
            # start an undo step of their own that this must not touch.
            attempts[0] += 1
            return 0.25 if attempts[0] < 40 else None
        try:
            with bpy.context.temp_override(window=windows[0]):
                _tag_modified()
        except (RuntimeError, TypeError, ReferenceError) as error:
            print(f"Project Tabs could not mark the project as unsaved: {error}")
        return None

    # Blender clears the flag itself as it finishes the load, a moment later.
    bpy.app.timers.register(mark_dirty, first_interval=0.1)


@persistent
def _save_post(filepath):
    global _active, _recovered, _history_changed, _touched, _settled_signature, _resumed_from, _tagged

    global _loading_flags, _geometry_changed

    # Save Copy leaves this native path unchanged. Save As updates it.
    path = _project_path(bpy.data.filepath)
    if not path or not _same_path(_project_path(filepath), path):
        return
    _visited_project_paths.add(path)
    _recovered = False
    _history_changed = False
    _tagged = None
    _loading_flags = None
    # The file now holds what is on screen.
    _geometry_changed = False
    _touched = False
    _settled_signature = _content_signature()
    _resumed_from = None
    if _active is None:
        return
    # A native file save can leave paint unsaved. Keep the previous copy
    # for manual recovery, but never relabel stale data as the current save.
    _clear_draft(_active, preserve=_active.draft_dirty and _images_have_edits())
    if not _same_path(_active.path, path):
        _drop_view_reader(_active)
        _active.pending_view = None
        # Kept undo steps reopen at the old save path.
        _discard_states(_active.undo_states)
        _discard_states(_active.redo_states)

    tab = _find(path)
    if tab is not None and tab is not _active:
        # That tab's undo steps led to the file that was just replaced.
        _discard_states(tab.undo_states)
        _discard_states(tab.redo_states)
        if tab.draft_dirty:
            # The native Save As has already replaced the original. Keep
            # the displaced draft visible without reusing its save target.
            tab.recovery_only = True
        else:
            _clear_draft(tab, preserve=True)
            # Save As belongs to the writer. Never adopt the destination's
            # camera, workspace, cached reader, nickname or tab identity.
            _drop_view_reader(tab)
            _tabs.remove(tab)
    _active.path = path
    _active.untitled_root = ""
    _active.file_stamp = _file_stamp(path)
    _sync_manifest()
    _redraw_topbar()


def _stash_session():
    # Updating or re-enabling the add-on reloads this module. Hand the open
    # tabs to the next copy instead of dropping them.
    holder = sys.modules.setdefault(_SESSION_KEY, types.ModuleType(_SESSION_KEY))
    holder.state = {
        "pid": os.getpid(),
        "directory": _draft_directory,
        "lock": _session_lock,
        "active": _active.tab_id if _active is not None else "",
        "recovered": _recovered,
        "history_changed": _history_changed,
        "visited": sorted(_visited_project_paths),
        "tabs": [
            {
                "path": tab.path, "nickname": tab.nickname, "file_stamp": tab.file_stamp,
                "draft_path": tab.draft_path, "draft_stamp": tab.draft_stamp, "draft_dirty": tab.draft_dirty,
                "draft_orphans": sorted(tab.draft_orphans), "recovery_only": tab.recovery_only,
                "untitled_root": tab.untitled_root,
                "autopack": tab.autopack, "tab_id": tab.tab_id, "views": tab.views, "pending_view": tab.pending_view,
            }
            for tab in _tabs
        ],
    }


def _adopt_session():
    global _active, _recovered, _history_changed, _draft_directory, _load_generation, _touched, _resumed_from
    global _settled_signature, _session_lock

    holder = sys.modules.pop(_SESSION_KEY, None)
    state = getattr(holder, "state", None)
    if not isinstance(state, dict) or state.get("pid") != os.getpid():
        return False
    directory = state.get("directory", "")
    if directory and os.path.isdir(directory) and isinstance(state.get("lock"), int):
        # The previous copy of this module still holds the session's lock.
        _session_lock = state["lock"]
        _draft_directory = directory
    current = _project_path(bpy.data.filepath)
    tabs = []
    active = None
    try:
        for entry in state["tabs"]:
            tab = Project(
                entry["path"], nickname=entry["nickname"], file_stamp=entry["file_stamp"],
                draft_path=entry["draft_path"], draft_stamp=entry["draft_stamp"],
                draft_dirty=entry["draft_dirty"],
                draft_orphans=frozenset(tuple(item) for item in entry["draft_orphans"]),
                recovery_only=entry["recovery_only"], tab_id=entry["tab_id"],
                untitled_root=entry.get("untitled_root", ""),
                autopack=entry.get("autopack"), views=entry.get("views"), pending_view=entry.get("pending_view"),
            )
            if tab.draft_path and _file_stamp(tab.draft_path, follow_symlinks=False) != tab.draft_stamp:
                if tab.recovery_only or not tab.path:
                    continue
                _clear_draft(tab, preserve=True)
            if entry["tab_id"] != state["active"] and not (tab.path or tab.draft_path):
                # An Untitled tab whose clean copy was cleaned up has nothing to open.
                continue
            if entry["tab_id"] == state["active"]:
                if tab.recovery_only or not _same_path(tab.path, current):
                    # Another project was opened while the add-on was off. A
                    # tab without a working copy has nothing to come back to.
                    if not (tab.path or tab.draft_path):
                        continue
                else:
                    active = tab
            tabs.append(tab)
    except (KeyError, TypeError, ValueError):
        return False
    if not tabs:
        return False
    _tabs[:] = tabs
    _visited_project_paths.update(state.get("visited", ()))
    if directory and os.path.isdir(directory):
        _draft_directory = directory
    if active is None:
        return False
    _active = active
    _recovered = bool(state.get("recovered"))
    _history_changed = bool(state.get("history_changed"))
    _load_generation += 1
    _touched = True
    _settled_signature = None
    _resumed_from = None
    return True


def _initialize():
    if _active is None:
        if _adopt_session():
            # Disabling sealed the list. The same tabs are live again.
            _sync_manifest()
        else:
            _load_post("")


@persistent
def _mark_history_changed(_scene):
    # Blender can keep a clean file flag after undoing or redoing saved edits.
    global _history_changed
    if not _walking:
        _history_changed = True


def _project_has_edits():
    return _recovered or _history_changed or _geometry_changed or _file_modified()


def _images_have_edits():
    images = bpy.data.images
    # Avoid wrapping every Image in Python on every header redraw. Read the
    # actual flags every time, including for paint operations with no undo.
    if len(images) >= 64:
        try:
            flags = bytearray(len(images))
            images.foreach_get("is_dirty", memoryview(flags).cast("?"))
            return any(flags)
        except (AttributeError, TypeError, ValueError, RuntimeError):
            pass
    return any(image.is_dirty for image in images)


def _blender_sees_edits():
    # What Blender's own quit prompt goes by.
    return bpy.data.is_dirty or _images_have_edits()


def _active_unsaved():
    # Called at action boundaries, outside the header redraw path. Include
    # script changes that bypass Blender's undo and dirty notifications.
    return (_project_has_edits() or _images_have_edits()
            or (_settled_signature is not None and _content_signature() != _settled_signature))


def _tab_unsaved(tab):
    if tab.recovery_only:
        return False
    return _active_unsaved() if tab is _active else tab.draft_dirty


def _unsaved_tabs():
    pending = [tab for tab in _tabs if tab is not _active and _tab_unsaved(tab)]
    if _active is not None and _active_unsaved():
        pending.insert(0, _active)
    return pending


def _save_catalogs(context):
    # Blender drops pending asset catalog edits when it loads another file,
    # and only an open Asset Browser can tell whether there are any.
    if not bpy.data.filepath:
        return False
    for window in context.window_manager.windows:
        screen = window.screen
        if screen is None:
            continue
        for area in screen.areas:
            if area.type != "FILE_BROWSER" or area.ui_type != "ASSETS":
                continue
            try:
                with context.temp_override(window=window, area=area):
                    if bpy.ops.asset.catalogs_save.poll():
                        bpy.ops.asset.catalogs_save()
                        return True
            except (RuntimeError, TypeError):
                continue
    return False


def _original_changed(tab):
    return bool(tab.path) and (tab.file_stamp is None or _file_stamp(tab.path) != tab.file_stamp)


def _refresh_stale_tab(tab):
    """Deal with a background tab whose project file was rewritten by something else.

    Returns the tab to load and whether a Conflict tab was set aside.
    """
    if not tab.draft_path or tab.recovery_only or not _original_changed(tab) or not os.path.isfile(tab.path):
        return tab, False
    _discard_states(tab.undo_states)
    _discard_states(tab.redo_states)
    if not tab.draft_dirty:
        # Nothing unsaved to protect. Load the newer file.
        _clear_draft(tab)
        return tab, False
    # Never merge silently. The newer file opens, and the unsaved state stays
    # available beside it.
    tab.recovery_only = True
    editable = Project(tab.path, nickname=tab.nickname)
    _tabs.insert(_tabs.index(tab), editable)
    return editable, True


def _can_change(context):
    return context.window is not None and not context.window_manager.is_interface_locked


def _load(path, mode):
    # Tab navigation keeps the current windows and workspaces. A saved
    # project or startup file can contain windows on other monitors.
    if path:
        return bpy.ops.wm.open_mainfile(
            mode, filepath=path, display_file_selector=False, load_ui=False, use_scripts=_trusted(path)
        )
    return bpy.ops.wm.read_homefile(mode, load_ui=False)


def _remember_tab_view():
    if _active is not None and not bpy.app.background:
        try:
            job = _view_jobs.get(_active.tab_id)
            if job is not None and job.baseline == _view_state.signature(bpy.context):
                # The temporary framing on a first visit is not the tab's
                # camera. A quick switch must leave the saved view eligible
                # to finish in the background or be read again on return.
                views = _finish_view_reader(_active)
                if views:
                    _active.views = views
                elif views is None and job.path and job.stamp is not None:
                    _active.pending_view = job.path, job.stamp
                return
            _drop_view_reader(_active)
            _active.pending_view = None
            _active.views = _view_state.capture(bpy.context)
        except (AttributeError, ReferenceError, RuntimeError, TypeError, ValueError) as error:
            print(f"Project Tabs could not remember the departing view: {error}")


def _start_view_reader(tab):
    # The saved 3D view is read by a second Blender while this one loads the
    # project, so a first visit never waits for it.
    if tab.views is not None or tab.tab_id in _view_jobs or bpy.app.background:
        return
    if _view_jobs and _active is not tab:
        # Let the currently visible tab keep its reader until the new file
        # actually opens. A failed switch must not strand its placeholder.
        return
    # A reader loads an entire .blend. Rapidly opening several files must
    # never create an unbounded set of concurrent Blender processes.
    for tab_id in list(_view_jobs):
        _view_jobs.pop(tab_id).close()
    path = tab.draft_path or tab.path or _view_state.startup_file()
    if tab.pending_view is not None:
        original, expected = tab.pending_view
        if _file_stamp(original) == expected:
            path = original
        else:
            tab.pending_view = None
    if not path:
        # Factory Untitled has no saved file or custom views to read.
        tab.views = []
        return
    stamp = _file_stamp(path)
    job = _view_state.SavedViewReader(path)
    job.stamp = stamp
    _view_jobs[tab.tab_id] = job


def _drop_view_reader(tab):
    job = _view_jobs.pop(tab.tab_id, None)
    if job is not None:
        job.close()


def _finish_view_reader(tab, wait=0.0):
    job = _view_jobs.get(tab.tab_id)
    if job is None:
        return []
    views = job.poll(wait)
    if views is None:
        return None
    del _view_jobs[tab.tab_id]
    tab.pending_view = None
    if job.path and (job.stamp is None or _file_stamp(job.path) != job.stamp):
        return []
    return views


def _poll_view_readers():
    global _touched, _geometry_changed
    for tab_id, job in list(_view_jobs.items()):
        tab = _find("", tab_id)
        if tab is None or tab not in _tabs or tab.views is not None:
            # The tab was closed or its live view was already remembered.
            _view_jobs.pop(tab_id).close()
            continue
        views = _finish_view_reader(tab)
        if views is None:
            continue
        try:
            if (tab is _active and job.baseline is not None
                    and job.baseline != _view_state.signature(bpy.context)):
                # An orbit, a local camera switch or even just a change of
                # camera zoom/offset made after opening beats the saved view.
                tab.views = _view_state.capture(bpy.context)
                continue
            tab.views = views
            # Only move the viewport if the user has not navigated meanwhile.
            # Without a saved view, the scene framed on arrival stays as it is.
            if views and tab is _active and job.baseline is not None:
                # Restoring a view can re-evaluate the scene (local view,
                # collections hidden in this viewport). Keep what was already
                # known about real changes, and add nothing for this.
                touched = _touched
                _evaluate_pending()
                touched = touched or _touched
                geometry = _geometry_changed
                _view_state.restore(bpy.context, views)
                _evaluate_pending()
                _touched, _geometry_changed = touched, geometry
        except (AttributeError, ReferenceError, RuntimeError, TypeError, ValueError) as error:
            print(f"Project Tabs could not restore the saved view: {error}")
    return 0.1 if _view_jobs else None


def _restore_tab_view(tab):
    if bpy.app.background:
        return
    try:
        if tab.views is None:
            _start_view_reader(tab)
            # Never block Blender on a second Blender's startup or disk I/O.
            views = _finish_view_reader(tab)
            if views is None:
                _view_state.restore(bpy.context, [])
                _view_jobs[tab.tab_id].baseline = _view_state.signature(bpy.context)
                if not bpy.app.timers.is_registered(_poll_view_readers):
                    bpy.app.timers.register(_poll_view_readers, first_interval=0.1, persistent=True)
                return
            tab.views = views
        _view_state.restore(bpy.context, tab.views)
    except (AttributeError, KeyError, ReferenceError, RuntimeError, TypeError, ValueError) as error:
        # A UI restore is optional. The newly loaded project and its draft
        # still belong to the selected tab if a viewport cannot be restored.
        _drop_view_reader(tab)
        print(f"Project Tabs could not restore the selected view: {error}")


def _load_tab(tab, *, remember=True):
    global _legacy_view_request
    _legacy_view_request = None
    _clear_load_notice()
    _check_project_settings()
    if remember:
        _remember_tab_view()
    _start_view_reader(tab)
    loaded = False
    try:
        with _loading_tab(tab):
            if tab.draft_path:
                result = _restore_draft(tab)
            else:
                result = _load(tab.path, "EXEC_DEFAULT")
        if "FINISHED" in result:
            if _active is not tab:
                raise RuntimeError("Blender loaded a different project than expected. Check the active project before saving.")
            loaded = True
            _restore_tab_view(tab)
            _settle_now()
        return result
    finally:
        if not loaded:
            _drop_view_reader(tab)


def _load_with_save_prompt(context, path):
    preferences = context.preferences
    view = preferences.view
    if view.use_save_prompt:
        return _load_legacy_tab(path)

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
        return _load_legacy_tab(path)
    finally:
        if restore in load_pre:
            load_pre.remove(restore)
        restore()


def _load_legacy_tab(path):
    global _legacy_view_request
    _remember_tab_view()
    # The native Save/Discard dialog can finish opening the file after this
    # operator returns. A tab load keeps these windows. A later native Open
    # with Load UI replaces their Blender records and uses the file's own view.
    windows = tuple(window.as_pointer() for window in bpy.context.window_manager.windows if window.parent is None)
    _legacy_view_request = path, _load_generation, windows
    try:
        result = _load(path, "INVOKE_DEFAULT")
    except RuntimeError:
        _legacy_view_request = None
        raise
    if not result.intersection({"INTERFACE", "RUNNING_MODAL"}):
        _legacy_view_request = None
    return result


def _validate_path(operator, path):
    if not _native_path_fits(path):
        operator.report({"ERROR"}, "This project path is too long for Blender to open safely.")
        return False
    if not path.lower().endswith(".blend") or not os.path.isfile(path):
        _tell(operator, "ERROR", f"Blender project not found: {path}")
        return False
    return True


# ---------------------------------------------------------------------------
# Questions and messages. They are Blender dialogs laid out like Blender's own
# "Save changes before closing?", and they stay open until answered. A button
# only records the answer. What follows (saving, loading another project) runs
# a moment later from Blender's main loop, after the dialog has closed: a file
# loaded while a dialog's button is still being handled would pull the dialog
# out from under Blender.


@dataclass(eq=False)
class _Dialog:
    title: str
    lines: tuple = ()
    question: bool = False
    # Called as on_answer(context, "SAVE" | "DISCARD" | "CANCEL").
    on_answer: object = None
    save_text: str = "Save"
    token: str = field(default_factory=lambda: uuid4().hex)
    generation: int = 0
    choice: str = ""


def _main_window_override(context):
    """A window, area and region to run Blender commands in from a timer."""
    manager = context.window_manager
    window = context.window or next((win for win in manager.windows if win.parent is None), None)
    if window is None or window.screen is None:
        return None
    areas = window.screen.areas
    area = next((item for item in areas if item.type == "VIEW_3D"), areas[0] if areas else None)
    region = next((item for item in area.regions if item.type == "WINDOW"), None) if area else None
    return {"window": window, "area": area, "region": region}


def _show_dialog(context, dialog):
    """Open `dialog` in Blender's window. Returns False when it could not be shown."""
    dialog.generation = _load_generation
    _dialogs[dialog.token] = dialog
    result = set()
    try:
        override = {} if context.window is not None else _main_window_override(context)
        if override is not None:
            with context.temp_override(**override):
                result = bpy.ops.project_tabs.dialog("INVOKE_DEFAULT", token=dialog.token)
    except (AttributeError, ReferenceError, RuntimeError, TypeError) as error:
        print(f"Project Tabs could not show “{dialog.title}”: {error}")
    if "RUNNING_MODAL" in result:
        return True
    if not dialog.choice:
        _dialogs.pop(dialog.token, None)
    return False


def _answer(dialog, choice):
    """Record the answer to an open dialog. It is acted on once the dialog has closed."""
    if dialog.choice or _dialogs.get(dialog.token) is not dialog:
        return False
    dialog.choice = choice
    _answers.append(dialog)
    if not bpy.app.timers.is_registered(_deliver_answers):
        bpy.app.timers.register(_deliver_answers, first_interval=0.0, persistent=True)
    return True


def _deliver_answers():
    while _answers:
        dialog = _answers.pop(0)
        _dialogs.pop(dialog.token, None)
        if dialog.on_answer is None:
            continue
        # A project loaded while the question was open: it no longer applies.
        choice = dialog.choice if dialog.generation == _load_generation else "CANCEL"
        context = bpy.context
        override = _main_window_override(context)
        if override is None:
            choice = "CANCEL"
            override = {}
        try:
            with context.temp_override(**override):
                dialog.on_answer(context, choice)
        except Exception as error:
            traceback.print_exc()
            try:
                with context.temp_override(**override):
                    _popup_message(context, "Project Tabs", str(error).strip() or "Something went wrong.")
            except (RuntimeError, TypeError, ReferenceError):
                pass
    return None


def _message_lines(message, width=62):
    lines = []
    for paragraph in str(message).splitlines() or [""]:
        lines.extend(textwrap.wrap(paragraph, width) or [""])
    return tuple(lines)


def _popup_message(context, title, message):
    if not _show_dialog(context, _Dialog(title, _message_lines(message))):
        print(f"Project Tabs: {title}: {message}")


def _file_display_name(tab):
    name = os.path.basename(tab.path) if tab.path else "Untitled.blend"
    return f"{tab.nickname} ({name})" if tab.nickname else name


def _needs_save_as(tab):
    # Untitled, or its file was changed by another program: never write over it.
    return not tab.path or tab.file_stamp is None or _file_stamp(tab.path) != tab.file_stamp


def _draw_dialog(layout, dialog):
    column = layout.column(align=True)
    for line in dialog.lines:
        column.label(text=line, translate=False)
    layout.separator()
    layout.operator_context = "EXEC_DEFAULT"
    if not dialog.question:
        layout.template_popup_confirm("", text="", cancel_text="OK")
        return

    def button(where, choice, text, default=False):
        # Each button closes the dialog and records its own answer.
        properties = where.template_popup_confirm(
            PROJECT_TABS_OT_answer.bl_idname, text=text, cancel_text="", cancel_default=not default
        )
        if properties is not None:
            properties.token = dialog.token
            properties.choice = choice

    # Blender's own close prompt orders its buttons this way on each system.
    # Save is the default, so Enter saves.
    if sys.platform == "win32":
        split = layout.split(factor=0.0, align=True)
        split.scale_y = 1.2
        button(split.column(), "SAVE", dialog.save_text, default=True)
        button(split.column(), "DISCARD", "Don't Save")
        button(split.column(), "CANCEL", "Cancel")
    else:
        split = layout.split(factor=0.3, align=True)
        split.scale_y = 1.2
        button(split.column(), "DISCARD", "Don't Save")
        right = split.split(factor=0.1, align=True)
        right.column()
        button(right.column(), "CANCEL", "Cancel")
        button(right.column(), "SAVE", dialog.save_text, default=True)


class PROJECT_TABS_OT_dialog(Operator):
    bl_idname = "project_tabs.dialog"
    bl_label = "Project Tabs"
    bl_options = {"INTERNAL"}

    token: StringProperty(options={"HIDDEN", "SKIP_SAVE"})

    def invoke(self, context, _event):
        dialog = _dialogs.get(self.token)
        if dialog is None:
            return {"CANCELLED"}
        return context.window_manager.invoke_props_dialog(self, width=440, title=dialog.title)

    def draw(self, _context):
        dialog = _dialogs.get(self.token)
        if dialog is not None:
            _draw_dialog(self.layout, dialog)

    def execute(self, _context):
        # Only reached where no dialog can be shown, as in Blender's background mode.
        dialog = _dialogs.get(self.token)
        if dialog is not None:
            print(f"Project Tabs: {dialog.title} {' '.join(dialog.lines)}".rstrip())
            _answer(dialog, "CANCEL")
        return {"CANCELLED"}

    def cancel(self, _context):
        # Every way of closing the dialog ends here: Esc, a click outside it, and
        # the buttons too, after they recorded their answer.
        dialog = _dialogs.get(self.token)
        if dialog is not None:
            _answer(dialog, "CANCEL")


class PROJECT_TABS_OT_answer(Operator):
    bl_idname = "project_tabs.answer"
    bl_label = "Answer"
    bl_options = {"INTERNAL"}

    token: StringProperty(options={"HIDDEN", "SKIP_SAVE"})
    choice: EnumProperty(
        items=(("SAVE", "Save", "Save the project first"), ("DISCARD", "Don't Save", "Go on without saving"),
               ("CANCEL", "Cancel", "Stop here and keep working")),
        options={"HIDDEN", "SKIP_SAVE"},
    )

    @classmethod
    def description(cls, _context, properties):
        return {
            "DISCARD": "Go on without saving this project's changes",
            "CANCEL": "Stop here and keep working. Nothing is closed",
        }.get(properties.choice, "Save this project's changes first")

    def execute(self, _context):
        dialog = _dialogs.get(self.token)
        return {"FINISHED"} if dialog is not None and _answer(dialog, self.choice) else {"CANCELLED"}


_ACTIONS = (
    ("ASK", "Ask", "Ask what to do with unsaved changes"),
    ("SAVE", "Save", "Save unsaved changes first"),
    ("DISCARD", "Don't Save", "Continue without saving"),
    ("CANCEL", "Cancel", "Leave everything as it is"),
)


class _DiscardConfirmation:
    """The Save/Discard confirmation for Blender versions before 5.2."""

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


def _tell(operator, level, message):
    operator.report({level}, message)
    if _report_sink is not None and level != "INFO":
        _report_sink.append(message)


class _ProjectTransition(_DiscardConfirmation):
    @classmethod
    def poll(cls, context):
        return _can_change(context)

    def _run(self, context, tab, event=None):
        if _active is None:
            _tell(self, "WARNING", "Project Tabs is still starting. Try the tab again.")
            return {"CANCELLED"}
        if _review_busy():
            _tell(self, "WARNING", "Project Tabs is still saving. Try again in a moment.")
            return {"CANCELLED"}
        if tab is _active:
            return {"FINISHED"}
        if not _can_suspend():
            return self._run_legacy(context, tab, event)
        source = _active
        tab, notice = _settle_lost_draft(tab)
        if notice:
            _tell(self, "WARNING", notice)
        if tab is None:
            return {"CANCELLED"}
        stale = tab
        tab, set_aside = _refresh_stale_tab(tab)
        if set_aside:
            _tell(
                self, "WARNING",
                f"{tab.label} changed on disk. The newer file is open, and this tab's unsaved "
                f"state is kept as a Conflict tab.",
            )
        try:
            if tab.draft_path:
                _check_draft(tab)
            if _save_catalogs(context):
                self.report({"INFO"}, "Saved pending asset catalog changes")
            dirty = _active_unsaved()
            changed_underneath = dirty and _original_changed(source)
            # The view is remembered before undo history is walked back, which
            # can change what the windows show.
            _remember_tab_view()
            # Opening a project replaces an untouched Untitled tab, as most
            # editors do. Everything else keeps its working state, in any mode
            # and with unsaved image edits included.
            rewound = 0
            if tab in _tabs or source.path or source.draft_path or dirty:
                rewound = _leave_active(source, dirty)
            try:
                result = _load_tab(tab, remember=False)
            finally:
                if _active is source:
                    _replay_undo_history(source, rewound)
        except (OSError, RuntimeError) as error:
            if set_aside and _active is not tab:
                # The newer file did not open. Leave the tab as it was.
                if tab in _tabs:
                    _tabs.remove(tab)
                stale.recovery_only = False
            _tell(self, "ERROR", str(error))
            return {"CANCELLED"}
        finally:
            _sync_manifest()
        if "FINISHED" in result:
            _take_load_notice(self)
        if changed_underneath and "FINISHED" in result:
            _tell(
                self, "WARNING",
                f"{source.file_label} was changed on disk by another program while it had unsaved "
                f"changes. They are kept and open as a Conflict tab when you return to it.",
            )
        return {"CANCELLED"} if "CANCELLED" in result else {"FINISHED"}

    def _run_legacy(self, context, tab, event):
        use_save_prompt = context.preferences.view.use_save_prompt
        if event is not None:
            self.discard_confirmed = False
        _save_catalogs(context)
        if self.discard_confirmed:
            if not self._discard_matches_project():
                return {"CANCELLED"}
        else:
            lines = ()
            if _images_have_edits():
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
        try:
            if self.discard_confirmed:
                result = _load_tab(tab)
            else:
                result = _load_with_save_prompt(context, tab.path)
        except (OSError, RuntimeError) as error:
            self.report({"ERROR"}, str(error))
            return {"CANCELLED"}
        # Blender owns any native Save/Discard/Cancel popup and its continuation.
        return {"CANCELLED"} if "CANCELLED" in result else {"FINISHED"}


def _tab_tooltip(tab, state=None):
    path = tab.path or "Untitled project"
    if tab.recovery_only:
        return f"{path}\n{_recovery_instructions(tab)}"
    if tab is _active:
        project, images = state if state is not None else (_project_has_edits(), _images_have_edits())
        if images and not project:
            return f"{path}\nUnsaved image edits. Use Image > Save All Images to write them."
        unsaved = project or images
    else:
        unsaved = tab.draft_dirty
    if unsaved:
        return f"{path}\nUnsaved changes. They stay with this tab until you save."
    return path


class PROJECT_TABS_OT_switch(_ProjectTransition, Operator):
    bl_idname = "project_tabs.switch"
    bl_label = "Switch Project Tab"
    bl_description = "Switch to this project, exactly as you left it"
    bl_options = {"INTERNAL"}

    filepath: StringProperty(subtype="FILE_PATH", options={"HIDDEN", "SKIP_SAVE"})
    tab_id: StringProperty(options={"HIDDEN", "SKIP_SAVE"})

    @classmethod
    def description(cls, _context, properties):
        tab = _find(properties.filepath, properties.tab_id)
        return _tab_tooltip(tab) if tab is not None else properties.filepath or "Untitled project"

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
        if tab.recovery_only:
            _tell(self, "WARNING", _recovery_instructions(tab))
            return {"CANCELLED"}
        if not tab.draft_path and not _validate_path(self, tab.path):
            return {"CANCELLED"}
        return self._run(context, tab, event)


class PROJECT_TABS_OT_cycle(_ProjectTransition, Operator):
    bl_idname = "project_tabs.cycle"
    bl_label = "Cycle Project Tabs"
    bl_description = "Switch to the next or previous project tab"

    direction: EnumProperty(
        name="Direction",
        items=(("NEXT", "Next", "Switch to the tab on the right"),
               ("PREVIOUS", "Previous", "Switch to the tab on the left")),
        options={"SKIP_SAVE"},
    )

    def invoke(self, context, event):
        return self._cycle(context, event)

    def execute(self, context):
        return self._cycle(context)

    def _cycle(self, context, event=None):
        tabs = [tab for tab in _tabs if not tab.recovery_only]
        if _active not in tabs or len(tabs) < 2:
            return {"CANCELLED"}
        step = 1 if self.direction == "NEXT" else -1
        tab = tabs[(tabs.index(_active) + step) % len(tabs)]
        if not tab.draft_path and not _validate_path(self, tab.path):
            return {"CANCELLED"}
        return self._run(context, tab, event)


# ---------------------------------------------------------------------------
# Pressing a tab. Blender's header buttons cannot be dragged, but its row
# buttons act the moment the mouse goes down. A tab is one of those: the press
# starts a short modal operator that turns it into a click (switch) or, once
# the pointer travels, a drag (reorder).


def _switch_job(window, tab_id):
    """Switch tabs from the main loop, outside any operator or interface handler."""

    try:
        pointer = window.as_pointer()
    except (AttributeError, ReferenceError):
        pointer = 0

    def run():
        global _report_sink
        tab = _find("", tab_id)
        manager = bpy.context.window_manager
        if tab is None or tab is _active or manager is None or manager.is_interface_locked:
            return None
        target = next((item for item in manager.windows if item.as_pointer() == pointer), None)
        if target is None:
            target = next((item for item in manager.windows if item.parent is None), None)
        if target is None:
            return None
        messages = _report_sink = []
        try:
            with bpy.context.temp_override(window=target):
                bpy.ops.project_tabs.switch("INVOKE_DEFAULT", tab_id=tab_id)
                if messages:
                    _popup_message(bpy.context, "Project Tabs", messages[-1])
        except RuntimeError as error:
            text = messages[-1] if messages else str(error).strip().removeprefix("Error: ")
            try:
                with bpy.context.temp_override(window=target):
                    _popup_message(bpy.context, "Project Tabs", text)
            except (RuntimeError, TypeError):
                print(f"Project Tabs: {text}")
        finally:
            _report_sink = None
        return None

    return run


def _defer_switch(window, tab):
    # A file load frees the operator that asks for it when that operator is
    # modal, so the load waits for the next pass of Blender's main loop.
    if tab is not _active:
        bpy.app.timers.register(_switch_job(window, tab.tab_id), first_interval=0.0)


def _refresh_strip(area=None):
    # Drawing the tabs from the other of two identical properties makes Blender
    # drop the pressed button's state instead of carrying it to the next redraw.
    global _strip_flip
    _strip_flip ^= 1
    if area is not None:
        area.tag_redraw()
    else:
        _redraw_topbar()


@dataclass
class _Drag:
    tab: Project
    origin: int
    first: int
    last: int

    def order(self):
        return tuple(t.number for t in _tabs[self.first:self.last + 1])


class _HeaderMotion(_tab_motion.Motion):
    def __init__(self, drag, seconds, region):
        super().__init__(drag.order(), drag.tab.number, seconds)
        self.region = region
        # Freeze displayed labels during this gesture, including duplicate
        # names and dirty markers. Avoid scanning project images per frame.
        _strip_rebuild()
        self.titles = {number: title for _, title, _, number in _strip_items[drag.first:drag.last + 1]}


def _stop_motion():
    global _motion
    if bpy.app.timers.is_registered(_motion_tick):
        bpy.app.timers.unregister(_motion_tick)
    _motion = None


def _motion_tick():
    # Invalidate only the header that owns the gesture. No timer is needed
    # while the pointer is still and the other tabs have reached their slots.
    global _motion
    if _motion is not None:
        try:
            _motion.region.tag_redraw()
        except (ReferenceError, RuntimeError):
            pass
        else:
            if _motion.moving(time.monotonic()):
                return 1.0 / 90
            if not _motion.released:
                return None
    _motion = None
    _redraw_topbar()
    return None


def _animate_strip():
    if not bpy.app.timers.is_registered(_motion_tick):
        bpy.app.timers.register(_motion_tick, first_interval=0.0)


def _drag_begin(tab, region=None, bounds=None):
    global _drag, _motion
    _stop_motion()
    index = _tabs.index(tab)
    start, count = bounds or _strip_window
    if not (count and start <= index < start + count):
        start, count = 0, len(_tabs)
    # A tab moves among the tabs that are on screen.
    _drag = _Drag(tab, index, start, min(start + count, len(_tabs)) - 1)
    if region is not None and not bpy.app.background:
        seconds = _addon_setting("slide_ms", _SLIDE_MS) / 1000.0
        if seconds > 0.0:
            _motion = _HeaderMotion(_drag, seconds, region)


def _drag_move(steps):
    """Follow the pointer. Returns True when the tab changed places."""
    if _drag is None or _drag.tab not in _tabs:
        return False
    pointer = max(_drag.first, min(_drag.last, _drag.origin + steps))
    source = _tabs.index(_drag.tab)
    # A small dead band prevents jitter at the boundary between slots.
    target = source if abs(pointer - source) < .54 else int(pointer + .5)
    if target != source:
        _tabs.insert(target, _tabs.pop(source))
    if _motion is not None:
        order = _drag.order()
        if order != _motion.order and _motion.slides.keys() != set(order):
            _stop_motion()
        else:
            _motion.follow(order, pointer - _drag.first, time.monotonic())
            _animate_strip()
    return target != source


def _drag_end(cancel=False, *, settle=False):
    global _drag, _strip_anchor
    drag, _drag = _drag, None
    if drag is not None and cancel and drag.tab in _tabs:
        _tabs.insert(min(drag.origin, len(_tabs) - 1), _tabs.pop(_tabs.index(drag.tab)))
    if settle and drag is not None and drag.tab in _tabs and _active in _tabs:
        order = drag.order()
        # When additional tabs are hidden, re-centering immediately after
        # dropping would shift the destination away from the pointer.
        _strip_anchor = (_active.number, drag.first, order)
        if _motion is not None and _motion.slides.keys() == set(order):
            _motion.release(order, time.monotonic())
            _animate_strip()
            return
    _stop_motion()


class PROJECT_TABS_OT_grab(Operator):
    bl_idname = "project_tabs.grab"
    bl_label = "Select or Move Project Tab"
    bl_description = "Click to switch to this tab. Hold and drag to move it"
    bl_options = {"INTERNAL"}

    tab_id: StringProperty(options={"HIDDEN", "SKIP_SAVE"})

    def invoke(self, context, event):
        global _grabbing
        tab = _find("", self.tab_id)
        if tab is None or context.window is None or _grabbing:
            return {"CANCELLED"}
        _stop_motion()
        self._window = context.window
        self._area = context.area
        self._region = context.region if self._area and self._area.type == "TOPBAR" else None
        self._bounds = _strip_bounds(context) if self._region is not None else None
        self._moved = False
        # Blender still holds the pressed button, waiting to start its own
        # drag-to-toggle across neighbouring buttons. Redrawing the strip from
        # the twin property releases it before any further event arrives.
        _refresh_strip(self._area)
        if event.type != "LEFTMOUSE":
            # Activated from the keyboard: there is no button to release.
            _defer_switch(self._window, tab)
            return {"FINISHED"}
        scale = max(context.preferences.system.ui_scale, 0.1)
        self._start_x = event.mouse_x
        self._step = int(_TAB_UNITS * _tab_motion.widget_unit(context.preferences.system))
        self._threshold = 5.0 * scale
        if not context.window_manager.modal_handler_add(self):
            return {"CANCELLED"}
        _grabbing = True
        return {"RUNNING_MODAL"}

    def modal(self, context, event):
        try:
            return self._follow(context, event)
        except Exception:
            # Never leave the strip thinking a tab is still held.
            PROJECT_TABS_OT_grab.cancel(self, context)
            raise

    def _follow(self, context, event):
        tab = _find("", self.tab_id)
        if tab is None or tab not in _tabs:
            return self._end(context, None, cancel=True)
        # Coalesced input may deliver the first significant motion on release.
        dropped = event.type == "LEFTMOUSE" and event.value == "RELEASE"
        if event.type in {"MOUSEMOVE", "INBETWEEN_MOUSEMOVE"} or dropped:
            offset = event.mouse_x - self._start_x
            if _drag is None and abs(offset) > self._threshold and len(_tabs) > 1:
                _drag_begin(tab, getattr(self, "_region", None), getattr(self, "_bounds", None))
                context.window.cursor_modal_set("HAND_CLOSED")
                if self._area is not None:
                    self._area.tag_redraw()
            if _drag is not None:
                changed = _drag_move(offset / self._step)
                self._moved |= changed
                if _motion is not None:
                    _motion.region.tag_redraw()
                elif changed and self._area is not None:
                    self._area.tag_redraw()
            return self._end(context, tab) if dropped else {"RUNNING_MODAL"}
        if event.type in {"ESC", "RIGHTMOUSE"} and event.value == "PRESS":
            return self._end(context, tab, cancel=True)
        if event.value == "RELEASE" and event.type in {"RET", "NUMPAD_ENTER"}:
            return self._end(context, tab)
        # A second press or a lost window means the release went missing.
        if event.type == "WINDOW_DEACTIVATE" or (event.type == "LEFTMOUSE" and event.value == "PRESS"):
            return self._end(context, tab, switch=False)
        return {"RUNNING_MODAL"}

    def _end(self, context, tab, *, cancel=False, switch=True):
        global _grabbing
        dragging = _drag is not None
        _drag_end(cancel, settle=dragging and switch and tab is not None)
        _grabbing = False
        if dragging and context.window is not None:
            context.window.cursor_modal_restore()
        _refresh_strip(self._area)
        if dragging and _motion is None:
            _redraw_topbar()
        # A press that never carried the tab to another place is a click,
        # however much the pointer wobbled.
        if switch and not cancel and not self._moved and tab is not None:
            _defer_switch(self._window, tab)
        return {"CANCELLED"} if cancel else {"FINISHED"}

    def cancel(self, _context):
        # Blender removed the operator, for example because a file loaded.
        global _grabbing
        if _drag is not None:
            try:
                self._window.cursor_modal_restore()
            except (AttributeError, ReferenceError, RuntimeError):
                pass
        _drag_end(cancel=True)
        _grabbing = False


def _keep(text):
    # Blender holds on to the strings of a dynamic enum without owning them,
    # so every string ever handed over stays alive here.
    return _strings.setdefault(text, text)


def _strip_rebuild(state=None, labels=None):
    """Refresh the tab strip's entries. `state` is (project edits, image edits) of the active tab."""
    if state is None:
        state = (_project_has_edits(), _images_have_edits())
    dirty = state[0] or state[1]
    _strip_items[:] = [
        (_keep(tab.tab_id), _keep(f"{label} *" if tab.draft_dirty or (tab is _active and dirty) else label),
         _keep(_tab_tooltip(tab, state)), tab.number)
        for tab, label in (labels if labels is not None else _tab_labels(_tabs, limit=24))
    ] or [("NONE", "", "", 0)]


def _strip_enum_items(_self, _context):
    if len(_strip_items) != len(_tabs) or any(item[3] != tab.number for item, tab in zip(_strip_items, _tabs)):
        _strip_rebuild()
    return _strip_items


def _strip_enum_get(_self):
    if _motion is not None:
        return _motion.held
    shown = _drag.tab if _drag is not None else _active
    return shown.number if shown is not None and shown in _tabs else 0


def _strip_enum_set(_self, value):
    global _pressed_tab
    _pressed_tab = next((tab.tab_id for tab in _tabs if tab.number == value), "")


def _strip_enum_update(_self, context):
    global _pressed_tab
    tab_id, _pressed_tab = _pressed_tab, ""
    tab = _find("", tab_id) if tab_id else None
    if tab is None or _grabbing or not _can_change(context):
        return
    try:
        result = bpy.ops.project_tabs.grab("INVOKE_DEFAULT", tab_id=tab_id)
    except RuntimeError:
        result = {"CANCELLED"}
    if not result.intersection({"RUNNING_MODAL", "FINISHED"}):
        # The press could not be followed. Treat it as a plain click.
        _refresh_strip(context.area)
        _defer_switch(context.window, tab)


def _strip_property():
    return EnumProperty(
        name="Project Tab",
        description="Click to switch to this project. Hold and drag to move the tab",
        items=_strip_enum_items, get=_strip_enum_get, set=_strip_enum_set, update=_strip_enum_update,
        options={"SKIP_SAVE"},
    )


class _HistoryStep:
    bl_options = {"INTERNAL"}
    _direction = -1

    @classmethod
    def poll(cls, context):
        return _history_available(context, cls._direction)

    def execute(self, _context):
        try:
            if not _history_step(self._direction):
                return {"CANCELLED"}
        except (OSError, RuntimeError) as error:
            self.report({"ERROR"}, str(error))
            return {"CANCELLED"}
        _take_load_notice(self)
        return {"FINISHED"}


class PROJECT_TABS_OT_undo(_HistoryStep, Operator):
    bl_idname = "project_tabs.undo"
    bl_label = "Undo Across Tab Switch"
    bl_description = "Step back to how this project was before you last left its tab"
    _direction = -1


class PROJECT_TABS_OT_redo(_HistoryStep, Operator):
    bl_idname = "project_tabs.redo"
    bl_label = "Redo Across Tab Switch"
    bl_description = "Step forward again after undoing across a tab switch"
    _direction = 1


class PROJECT_TABS_OT_move(Operator):
    bl_idname = "project_tabs.move"
    bl_label = "Move Project Tab"
    bl_description = "Move this tab along the tab strip"

    tab_id: StringProperty(options={"HIDDEN", "SKIP_SAVE"})
    direction: EnumProperty(
        name="Direction",
        items=(("LEFT", "Left", "Move the tab one place left"),
               ("RIGHT", "Right", "Move the tab one place right"),
               ("FIRST", "First", "Move the tab to the start"),
               ("LAST", "Last", "Move the tab to the end")),
        options={"SKIP_SAVE"},
    )

    def execute(self, _context):
        tab = _find("", self.tab_id) if self.tab_id else _active
        if tab is None or tab not in _tabs:
            return {"CANCELLED"}
        source = _tabs.index(tab)
        target = {"LEFT": source - 1, "RIGHT": source + 1, "FIRST": 0, "LAST": len(_tabs) - 1}[self.direction]
        target = max(0, min(target, len(_tabs) - 1))
        if target == source:
            return {"CANCELLED"}
        _tabs.insert(target, _tabs.pop(source))
        _sync_manifest()
        _redraw_topbar()
        return {"FINISHED"}


def _forgive_browser_updates():
    """Scene updates while Project Tabs' file browser was open are no change.

    Opening and closing the browser's window makes Blender evaluate the scene
    again. Without this, a tab left untouched would count as touched and keep
    a working copy for nothing. Real changes still show: as an undo step,
    Blender's modified flag, or a different content signature.

    Closing the window leaves the scene to be evaluated by the next pass of
    Blender's main loop, which comes after the file is chosen; any `bpy.ops`
    call made meanwhile evaluates it first. So it is evaluated here, before
    the updates are forgiven."""
    global _browse_baseline, _touched
    baseline, _browse_baseline = _browse_baseline, None
    if baseline != (_load_generation, True):
        return
    _evaluate_pending()
    if (_touched
            and not (_history_changed or _blender_modified() or _native_can(-1))):
        _touched = False


class PROJECT_TABS_OT_open(Operator):
    bl_idname = "project_tabs.open"
    bl_label = "Open Project in a Tab"
    bl_description = "Open a .blend file in a new project tab"

    filepath: StringProperty(subtype="FILE_PATH", options={"SKIP_SAVE"})
    directory: StringProperty(subtype="DIR_PATH", options={"HIDDEN", "SKIP_SAVE"})
    filename: StringProperty(subtype="FILE_NAME", options={"HIDDEN", "SKIP_SAVE"})
    filter_glob: StringProperty(default="*.blend", options={"HIDDEN", "SKIP_SAVE"})
    filter_blender: BoolProperty(default=True, options={"HIDDEN", "SKIP_SAVE"})

    @classmethod
    def description(cls, _context, properties):
        return properties.filepath or cls.bl_description

    @classmethod
    def poll(cls, context):
        return _can_change(context)

    def invoke(self, context, _event):
        global _browse_baseline
        if self.filepath or (self.directory and self.filename):
            return self.execute(context)
        if bpy.data.filepath:
            self.filepath = os.path.dirname(bpy.data.filepath) + os.sep
        _browse_baseline = (_load_generation, _untouched_since_load())
        context.window_manager.fileselect_add(self)
        return {"RUNNING_MODAL"}

    def cancel(self, _context):
        global _browse_baseline
        _browse_baseline = None

    def execute(self, _context):
        _forgive_browser_updates()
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


class PROJECT_TABS_OT_open_native(Operator):
    bl_idname = "project_tabs.open_native"
    bl_label = "Open with Blender…"
    bl_description = "Open Blender's file picker with its Load UI and script options"
    bl_options = {"INTERNAL"}

    @classmethod
    def poll(cls, _context):
        return bpy.ops.wm.open_mainfile.poll()

    def execute(self, _context):
        result = bpy.ops.wm.open_mainfile("INVOKE_DEFAULT")
        return {"CANCELLED"} if "CANCELLED" in result else {"FINISHED"}


class PROJECT_TABS_OT_new(_ProjectTransition, Operator):
    bl_idname = "project_tabs.new"
    bl_label = "New Project Tab"
    bl_description = "Start a new project in its own tab, using Blender's startup file"

    def invoke(self, context, event):
        return self._run(context, Project(""), event)

    def execute(self, context):
        return self._run(context, Project(""))


_native_drop_hook = None


def _open_dropped_project(operator, context):
    # Allow room for a full UTF-8 code point at Blender's file-path limit.
    # The Windows drag receiver also uses a 260-unit UTF-16 buffer including
    # the terminator. A truncated path can end at the previous character.
    raw_path = operator.filepath
    if (
        not _native_path_fits(raw_path + "....")
        or (os.name == "nt" and len(raw_path.encode("utf-16-le", "surrogatepass")) >= 2 * 258)
    ):
        operator.report({"ERROR"}, "The dropped project path is too long to verify. Use + to choose it instead.")
        return {"CANCELLED"}
    if not os.path.isabs(raw_path):
        operator.report({"ERROR"}, "The dropped project does not have an absolute path.")
        return {"CANCELLED"}
    try:
        result = bpy.ops.project_tabs.open("INVOKE_DEFAULT", filepath=_project_path(raw_path))
    except RuntimeError as error:
        operator.report({"ERROR"}, str(error))
        return {"CANCELLED"}
    return {"CANCELLED"} if "CANCELLED" in result else {"FINISHED"}


def _register_file_drop():
    global _native_drop_hook

    operator = Operator.bl_rna_get_subclass_py("WM_OT_drop_blend_file")
    original_invoke = getattr(operator, "invoke", None)
    if original_invoke is None or _native_drop_hook is not None:
        return
    original_draw = getattr(operator, "draw", None)

    # The native operator receives the first actual dropped path. FileHandler
    # import operators can receive a path reconstructed from the wrong directory.
    def invoke(self, context, event):
        if (
            _native_drop_hook is not None and _native_drop_hook[2] is invoke
            and _active is not None and self.filepath.lower().endswith(".blend")
            and context.area is not None and context.area.type == "TOPBAR"
            and PROJECT_TABS_OT_open.poll(context)
        ):
            # A project dropped on the top bar opens in a tab straight away.
            return _open_dropped_project(self, context)
        return original_invoke(self, context, event)

    def draw(self, context):
        original_draw(self, context)
        # Anywhere else, Blender asks what to do with the file. Offer a tab.
        if _active is None or _native_drop_hook is None or _native_drop_hook[4] is not draw:
            return
        try:
            column = self.layout.column()
            column.operator_context = "INVOKE_DEFAULT"
            # A plain button, like Blender's own "Open" in this popup. Loading
            # a file frees the popup, so nothing may run on it afterwards: the
            # confirm template's close callback would touch freed memory.
            column.operator(
                PROJECT_TABS_OT_open.bl_idname, text="Open in New Tab", icon="ADD",
            ).filepath = self.filepath
        except (AttributeError, RuntimeError, TypeError):
            pass

    operator.invoke = invoke
    if original_draw is not None:
        operator.draw = draw
    _native_drop_hook = (operator, original_invoke, invoke, original_draw, draw)


def _unregister_file_drop():
    global _native_drop_hook

    if _native_drop_hook is not None:
        operator, original_invoke, invoke, original_draw, draw = _native_drop_hook
        if getattr(operator, "invoke", None) is invoke:
            operator.invoke = original_invoke
        if original_draw is not None and getattr(operator, "draw", None) is draw:
            operator.draw = original_draw
        _native_drop_hook = None


def _close_tab(tab, prefer=None):
    """Remove a tab without saving it. Returns how many unavailable neighbors were skipped."""
    if not (tab.draft_path and (tab.draft_dirty or tab.recovery_only)) or tab.declined:
        return _finish_close(tab, prefer)
    # A confirmed close must be durable even for a Conflict whose file stays
    # on disk. If that fails, keep the tab and its working copy intact.
    tab.declined = True
    try:
        try:
            _sync_manifest(required=True)
        except OSError as error:
            raise RuntimeError(f"Could not close {tab.label}. {error}") from error
        return _finish_close(tab, prefer)
    finally:
        tab.declined = False
        if tab in _tabs:
            # No neighbor could be opened or the write failed after rename.
            _sync_manifest()


def _finish_close(tab, prefer):
    if tab is not _active:
        _drop_view_reader(tab)
        _discard_states(tab.undo_states)
        _discard_states(tab.redo_states)
        _tabs.remove(tab)
        if not tab.recovery_only:
            _clear_draft(tab)
        _sync_manifest()
        _redraw_topbar()
        return 0

    index = _tabs.index(tab)
    neighbors = [other for other in _tabs[index + 1:] + list(reversed(_tabs[:index])) if not other.recovery_only]
    if prefer in neighbors:
        neighbors.remove(prefer)
        neighbors.insert(0, prefer)
    skipped = 0
    for neighbor in [*neighbors, Project("")]:
        if neighbor.path and not neighbor.draft_path and not os.path.isfile(neighbor.path):
            skipped += 1
            continue
        generation = _load_generation
        try:
            if "FINISHED" in _load_tab(neighbor):
                break
        except (OSError, RuntimeError) as error:
            if generation != _load_generation or (neighbor not in _tabs and not neighbor.path):
                raise RuntimeError(str(error)) from error
        if generation != _load_generation:
            raise RuntimeError("Blender loaded a different project than expected.")
        skipped += 1
    else:
        raise RuntimeError("No other project could be opened, so this tab stays open.")

    if tab in _tabs and tab is not _active:
        _tabs.remove(tab)
    _drop_view_reader(tab)
    _discard_states(tab.undo_states)
    _discard_states(tab.redo_states)
    if not tab.recovery_only:
        _clear_draft(tab)
    _sync_manifest()
    _redraw_topbar()
    return skipped


def _close_answered(tab_id):
    def answer(context, choice):
        tab = _find("", tab_id)
        if choice == "CANCEL" or tab is None or tab not in _tabs:
            return
        try:
            bpy.ops.project_tabs.close("EXEC_DEFAULT", tab_id=tab_id, action=choice)
        except RuntimeError as error:
            _popup_message(context, "Project Tabs", str(error).strip().removeprefix("Error: "))

    return answer


class PROJECT_TABS_OT_close(Operator):
    bl_idname = "project_tabs.close"
    bl_label = "Close Project Tab"
    bl_description = "Close this project's tab"
    bl_options = {"INTERNAL"}

    filepath: StringProperty(subtype="FILE_PATH", options={"HIDDEN", "SKIP_SAVE"})
    tab_id: StringProperty(options={"HIDDEN", "SKIP_SAVE"})
    action: EnumProperty(items=_ACTIONS, default="ASK", options={"HIDDEN", "SKIP_SAVE"})

    @classmethod
    def poll(cls, context):
        return _can_change(context)

    @classmethod
    def description(cls, _context, properties):
        return {
            "SAVE": "Save this project, then close its tab",
            "DISCARD": "Close this tab and drop its unsaved changes",
            "CANCEL": "Keep the tab open",
        }.get(properties.action, cls.bl_description)

    def invoke(self, context, _event):
        return self.execute(context)

    def execute(self, context):
        if self.action == "CANCEL":
            return {"CANCELLED"}
        tab = _find(_project_path(self.filepath), self.tab_id) if self.filepath or self.tab_id else _active
        if tab is None or tab not in _tabs:
            return {"CANCELLED"}
        if _review_busy():
            self.report({"WARNING"}, "Project Tabs is still saving. Try again in a moment.")
            return {"CANCELLED"}
        if _tab_unsaved(tab) and self.action == "ASK":
            lines = [_file_display_name(tab)]
            if tab.path and _needs_save_as(tab):
                lines.append("Its file was changed by another program. Save As keeps both.")
            question = _Dialog(
                "Save changes before closing?", tuple(lines), question=True,
                on_answer=_close_answered(tab.tab_id), save_text="Save As…" if _needs_save_as(tab) else "Save",
            )
            if not _show_dialog(context, question):
                self.report({"WARNING"}, f"{tab.label} has unsaved changes. Save it, or close it from a window.")
                return {"CANCELLED"}
            return {"FINISHED"}
        if _tab_unsaved(tab) and self.action == "SAVE":
            _begin_review([tab], "CLOSE", closing=tab)
            return {"FINISHED"}
        recovery = tab.recovery_only
        loads_another = tab is _active
        try:
            skipped = _close_tab(tab)
        except RuntimeError as error:
            self.report({"ERROR"}, str(error))
            return {"CANCELLED"}
        if loads_another:
            _take_load_notice(self)
        if recovery:
            self.report({"INFO"}, "The recovery copy stays in the recovery folder.")
        if skipped:
            self.report({"WARNING"}, "Skipped project tabs whose files are unavailable.")
        return {"FINISHED"}


class PROJECT_TABS_OT_close_others(_ProjectTransition, Operator):
    bl_idname = "project_tabs.close_others"
    bl_label = "Close Other Tabs"
    bl_description = "Close every other tab. Tabs with unsaved changes stay open"
    bl_options = {"INTERNAL"}

    tab_id: StringProperty(options={"HIDDEN", "SKIP_SAVE"})

    def invoke(self, context, event):
        return self._close_others(context, event)

    def execute(self, context):
        return self._close_others(context)

    def _close_others(self, context, event=None):
        keep = _find("", self.tab_id) if self.tab_id else _active
        if keep is None or keep not in _tabs or keep.recovery_only:
            return {"CANCELLED"}
        if keep is not _active:
            if not keep.draft_path and not _validate_path(self, keep.path):
                return {"CANCELLED"}
            result = self._run(context, keep, event)
            if "FINISHED" not in result or _active is not keep:
                return result
        kept = 0
        for tab in [tab for tab in _tabs if tab is not keep]:
            if _tab_unsaved(tab):
                kept += 1
            else:
                try:
                    _close_tab(tab)
                except RuntimeError as error:
                    self.report({"WARNING"}, str(error))
                    return {"CANCELLED"}
        if kept:
            self.report({"INFO"}, f"Kept {kept} tab{'s' if kept > 1 else ''} with unsaved changes open.")
        _redraw_topbar()
        return {"FINISHED"}


class PROJECT_TABS_OT_rename(Operator):
    bl_idname = "project_tabs.rename"
    bl_label = "Rename Tab"
    bl_description = "Give this tab a display name. The project file keeps its name"
    bl_options = {"INTERNAL"}

    filepath: StringProperty(subtype="FILE_PATH", options={"HIDDEN", "SKIP_SAVE"})
    tab_id: StringProperty(options={"HIDDEN", "SKIP_SAVE"})
    nickname: StringProperty(name="Tab Name", maxlen=80, options={"SKIP_SAVE"})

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
        _sync_manifest()
        _redraw_topbar()
        return {"FINISHED"}


class PROJECT_TABS_OT_draft_folder(Operator):
    bl_idname = "project_tabs.draft_folder"
    bl_label = "Open Recovery Folder"
    bl_description = (
        "Show the working copies Project Tabs keeps for unsaved background tabs. "
        "Open one with File > Recover > Auto Save"
    )
    bl_options = {"INTERNAL"}

    def execute(self, _context):
        try:
            return bpy.ops.wm.path_open(filepath=_draft_root())
        except (OSError, RuntimeError) as error:
            self.report({"ERROR"}, str(error))
            return {"CANCELLED"}


# ---------------------------------------------------------------------------
# Saving on the way out. Closing a tab and quitting share one small queue.
# Quitting goes through the tabs with unsaved changes one at a time, the way
# painting and layout applications do: each is brought forward and asked
# about (Save, Don't Save, Cancel) before the next. Closing a tab that is
# saved first brings it forward, saves it, then closes it.


@dataclass(eq=False)
class _Review:
    pending: list
    then: str
    source: tuple
    closing: Project | None = None
    origin: Project | None = None
    # Waiting for Blender's file browser (Save As).
    waiting: bool = False
    # Waiting for the answer to the dialog with this token.
    asking: str = ""
    # The answer for pending[0], to act on in the next step.
    answer: str = ""
    asked: int = 0
    declined: list = field(default_factory=list)
    # Save every tab without asking (File > Quit's Save All, for scripts).
    save_all: bool = False


def _review_busy():
    """True while a save-then-close or the quit review is under way."""
    global _review
    if _review is None:
        return False
    if _review.waiting or bpy.app.timers.is_registered(_continue_review):
        return True
    if _review.asking and (_review.asking in _dialogs or bpy.app.timers.is_registered(_deliver_answers)):
        return True
    # Its timer or dialog is gone without finishing. Do not block the tabs forever.
    _review = None
    return False


def _review_source():
    return _active, _load_generation, _project_path(bpy.data.filepath)


def _begin_review(pending, then, closing=None):
    global _review
    origin = _active if closing is not None and closing is not _active else None
    _review = _Review(list(pending), then, _review_source(), closing, origin)
    if not bpy.app.timers.is_registered(_continue_review):
        bpy.app.timers.register(_continue_review, first_interval=0.0, persistent=True)


def _save_images():
    if not _images_have_edits():
        return
    try:
        if not bpy.ops.image.save_all_modified.poll() or "FINISHED" not in bpy.ops.image.save_all_modified():
            raise RuntimeError("Blender did not finish saving the modified images.")
        if _images_have_edits():
            raise RuntimeError("Save or pack the remaining modified images first.")
    except RuntimeError as error:
        raise RuntimeError(f"Image save incomplete. Nothing was closed. {error}") from error


def _save_active(tab):
    _check_original(tab)
    if os.path.lexists(tab.path + "@"):
        raise OSError("Blender's temporary save path is occupied. Use Save As to keep your work.")
    _save_images()
    before = tab.file_stamp
    result = bpy.ops.wm.save_mainfile("EXEC_DEFAULT", filepath=tab.path)
    if "FINISHED" not in result or tab.file_stamp is None or tab.file_stamp == before:
        raise RuntimeError(f"Blender did not confirm saving {tab.label}. Nothing was closed.")


def _ask_before_quitting(context, review, tab):
    total = review.asked + len(review.pending)
    lines = [_file_display_name(tab)]
    if tab.path and _needs_save_as(tab):
        lines.append("Its file was changed by another program. Save As keeps both.")
    if total > 1:
        lines.append(f"Unsaved tab {review.asked + 1} of {total}")

    def answered(_context, choice):
        global _review
        if _review is not review or review.asking != question.token:
            return
        review.asking = ""
        if choice == "CANCEL":
            # Back to work, on the tab that was asked about. Nothing else changes.
            _review = None
            return
        review.answer = choice
        if not bpy.app.timers.is_registered(_continue_review):
            bpy.app.timers.register(_continue_review, first_interval=0.0, persistent=True)

    question = _Dialog(
        "Save changes before quitting?", tuple(lines), question=True, on_answer=answered,
        save_text="Save As…" if _needs_save_as(tab) else "Save",
    )
    review.asking = question.token
    if not _show_dialog(context, question):
        review.asking = ""
        raise RuntimeError("Blender could not show the question about unsaved changes. Nothing was closed.")


def _bring_forward(context, review, tab):
    # Bring the tab forward. The project in front keeps its own state.
    replacement, notice = _settle_lost_draft(tab)
    if replacement is not tab or notice:
        # Its unsaved state is gone or was set aside. Stop and say so rather
        # than carry on past something the user has not seen.
        review.pending.pop(0)
        raise RuntimeError(notice or f"{tab.label} could not be opened.")
    tab, set_aside = _refresh_stale_tab(tab)
    if set_aside:
        review.pending.pop(0)
        raise RuntimeError(
            f"{tab.label} changed on disk. Its unsaved state is kept as a Conflict tab beside the newer file."
        )
    if tab.draft_path:
        _check_draft(tab)
    _save_catalogs(context)
    source = _active
    _remember_tab_view()
    # Undo steps only matter when the user comes back to a project.
    rewound = _leave_active(source, _active_unsaved(), undo=review.then == "CLOSE")
    try:
        loaded = "FINISHED" in _load_tab(tab, remember=False)
    finally:
        if _active is source:
            _replay_undo_history(source, rewound)
    if not loaded:
        raise RuntimeError(f"Blender could not open {tab.label} to save it.")
    review.source = _review_source()


def _review_step(context, review):
    global _review
    _check_project_settings()
    if review.source != _review_source():
        raise RuntimeError("The active project changed. Nothing was closed.")
    if not _can_change(context):
        raise RuntimeError("Blender is busy. Try again when it finishes.")

    if review.answer:
        choice, review.answer = review.answer, ""
        tab = review.pending[0] if review.pending else None
        if tab is not _active:
            raise RuntimeError("The active project changed. Nothing was closed.")
        if choice == "DISCARD":
            review.declined.append(tab)
            review.pending.pop(0)
            review.asked += 1
            return 0.0
        if _needs_save_as(tab):
            return _review_save_as(review)
        _save_active(tab)
        review.pending.pop(0)
        review.asked += 1
        review.source = _review_source()
        return 0.0

    while review.pending and not (review.pending[0] in _tabs and _tab_unsaved(review.pending[0])):
        review.pending.pop(0)
    if not review.pending:
        _review = None
        if review.then == "QUIT":
            if any(tab not in review.declined for tab in _unsaved_tabs()):
                raise RuntimeError("A project changed during save review. Check the edits before quitting.")
            _quit_now(context, review.declined)
        elif review.closing in _tabs:
            if review.closing not in review.declined and _tab_unsaved(review.closing):
                raise RuntimeError("The project changed during save review. Nothing was closed.")
            _close_tab(review.closing, prefer=review.origin)
        return None

    tab = review.pending[0]
    if tab is not _active:
        _bring_forward(context, review, tab)
        return 0.05
    if review.then == "QUIT":
        if review.save_all:
            review.answer = "SAVE"
            return 0.0
        _ask_before_quitting(context, review, tab)
        return None
    # Closing a tab: the question was asked before the queue started.
    if _needs_save_as(tab):
        return _review_save_as(review)
    _save_active(tab)
    review.pending.pop(0)
    review.source = _review_source()
    return 0.1


def _review_save_as(review):
    # Untitled, or the file changed behind our back: ask where to save.
    review.waiting = True
    if "RUNNING_MODAL" not in bpy.ops.project_tabs.save_as("INVOKE_DEFAULT"):
        review.waiting = False
        raise RuntimeError("Blender could not open Save As.")
    return None


def _continue_review():
    global _review
    review = _review
    if review is None:
        return None
    context = bpy.context
    override = _main_window_override(context)
    if override is None:
        _review = None
        return None
    with context.temp_override(**override):
        try:
            return _review_step(context, review)
        except (OSError, RuntimeError) as error:
            _review = None
            _popup_message(context, "Saving Paused", str(error).strip())
        except Exception:
            # Whatever went wrong, the queue must not stay half open.
            _review = None
            traceback.print_exc()
            _popup_message(context, "Saving Paused", "Project Tabs hit an unexpected error. Nothing was closed.")
    return None


class PROJECT_TABS_OT_save_as(Operator):
    bl_idname = "project_tabs.save_as"
    bl_label = "Save Tab As"
    bl_options = {"INTERNAL"}

    filepath: StringProperty(subtype="FILE_PATH", options={"SKIP_SAVE"})
    directory: StringProperty(subtype="DIR_PATH", options={"HIDDEN", "SKIP_SAVE"})
    filename: StringProperty(subtype="FILE_NAME", options={"HIDDEN", "SKIP_SAVE"})
    filter_glob: StringProperty(default="*.blend", options={"HIDDEN", "SKIP_SAVE"})
    filter_blender: BoolProperty(default=True, options={"HIDDEN", "SKIP_SAVE"})
    check_existing: BoolProperty(default=True, options={"HIDDEN", "SKIP_SAVE"})

    def invoke(self, context, _event):
        self._review = _review
        if self._review is None or _active is None:
            return {"CANCELLED"}
        if _active.path:
            self.filepath = _active.path
        else:
            self.filename = "Untitled.blend"
        context.window_manager.fileselect_add(self)
        return {"RUNNING_MODAL"}

    def execute(self, _context):
        global _review
        review = getattr(self, "_review", None)
        if review is None or review is not _review:
            return {"CANCELLED"}
        review.waiting = False
        try:
            if review.source != _review_source() or not review.pending or review.pending[0] is not _active:
                raise RuntimeError("The active project changed. Nothing was closed.")
            path = os.path.join(self.directory, self.filename) if self.directory and self.filename else self.filepath
            if not path:
                raise OSError("Choose a .blend destination before continuing.")
            path = bpy.path.ensure_ext(_project_path(path), ".blend")
            if not _native_path_fits(path + "@") or os.path.lexists(path) or os.path.lexists(path + "@"):
                raise OSError("Choose a new .blend name that is not in use and fits Blender's path limit.")
            _check_project_settings()
            _save_images()
            result = bpy.ops.wm.save_as_mainfile("EXEC_DEFAULT", filepath=path, relative_remap=True)
            if "FINISHED" not in result or not _same_path(_active.path, path) or _active.file_stamp is None:
                raise RuntimeError("Blender did not confirm Save As. Nothing was closed.")
            review.pending.pop(0)
            review.asked += 1
            review.source = _review_source()
            if not bpy.app.timers.is_registered(_continue_review):
                bpy.app.timers.register(_continue_review, first_interval=0.1, persistent=True)
        except (OSError, RuntimeError) as error:
            _review = None
            self.report({"ERROR"}, str(error))
            return {"CANCELLED"}
        return {"FINISHED"}

    def cancel(self, _context):
        # Cancelling the file browser cancels the close or the quit as well.
        global _review
        if getattr(self, "_review", None) is _review:
            _review = None


def _native_exit_recovery_at_risk(context):
    # With Global Undo off, Blender can replace its fresh quit.blend
    # with an older Untitled autosave after the exit callback runs.
    return not context.preferences.edit.use_global_undo and os.path.lexists(_native_autosave_path(""))


def _keep_recovery_copy(context):
    # Best effort. Quitting must never be held up by a recovery copy, and a
    # copy is worth keeping even when the project file changed on disk.
    try:
        if _active is not None and (_active_unsaved() or _native_exit_recovery_at_risk(context)):
            _snapshot_active(dirty=_active_unsaved() or _active.draft_dirty, stale_ok=True)
    except (OSError, RuntimeError) as error:
        print(f"Project Tabs could not keep a recovery copy of the active tab: {error}")


def _quit_with_blender_prompt():
    return bpy.ops.wm.quit_blender("INVOKE_DEFAULT")


def _quit_now(context, declined=()):
    global _reviewed_exit
    _check_project_settings()
    # Blender drops pending asset catalog edits on quit, as on a file load.
    _save_catalogs(context)
    _keep_recovery_copy(context)
    newly_declined = [tab for tab in declined if not tab.declined]
    for tab in newly_declined:
        # The user chose Don't Save. The copy stays in the recovery folder for
        # a while, but the tab does not come back.
        tab.declined = True
    _reviewed_exit = False
    try:
        _sync_manifest()
        result = bpy.ops.wm.quit_blender("EXEC_DEFAULT")
        _reviewed_exit = "FINISHED" in result
        return result
    finally:
        if not _reviewed_exit:
            # The native operator cancelled or raised. These tabs remain open.
            for tab in newly_declined:
                tab.declined = False
            _sync_manifest()


class PROJECT_TABS_OT_quit(Operator):
    bl_idname = "project_tabs.quit"
    bl_label = "Quit"
    bl_description = "Quit Blender. Each tab with unsaved changes is brought forward and asked about in turn"
    bl_options = {"INTERNAL"}

    action: EnumProperty(items=_ACTIONS, default="ASK", options={"HIDDEN", "SKIP_SAVE"})

    @classmethod
    def poll(cls, context):
        return _can_change(context)

    @classmethod
    def description(cls, _context, properties):
        return {
            "SAVE": "Save every tab with unsaved changes without asking, then quit",
            "DISCARD": "Quit now. Copies of unsaved tabs stay in the recovery folder for a while",
            "CANCEL": "Keep working",
        }.get(properties.action, cls.bl_description)

    def invoke(self, context, _event):
        return self.execute(context)

    def execute(self, context):
        if self.action == "CANCEL":
            return {"CANCELLED"}
        if _review_busy():
            self.report({"WARNING"}, "Project Tabs is still saving. Try again in a moment.")
            return {"CANCELLED"}
        if not _can_suspend() or _active is None:
            return bpy.ops.wm.quit_blender("INVOKE_DEFAULT")
        try:
            _check_project_settings()
        except RuntimeError as error:
            self.report({"WARNING"}, str(error))
            return {"CANCELLED"}
        # The tab in front first, then the others from left to right.
        pending = _unsaved_tabs()
        if not pending:
            if self.action == "ASK":
                # Nothing for Project Tabs to ask about. Blender still checks what
                # only it can see, such as unsaved asset catalogs.
                return _quit_with_blender_prompt()
            return _quit_now(context)
        if self.action == "DISCARD":
            return _quit_now(context, pending)
        _begin_review(pending, "QUIT")
        _review.save_all = self.action == "SAVE"
        return {"FINISHED"}


def _cleanup_drafts():
    # Working copies only matter while they hold unsaved work.
    global _draft_directory, _session_lock, _manifest_written
    for job in _view_jobs.values():
        job.close()
    _view_jobs.clear()
    for tab in _tabs:
        _discard_states(tab.undo_states)
        _discard_states(tab.redo_states)
        if tab.draft_path and not tab.draft_dirty and not tab.recovery_only:
            _clear_draft(tab)
    if not _draft_directory:
        return
    _sync_manifest()
    try:
        if not set(os.listdir(_draft_directory)) - _SESSION_FILES:
            # Nothing left to keep. Let go of the lock before removing its file.
            _release_lock(_session_lock)
            _session_lock = None
            for name in _SESSION_FILES:
                try:
                    os.unlink(os.path.join(_draft_directory, name))
                except FileNotFoundError:
                    pass
            os.rmdir(_draft_directory)
    except OSError:
        pass
    else:
        if not os.path.isdir(_draft_directory):
            _draft_directory = ""
            _manifest_written = None


def _remove_empty_session(folder):
    # Copies of tabs not brought back stay for the prune to take in time.
    try:
        if not set(os.listdir(folder)) - _SESSION_FILES:
            for name in _SESSION_FILES:
                try:
                    os.unlink(os.path.join(folder, name))
                except FileNotFoundError:
                    pass
            os.rmdir(folder)
    except OSError:
        pass


def _read_manifest(folder):
    """The list of unsaved tabs in session folder `folder`, or None."""
    path = os.path.join(folder, _MANIFEST_FILE)
    try:
        if os.path.islink(path) or os.path.getsize(path) > 4 * 1024 * 1024:
            return None
        with open(path, encoding="utf-8") as stream:
            data = json.load(stream)
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or data.get("format") != 1 or not isinstance(data.get("tabs"), list):
        return None
    return data


def _prune_old_drafts():
    # Copies left by earlier sessions are kept for a while, then removed. A
    # session whose tabs are still waiting to be reopened is never removed.
    root = bpy.utils.user_resource("CONFIG", path="project_tabs/drafts")
    if not root or not os.path.isdir(root):
        return None
    limit = time.time() - _DRAFT_RETENTION_DAYS * 86400
    try:
        with os.scandir(root) as sessions:
            folders = [entry.path for entry in sessions
                       if entry.name.startswith("session-") and entry.is_dir(follow_symlinks=False)]
    except OSError:
        return None
    for folder in folders:
        if _draft_directory and _same_path(folder, _draft_directory):
            continue
        ended, lock = _session_owner_gone(folder)
        try:
            if not ended:
                # Another Blender is still using it.
                continue
            data = _read_manifest(folder)
            if os.path.lexists(os.path.join(folder, _MANIFEST_FILE)) and (
                    data is None or data.get("closed") is not True):
                # A damaged list cannot prove that these copies were reviewed.
                continue
            with os.scandir(folder) as files:
                newest = max((item.stat(follow_symlinks=False).st_mtime for item in files),
                             default=os.stat(folder, follow_symlinks=False).st_mtime)
            if newest < limit:
                _release_lock(lock)
                lock = None
                shutil.rmtree(folder, ignore_errors=True)
        except OSError:
            pass
        finally:
            _release_lock(lock)
    return None


@persistent
def _on_exit(is_user_exit):
    # A hard crash skips exit_pre entirely. A False argument alone is not a
    # crash signal: Blender also passes it for normal background jobs and
    # failed command-line startup. Any orderly shutdown seals the list.
    global _exiting
    _exiting = True
    # Blender run from the command line (renders, scripts) ends this way too,
    # with nobody to bring tabs back to. Only an interactive Blender keeps them.
    interactive = is_user_exit or not bpy.app.background
    if _active is not None and _can_suspend() and not _reviewed_exit and interactive:
        try:
            context = bpy.context
            override = {}
            if context.window is None:
                # A quit from the operating system may have no window in context.
                found = _main_window_override(context)
                if found is not None:
                    override["window"] = found["window"]
            with context.temp_override(**override):
                # Blender's own prompt asks about the project in front when it
                # has unsaved changes. If Blender is closing anyway, the answer
                # was Don't Save. Unreviewed copies stay available by hand.
                asked = (is_user_exit and bpy.context.preferences.view.use_save_prompt
                         and _blender_sees_edits())
                _keep_recovery_copy(bpy.context)
                if asked:
                    _active.declined = True
                if _review is not None and _review.then == "QUIT":
                    for tab in _review.declined:
                        tab.declined = True
        except Exception as error:  # Nothing here may stand in the way of quitting.
            print(f"Project Tabs could not finish keeping tabs on exit: {error}")
    try:
        _cleanup_drafts()
    except Exception as error:  # Never in the way of quitting.
        # Leftover working copies are pruned on a later start.
        print(f"Project Tabs could not tidy its working copies on exit: {error}")
    finally:
        _finish_manifest()


# ---------------------------------------------------------------------------
# Automatic reopening requires an abandoned session, an explicitly open
# list, and a surviving draft. A closed or undecidable list is manual only.


def _left_sessions():
    """Session folders of Blenders that have ended, holding tabs to reopen. Newest first."""
    root = bpy.utils.user_resource("CONFIG", path="project_tabs/drafts")
    if not root or not os.path.isdir(root):
        return []
    found = []
    try:
        with os.scandir(root) as sessions:
            folders = [entry.path for entry in sessions
                       if entry.name.startswith("session-") and entry.is_dir(follow_symlinks=False)]
    except OSError:
        return []
    for folder in folders:
        if _draft_directory and _same_path(folder, _draft_directory):
            continue
        if not os.path.isfile(os.path.join(folder, _MANIFEST_FILE)):
            continue
        ended, lock = _session_owner_gone(folder)
        if not ended:
            continue
        data = _read_manifest(folder)
        if data is None or data.get("closed") is not False or not data["tabs"]:
            _release_lock(lock)
            continue
        try:
            written = os.stat(os.path.join(folder, _MANIFEST_FILE)).st_mtime
        except OSError:
            written = 0.0
        found.append((written, folder, data, lock))
    found.sort(key=lambda item: item[0], reverse=True)
    return found


def _entry_text(entry, key):
    value = entry.get(key, "")
    return value if isinstance(value, str) and "\0" not in value else ""


def _matches_record(stamp, entry, kind):
    # Old manifests recorded only size and mtime. New ones can distinguish a
    # replacement even if synchronization preserved both of those fields.
    return (stamp is not None and stamp[2] == entry.get(kind + "_size")
            and stamp[3] == entry.get(kind + "_mtime_ns")
            and stamp[1] == entry.get(kind + "_ino", stamp[1])
            and stamp[4] == entry.get(kind + "_ctime_ns", stamp[4]))


def _take_left_draft(folder, entry):
    """Copy one working copy from an ended session into this one.

    Returns (path, stamp, verified, source_stamp) or None. A copy that is not the one the
    list names (another size, another time written) is still kept, but only
    ever as a Conflict tab."""
    name = _entry_text(entry, "draft")
    if not name or os.path.basename(name) != name or not name.endswith("_autosave.blend"):
        return None
    source = os.path.join(folder, name)
    source_stamp = _file_stamp(source, follow_symlinks=False)
    if source_stamp is None:
        return None
    verified = _matches_record(source_stamp, entry, "draft")
    _session_directory()
    prefix = _draft_prefix(Project(_entry_text(entry, "path")))
    fd, target = tempfile.mkstemp(prefix=prefix, suffix="_autosave.blend", dir=_draft_directory)
    os.close(fd)
    try:
        if not _native_path_fits(target):
            raise OSError("The recovery path is too long for Blender.")
        # The old session must remain recoverable until this session's list
        # durably names its replacement, including across a crash mid-restore.
        _copy_draft_bytes(source, target, source_stamp, sync=True)
        stamp = _file_stamp(target, follow_symlinks=False)
        if stamp is None or stamp[2] != source_stamp[2]:
            raise OSError("The copy changed while it was being copied.")
    except OSError:
        try:
            os.unlink(target)
        except OSError:
            pass
        return None
    return target, stamp, verified, source_stamp


def _restored_file_stamp(path, entry):
    # The project file is the one this tab knew if it still has the same size
    # and time written. Otherwise switching to the tab sets the copy aside
    # beside the newer file, as for any file changed on disk.
    info = _file_stamp(path)
    if _matches_record(info, entry, "file"):
        return info
    return None


def _adopt_left_session(folder, data, notes, claimed, added):
    """Bring the tabs listed for an ended session back, adding to `added` what to show and how.

    The caller retires the originals only after publishing this session's
    recovery list. Returns their paths and stamps, and whether any copy failed."""
    originals = []
    incomplete = False
    taken_names = set()
    for entry in data["tabs"]:
        if not isinstance(entry, dict):
            continue
        path = _entry_text(entry, "path")
        path = _project_path(path) if path and os.path.isabs(path) else ""
        if _entry_text(entry, "path") and not path:
            continue
        name = _entry_text(entry, "draft")
        if os.path.normcase(name) in taken_names:
            # Older lists could name a provisional front tab twice.
            continue
        taken = _take_left_draft(folder, entry)
        if taken is None:
            if name and os.path.basename(name) == name and name.endswith("_autosave.blend"):
                incomplete = incomplete or os.path.lexists(os.path.join(folder, name))
            continue
        draft, stamp, verified, source_stamp = taken
        taken_names.add(os.path.normcase(name))
        originals.append((os.path.join(folder, name), source_stamp))
        tab = Project(path, nickname=_entry_text(entry, "nickname")[:80], draft_path=draft, draft_stamp=stamp,
                      draft_dirty=True, recovery_only=bool(entry.get("recovery")) or not verified)
        if verified:
            if not path:
                root = _entry_text(entry, "untitled_root")
                if root and os.path.isabs(root) and "\x00" not in root:
                    tab.untitled_root = os.path.normpath(root)
            if isinstance(entry.get("autopack"), bool):
                tab.autopack = entry["autopack"]
            if isinstance(entry.get("draft_orphans"), list):
                tab.draft_orphans = frozenset(
                    tuple(item) for item in entry["draft_orphans"]
                    if isinstance(item, list) and len(item) == 2 and item[0] in _datablock_collections()
                    and isinstance(item[1], str) and "\x00" not in item[1]
                )
        if not verified:
            notes.append(f"{tab.label}: its copy was changed outside Project Tabs, so it is kept as a Conflict tab.")
        if path:
            tab.file_stamp = _restored_file_stamp(path, entry)
            _visited_project_paths.add(path)
            if tab.file_stamp is None and not os.path.isfile(path) and not tab.recovery_only:
                # The project file is gone. Its copy is kept, apart from any file.
                tab.recovery_only = True
                notes.append(f"{tab.label}: its project file is no longer there.")
        if path and not tab.recovery_only:
            existing = _find(path)
            if existing is not None and existing is not tab:
                if (existing is _active and existing not in claimed and not _active_unsaved()
                        and not existing.draft_path and not _modal_running()):
                    # The same project is open in front, straight from its file,
                    # and untouched. Open the unsaved version in its place.
                    claimed.add(existing)
                    _tabs.append(tab)
                    added.append(("replace", existing, tab))
                    continue
                tab.recovery_only = True
                notes.append(f"{tab.label} is already open, so its unsaved copy is kept as a Conflict tab.")
        _tabs.append(tab)
        added.append(("add", tab, tab))
    return originals, incomplete


def _retire_transfers(folder, data, originals, incomplete):
    """Retire only copies already published in our own durable list."""
    if incomplete and not originals:
        return
    # Even if a file scanner prevents deleting a transferred draft, the old
    # list must not offer it again after the user has closed the new tab.
    content = None
    if incomplete:
        taken = {os.path.normcase(os.path.basename(path)) for path, _stamp in originals}
        remaining = [entry for entry in data["tabs"] if isinstance(entry, dict)
                     and os.path.normcase(_entry_text(entry, "draft")) not in taken]
        content = json.dumps(dict(data, tabs=remaining), sort_keys=True, indent=1)
    try:
        _write_manifest(folder, content)
    except OSError as error:
        # The replacement is already safe. Retiring unchanged originals still
        # prevents a stale list from restoring them twice.
        print(f"Project Tabs could not update a previous session's list: {error}")
    for path, stamp in originals:
        _remove_if_unchanged(path, stamp)


def _replace_front(existing, restored):
    """Open the unsaved copy of the project in front in place of its saved file. Returns the tab shown."""
    previous = (existing.draft_path, existing.draft_stamp, existing.draft_dirty,
                existing.draft_orphans, existing.file_stamp, existing.autopack)
    generation = _load_generation
    existing.draft_path, existing.draft_stamp = restored.draft_path, restored.draft_stamp
    existing.draft_dirty, existing.draft_orphans = True, restored.draft_orphans
    existing.autopack = restored.autopack
    existing.file_stamp = restored.file_stamp
    try:
        if existing.file_stamp is None:
            raise OSError("The saved file changed since the copy was made.")
        _remember_tab_view()
        if "FINISHED" not in _load_tab(existing, remember=False):
            raise RuntimeError("Blender could not open the unsaved copy.")
        return existing
    except Exception as error:
        print(f"Project Tabs kept the unsaved copy of {existing.label} apart: {error}")
        if _load_generation != generation:
            # Blender loaded it after all. The tab holds the copy.
            return existing
        (existing.draft_path, existing.draft_stamp, existing.draft_dirty,
         existing.draft_orphans, existing.file_stamp, existing.autopack) = previous
        restored.recovery_only = True
        if restored not in _tabs:
            _tabs.append(restored)
        return restored


def _restore_left_tabs():
    """Timer: once Blender is ready, reopen tabs an ended Blender left with unsaved changes."""
    global _restore_attempts
    if bpy.app.background or not _can_suspend():
        return None
    context = bpy.context
    manager = context.window_manager
    if (_active is None or manager is None or not manager.windows or manager.is_interface_locked
            or _review_busy() or _dialogs):
        # Blender is still starting, or busy. Try again shortly.
        _restore_attempts += 1
        return 0.5 if _restore_attempts < 120 else None
    _reopen_left_tabs(context)
    return None


def _reopen_left_tabs(context):
    sessions = _left_sessions()
    if not sessions:
        return None
    override = _main_window_override(context) or {}
    added, notes, claimed = [], [], set()
    with context.temp_override(**override):
        for _written, folder, data, lock in sessions:
            first_added = len(added)
            previous_claimed = claimed.copy()
            try:
                originals, incomplete = _adopt_left_session(folder, data, notes, claimed, added)
                # This session now lists the tabs. The old list goes after.
                _sync_manifest(required=True)
            except Exception as error:
                # One damaged session must not keep the others from coming back.
                # The source copies are still listed in their old session.
                # Drop this attempt's copies so retrying cannot duplicate tabs.
                for _kind, _existing, tab in added[first_added:]:
                    if tab in _tabs:
                        _tabs.remove(tab)
                    _remove_if_unchanged(tab.draft_path, tab.draft_stamp)
                del added[first_added:]
                claimed = previous_claimed
                print(f"Project Tabs could not reopen tabs from {folder}: {error}")
            else:
                _retire_transfers(folder, data, originals, incomplete)
            finally:
                _release_lock(lock)
            _remove_empty_session(folder)
        shown = []
        for kind, existing, tab in added:
            if kind == "replace":
                try:
                    restored = tab
                    tab = _replace_front(existing, restored)
                    if tab is not restored and restored in _tabs:
                        _tabs.remove(restored)
                    notice = _take_load_notice()
                    if notice:
                        notes.append(notice)
                except Exception as error:
                    # Keep the copy reachable whatever went wrong.
                    print(f"Project Tabs kept the unsaved copy of {tab.label} apart: {error}")
                    tab.recovery_only = True
                    if tab not in _tabs:
                        _tabs.append(tab)
            shown.append(tab)
        _sync_manifest()
        _redraw_every_topbar()
        if shown:
            names = [f"   •  {tab.label}" for tab in shown[:12]]
            if len(shown) > 12:
                names.append(f"   …  and {len(shown) - 12} more")
            lines = ["Blender did not close normally. These tabs had unsaved changes:", *names, ""]
            lines.extend(_message_lines(
                "They are open again with their changes as of your last tab switch. Save them, "
                "or close them without saving to let the changes go."
            ))
            if any(tab.recovery_only for tab in shown):
                lines.extend(_message_lines(
                    "A Conflict tab holds a copy kept apart from its project file. Its tooltip says how to open it."
                ))
            for note in notes:
                lines.extend(_message_lines(note))
            _show_dialog(context, _Dialog("Unsaved Tabs Reopened", tuple(lines)))
    return None


class PROJECT_TABS_MT_open_recent(Menu):
    bl_idname = "PROJECT_TABS_MT_open_recent"
    bl_label = "Open Recent"

    def draw(self, context):
        layout = self.layout
        layout.operator_context = "INVOKE_DEFAULT"
        history = bpy.utils.user_resource("CONFIG", path="recent-files.txt")
        limit = context.preferences.filepaths.recent_files
        paths = []
        try:
            with open(history or "", "rb") as stream:
                entries = (line.rstrip(b"\r\n") for line in stream if line.strip())
                for entry in islice(entries, limit):
                    try:
                        path = entry.decode("utf-8")
                    except UnicodeDecodeError:
                        continue
                    if "\0" not in path and os.path.isabs(path) and path.lower().endswith(".blend"):
                        if _native_path_fits(path):
                            paths.append(path)
        except OSError:
            pass
        for path in paths:
            layout.operator(
                PROJECT_TABS_OT_open.bl_idname, text=os.path.basename(path), icon="FILE_BLEND", translate=False,
            ).filepath = path
        if not paths:
            layout.label(text="No recent Blender projects")
        layout.separator()
        layout.operator("wm.clear_recent_files", icon="TRASH")


class _FileMenuLayout:
    def __init__(self, layout):
        object.__setattr__(self, "_layout", layout)

    def __getattr__(self, name):
        return getattr(self._layout, name)

    def __setattr__(self, name, value):
        setattr(self._layout, name, value)

    def menu(self, menu, *args, **kwargs):
        if menu == "TOPBAR_MT_file_open_recent":
            menu = PROJECT_TABS_MT_open_recent.bl_idname
        return self._layout.menu(menu, *args, **kwargs)

    def operator(self, operator, *args, **kwargs):
        if operator == "wm.quit_blender":
            operator = PROJECT_TABS_OT_quit.bl_idname
        elif operator == "wm.open_mainfile":
            entry = self._layout.operator(PROJECT_TABS_OT_open.bl_idname, *args, **kwargs)
            self._layout.operator(PROJECT_TABS_OT_open_native.bl_idname, icon="FILE_FOLDER")
            return entry
        return self._layout.operator(operator, *args, **kwargs)


def _add_key(keymap, idname, key, **modifiers):
    item = keymap.keymap_items.new(idname, key, "PRESS", **modifiers)
    _file_keymap_items.append((keymap, item))
    return item


def _register_keys():
    keyconfig = bpy.context.window_manager.keyconfigs.addon
    if keyconfig is None:
        return
    keymap = keyconfig.keymaps.new(name="Window", space_type="EMPTY")
    # Ctrl+PageUp/PageDown cycles workspaces. Adding Alt cycles project tabs,
    # and adding Shift as well carries the current tab along.
    for key, cycle, move in (("PAGE_DOWN", "NEXT", "RIGHT"), ("PAGE_UP", "PREVIOUS", "LEFT")):
        _add_key(keymap, PROJECT_TABS_OT_cycle.bl_idname, key, ctrl=True, alt=True).properties.direction = cycle
        _add_key(
            keymap, PROJECT_TABS_OT_move.bl_idname, key, ctrl=True, alt=True, shift=True
        ).properties.direction = move
    if not _can_suspend():
        return

    # Blender's own Undo and Redo decline the key when their history ends.
    # These pick it up there, whichever of the two the keymap tries first.
    command = {"oskey": True} if sys.platform == "darwin" else {"ctrl": True}
    _add_key(keymap, PROJECT_TABS_OT_undo.bl_idname, "Z", **command)
    _add_key(keymap, PROJECT_TABS_OT_redo.bl_idname, "Z", shift=True, **command)

    # Route Blender's own Open, Open Recent and Quit through the tab strip.
    for operator, key in ((PROJECT_TABS_OT_open, "O"), (PROJECT_TABS_OT_quit, "Q")):
        _add_key(keymap, operator.bl_idname, key, ctrl=True, head=True)
    if sys.platform == "darwin":
        _add_key(keymap, PROJECT_TABS_OT_open.bl_idname, "O", oskey=True, head=True)
    modifiers = ({"ctrl": True}, {"oskey": True}) if sys.platform == "darwin" else ({"ctrl": True},)
    for modifier in modifiers:
        item = _add_key(keymap, "wm.call_menu", "O", shift=True, head=True, **modifier)
        item.properties.name = PROJECT_TABS_MT_open_recent.bl_idname
    for menu_name in ("TOPBAR_MT_file", "TOPBAR_MT_file_context_menu"):
        _register_file_menu(menu_name)


def _register_file_menu(menu_name):
    # Preserve Blender's current File menu and every third-party callback.
    menu = getattr(bpy.types, menu_name, None)
    initialize_callbacks = getattr(menu, "_dyn_ui_initialize", None)
    if not callable(initialize_callbacks):
        return
    callbacks = initialize_callbacks()
    for index, original in enumerate(callbacks):
        if getattr(original, "__qualname__", "") != menu_name + ".draw":
            continue

        def draw(menu, context):
            original(SimpleNamespace(layout=_FileMenuLayout(menu.layout)), context)

        callbacks[index] = draw
        _file_menu_hooks.append((callbacks, original, draw))
        break


def _unregister_keys():
    global _review, _reviewed_exit
    for keymap, item in _file_keymap_items:
        try:
            keymap.keymap_items.remove(item)
        except (ReferenceError, RuntimeError):
            # Another add-on may have already removed the item or its keymap.
            pass
    _file_keymap_items.clear()
    for callbacks, original, draw in _file_menu_hooks:
        if draw in callbacks:
            callbacks[callbacks.index(draw)] = original
    _file_menu_hooks.clear()
    _review = None
    _reviewed_exit = False


# ---------------------------------------------------------------------------
# Interface


_TAB_CONTEXT = "project_tabs_tab"


def _tab_labels(tabs, limit=None):
    def shorten(text, width):
        return text[:width - 1] + "…" if width is not None and len(text) > width else text

    names = [shorten(tab.label, limit) for tab in tabs]
    counts = Counter(names)
    used = set(names)
    numbers = Counter()
    # Allocate duplicate suffixes by immutable creation number so that
    # dragging identically named files never swaps their visible identities.
    labels = {}
    for tab, name in sorted(zip(tabs, names), key=lambda pair: pair[0].number):
        if counts[name] > 1:
            while True:
                numbers[name] += 1
                suffix = f" ({numbers[name]})"
                width = limit - len(suffix) if limit is not None else None
                label = shorten(tab.label, width) + suffix
                if label not in used:
                    break
            used.add(label)
            labels[tab.number] = label
    for tab, name in zip(tabs, names):
        yield tab, labels.get(tab.number, name)


def _tab_button(layout, tab, label, active_dirty, **style):
    dirty = _active_unsaved() if active_dirty is None else active_dirty
    unsaved = tab.draft_dirty or (tab is _active and dirty)
    button = layout.operator(
        PROJECT_TABS_OT_switch.bl_idname, text=f"{label} *" if unsaved else label, translate=False, **style
    )
    button.filepath = tab.path
    button.tab_id = tab.tab_id


def _draw_tab_context_menu(self, context):
    tab_id = getattr(context, _TAB_CONTEXT, None)
    if tab_id:
        tab = _find("", tab_id)
    else:
        button = getattr(context, "button_operator", None)
        if button is None or button.bl_rna.identifier != "PROJECT_TABS_OT_switch":
            return
        tab = _find(button.filepath, button.tab_id)
    if tab is None or tab not in _tabs:
        return
    layout = self.layout.column()
    layout.operator_context = "INVOKE_DEFAULT"
    layout.operator(PROJECT_TABS_OT_close.bl_idname, text="Close Tab", icon="X").tab_id = tab.tab_id
    if len(_tabs) > 1 and not tab.recovery_only:
        layout.operator(PROJECT_TABS_OT_close_others.bl_idname).tab_id = tab.tab_id
    layout.operator(PROJECT_TABS_OT_rename.bl_idname, text="Rename Tab…", icon="GREASEPENCIL").tab_id = tab.tab_id
    if len(_tabs) > 1:
        index = _tabs.index(tab)
        for direction, text, icon, possible in (
            ("LEFT", "Move Left", "TRIA_LEFT", index > 0),
            ("RIGHT", "Move Right", "TRIA_RIGHT", index < len(_tabs) - 1),
        ):
            row = layout.row()
            row.enabled = possible
            move = row.operator(PROJECT_TABS_OT_move.bl_idname, text=text, icon=icon)
            move.tab_id = tab.tab_id
            move.direction = direction
    self.layout.separator()


class PROJECT_TABS_MT_tabs(Menu):
    bl_idname = "PROJECT_TABS_MT_tabs"
    bl_label = "Project Tabs"
    bl_description = "All open project tabs, and ways to open more"

    def draw(self, _context):
        layout = self.layout
        layout.operator_context = "INVOKE_DEFAULT"
        dirty = _active_unsaved()
        for tab, label in _tab_labels(_tabs):
            _tab_button(layout, tab, label, dirty, icon="LAYER_ACTIVE" if tab is _active else "BLANK1")
        layout.separator()
        layout.operator(PROJECT_TABS_OT_new.bl_idname, text="New Project", icon="FILE_NEW")
        layout.operator(PROJECT_TABS_OT_open.bl_idname, text="Open Project…", icon="FILE_FOLDER")
        layout.menu(PROJECT_TABS_MT_open_recent.bl_idname)
        if len(_tabs) > 1:
            layout.separator()
            layout.operator(PROJECT_TABS_OT_close_others.bl_idname)
        if any(tab.recovery_only or (tab.draft_dirty and _original_changed(tab)) for tab in _tabs):
            layout.separator()
            layout.operator(PROJECT_TABS_OT_draft_folder.bl_idname, icon="RECOVER_LAST")


def _visible_tab_count(context):
    # The top bar also holds Blender's menus and workspace tabs. Show what
    # fits around the active tab. The menu always lists every tab.
    width = context.region.width / max(context.preferences.system.ui_scale, 0.1)
    for minimum, count in ((2600, 6), (2000, 5), (1450, 4), (1000, 3)):
        if width >= minimum:
            return count
    return 2


def _strip_bounds(context):
    count = min(len(_tabs), _visible_tab_count(context))
    if _strip_anchor is not None:
        active, start, order = _strip_anchor
        if (_active.number == active and count == len(order)
                and order == tuple(t.number for t in _tabs[start:start + count])):
            return start, count
    return max(0, min(_tabs.index(_active) - count // 2, len(_tabs) - count)), count


def _moving_buttons(row, context, visible, motion):
    # Keep the same native buttons, fonts, and theme. Build only their visible
    # portions so that the held tab can move continuously over its neighbors.
    unit = _tab_motion.widget_unit(context.preferences.system)
    width = int(_TAB_UNITS * unit)
    lookup = {tab.number: tab for tab in visible}

    def space(pixels):
        if pixels > 0:
            gap = row.row(align=True)
            # Blender truncates to whole pixels. The fraction protects against
            # float roundoff without shifting the Add button by even one pixel.
            gap.ui_units_x = (pixels + .1) / unit
            gap.separator(factor=1.0)

    end = 0
    for left, right, number in motion.spans(width, time.monotonic()):
        space(left - end)
        yield lookup[number], motion.titles[number], (right - left + .1) / unit
        end = right
    space(width * len(visible) - end)


def _draw_topbar(self, context):
    global _strip_window
    if context.region.alignment == "RIGHT" or _active is None or _active not in _tabs:
        return

    layout = self.layout
    row = layout.row(align=True)
    row.operator_context = "INVOKE_DEFAULT"
    if _drag is not None:
        # The strip holds still while a tab is being dragged.
        start, count = _drag.first, _drag.last - _drag.first + 1
    else:
        start, count = _strip_bounds(context)
        _strip_window = (start, count)
    # The menu button shows the total when some tabs do not fit.
    row.menu(PROJECT_TABS_MT_tabs.bl_idname, text=str(len(_tabs)) if count < len(_tabs) else "", icon="COLLAPSEMENU")
    manager = context.window_manager
    strip = "project_tabs_strip_b" if _strip_flip else "project_tabs_strip_a"
    visible = _tabs[start:start + count]
    moving = (_motion is not None and _motion.region == context.region
              and _motion.order == tuple(t.number for t in visible))
    if moving:
        buttons = _moving_buttons(row, context, visible, _motion)
    else:
        _strip_rebuild()
        buttons = ((tab, entry[1], _TAB_UNITS) for tab, entry in zip(visible, _strip_items[start:start + count]))
    for tab, title, units in buttons:
        item = row.row(align=True)
        item.ui_units_x = units
        item.context_string_set(_TAB_CONTEXT, tab.tab_id)
        item.prop_enum(manager, strip, tab.tab_id, text=title if units >= 1.6 else " ", translate=False)
        if tab is _active and ((_drag is None and not moving) or (moving and tab.number == _motion.held)):
            # One close button, on the tab in front. Other tabs close from
            # their right-click menu.
            item.operator(PROJECT_TABS_OT_close.bl_idname, text="", icon="X").tab_id = tab.tab_id
    # Blender copies the last context of a block into the next one it makes,
    # so the workspace tabs would otherwise carry the last tab's identity.
    row.context_string_set(_TAB_CONTEXT, "")
    row.operator(PROJECT_TABS_OT_open.bl_idname, text="", icon="ADD")
    layout.separator()


class PROJECT_TABS_preferences(AddonPreferences):
    bl_idname = __package__

    slide_ms: IntProperty(
        name="Tab Slide Time (ms)",
        description="How long other tabs slide aside and a dropped tab settles into place. "
                    "Set to 0 for instant reordering",
        default=_SLIDE_MS, min=0, max=400, soft_max=250, step=5,
    )

    undo_steps: IntProperty(
        name="Undo Steps Kept per Tab",
        description="How many undo steps stay available with Ctrl+Z after switching away from a tab "
                    "and back. Each step is one more save of the project when you leave it. 0 turns this off",
        default=_UNDO_STEPS, min=0, max=32,
    )
    undo_seconds: FloatProperty(
        name="Save Time Target",
        description="Time target for the working copy and undo history together. "
                    "With undo enabled, the newest step is kept even if it takes longer. "
                    "Loading the next project takes additional time",
        default=_UNDO_SECONDS, min=0.0, max=60.0, step=5, precision=2, subtype="TIME_ABSOLUTE",
    )

    def draw(self, _context):
        column = self.layout.column()
        column.prop(self, "slide_ms")
        column.separator()
        column.label(text="Blender forgets its undo history when another project loads.")
        column.label(text="Project Tabs keeps the last steps of each tab so Ctrl+Z still works after a switch.")
        row = column.row()
        row.prop(self, "undo_steps")
        row.prop(self, "undo_seconds")
        column.label(text="Lower the target for faster switches. Set steps to 0 to skip cross-tab undo.")
        column.separator()
        column.label(text="Background tabs keep their unsaved changes in a private recovery folder.")
        column.label(text="Unsaved tabs reopen automatically only after an interrupted session.")
        column.label(text=f"After a normal exit, remaining copies are available manually for {_DRAFT_RETENTION_DAYS} days.")
        column.operator(PROJECT_TABS_OT_draft_folder.bl_idname, icon="RECOVER_LAST")


_CLASSES = (
    PROJECT_TABS_preferences,
    PROJECT_TABS_OT_switch,
    PROJECT_TABS_OT_cycle,
    PROJECT_TABS_OT_grab,
    PROJECT_TABS_OT_undo,
    PROJECT_TABS_OT_redo,
    PROJECT_TABS_OT_move,
    PROJECT_TABS_OT_open,
    PROJECT_TABS_OT_open_native,
    PROJECT_TABS_OT_new,
    PROJECT_TABS_OT_close,
    PROJECT_TABS_OT_close_others,
    PROJECT_TABS_OT_rename,
    PROJECT_TABS_OT_draft_folder,
    PROJECT_TABS_OT_save_as,
    PROJECT_TABS_OT_quit,
    PROJECT_TABS_OT_dialog,
    PROJECT_TABS_OT_answer,
    PROJECT_TABS_MT_open_recent,
    PROJECT_TABS_MT_tabs,
)


def register():
    global _exiting, _restore_attempts
    # Blender keeps this module when the add-on is disabled and enabled again.
    _exiting = False
    _restore_attempts = 0
    for cls in _CLASSES:
        bpy.utils.register_class(cls)
    bpy.types.WindowManager.project_tabs_strip_a = _strip_property()
    bpy.types.WindowManager.project_tabs_strip_b = _strip_property()
    bpy.app.handlers.load_post.append(_load_post)
    bpy.app.handlers.save_post.append(_save_post)
    bpy.app.handlers.undo_post.append(_mark_history_changed)
    bpy.app.handlers.redo_post.append(_mark_history_changed)
    bpy.app.handlers.depsgraph_update_post.append(_mark_touched)
    bpy.app.handlers.frame_change_post.append(_mark_touched)
    bpy.types.TOPBAR_HT_upper_bar.prepend(_draw_topbar)
    bpy.types.UI_MT_button_context_menu.prepend(_draw_tab_context_menu)
    if not bpy.app.background:
        _register_file_drop()
        _register_keys()
        bpy.app.timers.register(_prune_old_drafts, first_interval=5.0, persistent=True)
    if _can_suspend():
        bpy.app.handlers.exit_pre.append(_on_exit)
        if not bpy.app.background:
            # Only interrupted sessions with unsaved working copies.
            bpy.app.timers.register(_restore_left_tabs, first_interval=0.5, persistent=True)
    if hasattr(bpy.data, "filepath"):
        _initialize()
    else:
        # Blender restricts access to the current file while enabling add-ons.
        bpy.app.timers.register(_initialize, first_interval=0.0)


def unregister():
    global _active, _recovered, _history_changed, _legacy_view_request
    global _drag, _grabbing, _pressed_tab, _exiting, _strip_anchor
    global _loading_flags, _browse_baseline, _geometry_changed, _settled_signature

    _loading_flags = _browse_baseline = None
    _color_notices.clear()
    _clear_load_notice()
    _stop_motion()
    _strip_anchor = None
    _drag, _grabbing, _pressed_tab = None, False, ""
    # Disabled, updated, or Blender is closing: tabs listed from here on were
    # left in an orderly way, not by a crash.
    _exiting = True
    _finish_manifest()
    # Blender unloads its own menus when it quits. Should they already be gone,
    # the rest of this clean-up still has to run.
    for menu, draw in (("UI_MT_button_context_menu", _draw_tab_context_menu), ("TOPBAR_HT_upper_bar", _draw_topbar)):
        menu = getattr(bpy.types, menu, None)
        if menu is not None:
            menu.remove(draw)
    _unregister_file_drop()
    _unregister_keys()
    if hasattr(bpy.app.handlers, "exit_pre") and _on_exit in bpy.app.handlers.exit_pre:
        bpy.app.handlers.exit_pre.remove(_on_exit)
    for timer in (_initialize, _continue_review, _poll_view_readers, _prune_old_drafts,
                  _restore_left_tabs, _deliver_answers):
        if bpy.app.timers.is_registered(timer):
            bpy.app.timers.unregister(timer)
    _dialogs.clear()
    _answers.clear()
    bpy.app.handlers.save_post.remove(_save_post)
    bpy.app.handlers.load_post.remove(_load_post)
    bpy.app.handlers.undo_post.remove(_mark_history_changed)
    bpy.app.handlers.redo_post.remove(_mark_history_changed)
    bpy.app.handlers.depsgraph_update_post.remove(_mark_touched)
    bpy.app.handlers.frame_change_post.remove(_mark_touched)
    del bpy.types.WindowManager.project_tabs_strip_a
    del bpy.types.WindowManager.project_tabs_strip_b
    # Blender no longer borrows strings from these dynamic enum properties.
    _strip_items.clear()
    _strings.clear()
    for cls in reversed(_CLASSES):
        bpy.utils.unregister_class(cls)
    _cleanup_drafts()
    _stash_session()
    _geometry_changed = False
    _settled_signature = None
    _tabs.clear()
    _active = None
    _recovered = False
    _history_changed = False
    _legacy_view_request = None
    _redraw_topbar()
