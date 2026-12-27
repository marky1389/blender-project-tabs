"""Headless run for Blender projects (Blender 5.3 and later): a tab keeps its project across switches.

Blender picks the active project from the path of each file it reads. Recover
Auto Save reads the tab's working copy, which lies outside every project, so
without help a tab restored with its unsaved changes comes back with no project.
"""
import os, re, sys, tempfile, hashlib, time
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import bpy
bpy.ops.wm.read_factory_settings(use_empty=False)
import _load; pt = _load.load()

_load.skip_before((5, 3, 0), "Blender projects arrived in Blender 5.3")

d = tempfile.mkdtemp(prefix="pt-projects-")
os.environ["BLENDER_USER_CONFIG"] = os.path.join(d, "config")
passed = []
def check(name, cond, extra=""):
    if not cond:
        print("FAIL:", name, extra); sys.exit(1)
    passed.append(name); print("ok  :", name)
def sha(p): return hashlib.sha256(open(p, "rb").read()).hexdigest()
def compressed(p):
    with open(p, "rb") as stream: return stream.read(4) == b"\x28\xb5\x2f\xfd"
native_dirty = [False]
@bpy.app.handlers.persistent
def _like_the_application(*_):
    # A windowed Blender clears its "modified" flag and starts a fresh undo
    # history with one step whenever a file loads. The Python module does neither.
    native_dirty[0] = False
    bpy.ops.ed.undo_push(message="Original")
@bpy.app.handlers.persistent
def _saved(*_): native_dirty[0] = False
bpy.app.handlers.load_post.append(_like_the_application); bpy.app.handlers.save_post.append(_saved)
pt._project_has_edits = lambda: pt._recovered or pt._history_changed or native_dirty[0]
x = lambda: bpy.data.objects["Cube"].location.x
def edit(value):
    bpy.data.objects["Cube"].location.x = value
    bpy.ops.ed.undo_push(message=f"x={value}"); native_dirty[0] = True
_load.unregister_at_exit(pt)

def project_root():
    project = bpy.data.project
    return os.path.normcase(os.path.realpath(project.root_path)) if project is not None else None
def norm(path): return os.path.normcase(os.path.realpath(path))
def studio_colors():
    # The ACES studio configs have no "AgX Log", which Blender's own config has.
    names = {item.identifier for item in bpy.types.ColorManagedInputColorspaceSettings.bl_rna.properties["name"].enum_items}
    return "AgX Log" not in names
def link_leftovers(root):
    meta = os.path.join(root, ".blender_project")
    return [name for name in os.listdir(meta) if name.startswith("project-tabs-")]
no_link = lambda *_args: None          # as on a volume without symbolic links
def leftovers():
    folder = pt._draft_directory
    return [name for name in os.listdir(folder) if name.startswith("project-")] if folder and os.path.isdir(folder) else []

def make_project(name):
    bpy.ops.wm.read_factory_settings(use_empty=False)
    if bpy.data.project is not None:
        bpy.ops.project.close(skip_save_check=True)
    root = os.path.join(d, name)
    check(f"project {name} created", bpy.ops.project.new(name=name, directory=root) == {"FINISHED"}
          and os.path.isdir(os.path.join(root, ".blender_project")))
    return root
def make(path, value):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    bpy.data.objects["Cube"].location.x = value
    bpy.ops.wm.save_as_mainfile(filepath=path, compress=False)
    return path

P = make_project("Film")
SHOT = make(os.path.join(P, "shots", "sh010", "shot.blend"), 1.0)   # nested below the project root
Q = make_project("Commercial")
SPOT = make(os.path.join(Q, "spot.blend"), 2.0)
bpy.ops.project.close(skip_save_check=True)
bpy.ops.wm.read_factory_settings(use_empty=False)
OUTSIDE = os.path.join(d, "loose", "outside.blend")
os.makedirs(os.path.dirname(OUTSIDE)); bpy.data.objects["Cube"].location.x = 3.0
bpy.ops.wm.save_as_mainfile(filepath=OUTSIDE, compress=False)
fake = os.path.join(d, "not-a-project"); os.makedirs(fake)
open(os.path.join(fake, ".blender_project"), "w").close()               # a file, not a folder
FAKE = os.path.join(fake, "file.blend"); bpy.ops.wm.save_as_mainfile(filepath=FAKE, copy=True)

# --- finding a file's project the way Blender does
check("a file below a project folder belongs to it", norm(pt._project_root_of(SHOT)) == norm(P))
check("a file outside every project belongs to none", pt._project_root_of(OUTSIDE) == "")
check("a .blender_project file is not a project", pt._project_root_of(FAKE) == "")
check("an Untitled tab belongs to none", pt._project_root_of("") == "")

bpy.ops.wm.read_factory_settings(use_empty=False)
pt.register()
bpy.ops.project_tabs.open(filepath=SHOT)
tab_shot = pt._active
check("opening a project file in a tab activates its project", project_root() == norm(P), project_root())
bpy.ops.project_tabs.open(filepath=OUTSIDE)
tab_out = pt._active
check("a file outside any project clears it, as in Blender", project_root() is None)
bpy.ops.project_tabs.open(filepath=SPOT)
tab_spot = pt._active
check("another project's file activates that project", project_root() == norm(Q))

# --- the reported case: unsaved edits in a project file, away and back
go = lambda tab: bpy.ops.project_tabs.switch(tab_id=tab.tab_id)
go(tab_shot); h_shot = sha(SHOT)
edit(10.0); edit(11.0)
check("leave the edited project tab", go(tab_out) == {"FINISHED"} and project_root() is None and tab_shot.draft_dirty)
before_restore = tab_shot.draft_stamp
pt._report_sink = []
check("come back to it", go(tab_shot) == {"FINISHED"} and bpy.data.filepath == SHOT, bpy.data.filepath)
check("the edits are back", x() == 11.0)
check("the tab is back in its project", project_root() == norm(P), project_root())
check("without a warning", pt._report_sink == [], pt._report_sink)
pt._report_sink = None
check("the project file was not written", sha(SHOT) == h_shot)
check("no copy is left behind", leftovers() == [], leftovers())
check("nor anything inside the project", link_leftovers(P) == [], link_leftovers(P))
check("the tab still counts as unsaved", pt._tab_unsaved(tab_shot) and pt._recovered)
check("its working copy is still the one listed", tab_shot.draft_path and os.path.isfile(tab_shot.draft_path))
check("the project link preserves the entire working-copy stamp, including ctime",
      before_restore == tab_shot.draft_stamp == pt._file_stamp(tab_shot.draft_path, follow_symlinks=False))
check("Blender's packing setting is unchanged", bpy.data.use_autopack is False)

# --- straight from one project's unsaved tab to another's, and back
edit(12.0)
check("edited tab to the other project", go(tab_spot) == {"FINISHED"} and project_root() == norm(Q) and x() == 2.0)
edit(20.0)
check("and back: first project again", go(tab_shot) == {"FINISHED"} and project_root() == norm(P) and x() == 12.0)
check("the second project's tab comes back in its own project",
      go(tab_spot) == {"FINISHED"} and project_root() == norm(Q) and x() == 20.0)
go(tab_shot)

# --- Ctrl+Z across a switch restores working copies too
check("undo across the switch is offered", bpy.ops.project_tabs.undo.poll())
check("undo across the switch keeps the project",
      bpy.ops.project_tabs.undo() == {"FINISHED"} and project_root() == norm(P) and bpy.data.filepath == SHOT)
check("redo too", bpy.ops.project_tabs.redo() == {"FINISHED"} and project_root() == norm(P) and x() == 12.0)

# --- saving afterwards: the user's file, as Blender would write it
check("Ctrl+S saves the project file", bpy.ops.wm.save_mainfile() == {"FINISHED"} and sha(SHOT) != h_shot)
check("still uncompressed, as it was", not compressed(SHOT))
check("still in its project", project_root() == norm(P))

# --- autopack stays off the open project while reconnecting
edit(13.0); bpy.data.use_autopack = True
img_path = os.path.join(d, "loose", "tex.png")
img = bpy.data.images.new("Tex", 4, 4); img.filepath_raw = img_path; img.file_format = "PNG"; img.save()
bpy.data.images.remove(img); img = bpy.data.images.load(img_path)
go(tab_out); go(tab_shot)
check("an external image is not packed by the reconnect", bpy.data.images["tex.png"].packed_file is None)
check("and Auto Pack is still on", bpy.data.use_autopack is True)
bpy.data.use_autopack = False

# --- when Blender does not reconnect, say so and keep the tab
edit(14.0)
go(tab_out)
real_fits = pt._native_path_fits
# Make only the reconnecting copy fail, as a full disk would.
pt._native_path_fits = lambda path: not path.endswith("Project.blend@") and real_fits(path)
real_link = pt._link_into_project; pt._link_into_project = no_link
pt._report_sink = []
try:
    check("a failed reconnect still opens the tab", go(tab_shot) == {"FINISHED"} and x() == 14.0 and bpy.data.filepath == SHOT)
finally:
    pt._native_path_fits = real_fits; pt._link_into_project = real_link
check("the user is told how to reconnect it",
      any("Save the tab to reconnect it" in message for message in pt._report_sink), pt._report_sink)
pt._report_sink = None
check("saving reconnects it, as the notice says", project_root() is None
      and bpy.ops.wm.save_mainfile() == {"FINISHED"} and project_root() == norm(P))
pt._report_sink = []
check("the notice is not repeated on the next switch", go(tab_out) == {"FINISHED"} and pt._report_sink == [], pt._report_sink)
pt._report_sink = None

# --- a project with its own color configuration
go(tab_shot)
bpy.data.project.ocio_config = "ACES_2_0_STUDIO"
check("the project now has its own colors", bpy.ops.project.config_save() == {"FINISHED"})
check("Blender applies them when it opens the file", bpy.ops.wm.revert_mainfile() == {"FINISHED"} and studio_colors())
scene = bpy.context.scene
def choices(owner, prop):
    # Dynamic enums list their items only in the error for a value that is not one of them.
    try:
        setattr(owner, prop, "\u0000not a choice")
    except TypeError as error:
        return re.findall(r"'([^']+)'", str(error).split(" in ", 1)[-1])
    return []
scene.view_settings.view_transform = next(c for c in choices(scene.view_settings, "view_transform")
                                          if c != scene.view_settings.view_transform)
chosen = (scene.display_settings.display_device, scene.view_settings.view_transform)
edit(15.0)
go(tab_out)
pt._report_sink = []
check("restored with unsaved changes", go(tab_shot) == {"FINISHED"} and x() == 15.0 and project_root() == norm(P))
check("read inside its project: the project's colors at once", studio_colors())
check("and the display and view chosen there, unchanged",
      (bpy.context.scene.display_settings.display_device, bpy.context.scene.view_settings.view_transform) == chosen,
      ((bpy.context.scene.display_settings.display_device, bpy.context.scene.view_settings.view_transform), chosen))
check("nothing to tell the user", pt._report_sink == [], pt._report_sink)
check("nothing left inside the project", link_leftovers(P) == [], link_leftovers(P))
pt._report_sink = None

# --- where no link can be made there: reconnect and say so
real_link = pt._link_into_project; pt._link_into_project = no_link
edit(15.5); go(tab_out)
pt._report_sink = []
check("restored without a link", go(tab_shot) == {"FINISHED"} and x() == 15.5 and project_root() == norm(P))
check("Blender read the working copy with its own colors (Blender's limit)", not studio_colors())
check("the user hears about the colors once", sum("color configuration" in m for m in pt._report_sink) == 1, pt._report_sink)
edit(16.0); go(tab_out)
pt._report_sink = []
check("and not again for the same tab", go(tab_shot) == {"FINISHED"} and pt._report_sink == [], pt._report_sink)
pt._report_sink = None
check("saving and reverting opens it with the project's colors",
      bpy.ops.wm.save_mainfile() == {"FINISHED"} and bpy.ops.wm.revert_mainfile() == {"FINISHED"}
      and bpy.data.filepath == SHOT and project_root() == norm(P) and x() == 16.0 and studio_colors())
check("revert keeps the tab", pt._active is tab_shot and len([t for t in pt._tabs if t.path == SHOT]) == 1)

# --- a note given where nobody shows it (a quit review bringing the tab forward) is not used up
pt._color_notices.discard(tab_shot.tab_id)
edit(17.0); go(tab_out)
pt._load_tab(tab_shot)
check("a note nobody showed is kept for later", pt._load_notice and tab_shot.tab_id not in pt._color_notices)
check("the next load drops it unshown", go(tab_out) == {"FINISHED"} and not pt._load_notice
      and tab_shot.tab_id not in pt._color_notices)
bpy.ops.project_tabs.move(tab_id=tab_out.tab_id, direction="FIRST")
check("tab order", [t.path for t in pt._tabs] == [OUTSIDE, SHOT, SPOT], [t.label for t in pt._tabs])
pt._report_sink = []
check("closing the front tab opens the next one",
      bpy.ops.project_tabs.close(tab_id=tab_out.tab_id) == {"FINISHED"} and pt._active is tab_shot and x() == 17.0)
check("and gives that tab's note", sum("color configuration" in m for m in pt._report_sink) == 1, pt._report_sink)
pt._report_sink = None
pt._link_into_project = real_link

# --- a project folder that cannot be written: the link cannot be made, the reconnect works
meta = os.path.join(P, ".blender_project")
if os.name != "nt" and os.geteuid() != 0:
    edit(18.0); go(tab_out)
    os.chmod(meta, 0o555)
    try:
        check("a read-only project still restores the tab in its project",
              go(tab_shot) == {"FINISHED"} and x() == 18.0 and project_root() == norm(P))
    finally:
        os.chmod(meta, 0o755)
    check("and writes nothing there", link_leftovers(P) == [])
# --- a familiar folder name and an old timestamp alone do not imply ownership
old_folder = os.path.join(meta, "project-tabs-old"); os.mkdir(old_folder)
user_data = os.path.join(old_folder, "user-data.blend")
with open(user_data, "wb") as stream: stream.write(b"belongs to the user")
user_hash = sha(user_data)
os.utime(old_folder, (time.time() - 7200, time.time() - 7200))
pt._tidy_project_links(meta)
check("a stale project-tabs-* directory with user data survives cleanup",
      os.path.isfile(user_data) and sha(user_data) == user_hash)
own = pt._link_into_project(tab_shot, tab_shot.draft_path)
if own:
    folder, alias = own
    check("the alias is a symbolic link to this exact draft",
          os.path.islink(alias) and os.path.samefile(alias, tab_shot.draft_path))
    pt._tidy_project_links(meta)
    check("a fresh link from another running Blender is not removed", os.path.islink(alias))
    os.utime(folder, (time.time() - 7200, time.time() - 7200))
    pt._tidy_project_links(meta)
    check("a stale owned alias is removed without changing the draft",
          not os.path.lexists(folder) and tab_shot.draft_stamp == pt._file_stamp(tab_shot.draft_path, follow_symlinks=False))
    folder, alias = pt._link_into_project(tab_shot, tab_shot.draft_path)
    os.unlink(alias)
    with open(alias, "wb") as stream: stream.write(b"new user data")
    replaced_hash = sha(alias)
    pt._remove_project_link(folder, tab_shot.draft_path)
    os.utime(folder, (time.time() - 7200, time.time() - 7200))
    pt._tidy_project_links(meta)
    check("neither immediate nor stale cleanup deletes a replacement file",
          os.path.isfile(alias) and sha(alias) == replaced_hash)
    third = os.path.join(d, "redirect")
    os.mkdir(third)
    os.symlink(meta, os.path.join(third, ".blender_project"), target_is_directory=True)
    linked_project = pt.Project(os.path.join(third, "redirect.blend"), draft_stamp=tab_shot.draft_stamp)
    check("a symlinked metadata directory cannot receive a draft alias",
          pt._link_into_project(linked_project, tab_shot.draft_path) is None)
bpy.data.project.ocio_config = "BLENDER"; bpy.ops.project.config_save()

# --- an Untitled tab is left to Blender, which keeps the current project for new files
go(tab_shot)
check("new tab from a project tab", project_root() == norm(P) and bpy.ops.project_tabs.new() == {"FINISHED"} and bpy.data.filepath == "")
check("Untitled tab in the current project, as File > New does", project_root() == norm(P))

blank = pt._active
edit(47.0)
check("leave a project Untitled for another project", go(tab_spot) == {"FINISHED"} and project_root() == norm(Q))
check("the Untitled draft returns to the project where it was created",
      go(blank) == {"FINISHED"} and not bpy.data.filepath and project_root() == norm(P) and x() == 47.0)
bpy.data.project.name = "Unsaved project configuration"
assert bpy.data.project.is_dirty
pt._report_sink = []
try:
    blocked = go(tab_spot)
except RuntimeError:
    blocked = {"CANCELLED"}
check("a switch cannot discard a modified project configuration",
      blocked == {"CANCELLED"} and pt._active is blank and x() == 47.0
      and bpy.data.project.name == "Unsaved project configuration" and bpy.data.project.is_dirty)
pt._report_sink = None
from unittest.mock import patch
from types import SimpleNamespace
with patch.object(pt, "_quit_now") as direct, patch.object(pt, "_begin_review") as review:
    for choice in ("ASK", "SAVE", "DISCARD"):
        check("unsaved project settings survive quit " + choice,
              bpy.ops.project_tabs.quit(action=choice) == {"CANCELLED"} and not direct.called
              and not review.called and bpy.data.project.is_dirty and pt._active is blank)
with patch.object(pt, "_keep_recovery_copy", side_effect=AssertionError("reached native quit")):
    try:
        pt._quit_now(bpy.context, [blank])
    except RuntimeError as error:
        check("a late change to project settings stops the final quit",
              "configuration" in str(error) and not blank.declined)
    else:
        raise AssertionError("Quit missed the unsaved project")
destination = os.path.join(d, "other-root.blend")
queue = SimpleNamespace(pending=[blank], waiting=True, source=pt._review_source())
operator = SimpleNamespace(_review=queue, filepath=destination, directory="", filename="", report=lambda *_: None)
with patch.object(pt, "_review", queue):
    check("review Save As cannot leave an unsaved project configuration",
          pt.PROJECT_TABS_OT_save_as.execute(operator, bpy.context) == {"CANCELLED"}
          and not os.path.exists(destination) and pt._active is blank and bpy.data.project.is_dirty)
bpy.ops.project.config_save()
check("explicitly saving the project configuration allows the switch", go(tab_spot) == {"FINISHED"})
prior = blank.draft_path
try:
    blank.untitled_root = os.path.join(d, "unavailable-project")
    pt._report_sink = []
    try:
        blocked = go(blank)
    except RuntimeError:
        blocked = {"CANCELLED"}
    check("an unavailable project leaves the current file and the Untitled copy intact",
          blocked == {"CANCELLED"} and pt._active is tab_spot and os.path.isfile(prior))
finally:
    blank.untitled_root = P
    pt._report_sink = None
check("an available project can resume after a failed attempt",
      go(blank) == {"FINISHED"} and x() == 47.0 and project_root() == norm(P))

print(f"\nALL {len(passed)} PROJECT CHECKS PASSED")
