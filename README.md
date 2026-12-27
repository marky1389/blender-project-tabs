# Project Tabs 1.8.2 for Blender

Open multiple projects in Blender’s top bar. Each tab remembers its own edits,
save path, camera framing and recent undo steps. The tabs share Blender’s
windows and workspace layout. Only one project is active in the editor at a time.

## Install or update

[Download project_tabs-1.8.2.zip](https://github.com/marky1389/blender-project-tabs/raw/refs/heads/builds/1.8.2/dist/project_tabs-1.8.2.zip)
from the versioned builds branch. Use this ZIP for Blender's extension installer.

Save important work in each open tab before updating. Open **Edit → Preferences
→ Add-ons**, use the top-right menu and choose **Install from Disk**. Select
the extension ZIP without unpacking it. Enable **Project Tabs** if necessary.

Use Blender 5.2 or later for background drafts, recovery and undo across switches.
The older save-prompt mode remains available for Blender 4.2 through 5.1.
If an update retains an older time setting, **Save Time Target** in the add-on
preferences controls the speed and undo tradeoff.

## Use

| To do this | Do this |
| --- | --- |
| Open a project in a new tab | Click **+**, use **File → Open** / **Open Recent**, or drop a `.blend` on the top bar |
| Switch tabs | Click a tab, or press **Ctrl+Alt+Page Down** / **Page Up** |
| Reorder tabs | Hold a tab and drag it left or right. **Esc** or right-click puts it back. Also: right-click → **Move Left** / **Move Right**, or **Ctrl+Alt+Shift+Page Down** / **Page Up** |
| Close a tab | Click the **×** on the tab in front, or right-click any tab → **Close Tab** |
| Rename a tab | Right-click → **Rename Tab…** (the file keeps its name) |
| See every tab | Open the **☰** menu at the left of the strip. It shows the tab count when some tabs do not fit |
| Start a blank project | **☰ → New Project** |
| Close everything else | Right-click → **Close Other Tabs** (tabs with unsaved changes stay open) |
| Quit, deciding for each unsaved tab | **File → Quit** or **Ctrl+Q** (see *Closing and quitting*) |

Dropping a `.blend` anywhere else in Blender shows Blender's usual
Open / Link / Append choice, with **Open in New Tab** added on Blender 5.2+.

On macOS, **Cmd** takes the place of **Ctrl** for Undo, Redo, and Open, and
**Page Up** / **Page Down** are **Fn+↑** / **Fn+↓**.

### Smooth tab dragging

Hold a tab and move it left or right. The tab follows your pointer and the
others slide aside as you cross their centers. Release to settle into place,
or press **Esc** or right-click to return to the original order. You can
reorder an inactive tab without loading that project.

In **Preferences → Add-ons → Project Tabs**, adjust **Tab Slide Time (ms)**.
The default is 140 ms. Lower values make the movement quicker. Set it to 0
to switch off smoothing. Dragging stays within the visible tabs. To move
farther, use the tab's right-click menu or the keyboard shortcuts above.

### Each tab is its own project

- Switching works from any mode. You come back to the same mode, selection,
  3D view, and unsaved image edits you left.
- Unsaved changes travel with their tab. A tab with unsaved work shows `*`,
  also while it is in the background. Nothing is written to your `.blend`
  until you save it with Blender's normal **Save** or **Save As**.
- Opening a project from an untouched Untitled tab replaces that tab.
- Opening a file that already has a tab switches to it.

### What stays separate

The add-on keeps each project's data in its own file or working copy.
It remembers the active scene, layer, camera framing, local camera, shading,
overlays, and text and image editor selections for matching screens. It
resolves those selections against the file you just opened. Moving two
same-named tabs keeps their numbered labels attached to the right files.

In Blender 5.3, a new Untitled tab starts in the current Blender project and
remembers it until **Save As**. Save pending changes to the Blender project
configuration before switching or quitting. During recovery the add-on can use a
temporary symbolic link in the project's metadata folder to load its color
configuration. If the folder is read-only or links are unavailable, it tries
to reconnect the project and warns if the colors need checking. Review those
settings before saving.

Blender preferences, the arrangement of editors, running add-ons, and
external files remain shared. When two projects reference the same texture
on disk, saving that texture affects both. Use independent copies or pack
resources if you need separate assets. Paint buffers travel in the drafts.
Use **Image → Save All Images** or pack the images to keep edits permanently.
Saving from the close or quit dialog stops if an image cannot be saved or
new edits arrive before the tab closes.

### Undo in each tab

Blender clears its native history when it loads another file. On departure,
Project Tabs takes a working copy when needed and walks back recent undo
steps, storing them as private files. When native undo runs out, **Ctrl+Z**
loads the preceding copy. **Ctrl+Shift+Z** moves forward. Use **Cmd** on
macOS. Blender’s Edit menu only shows native history.

- **Undo Steps Kept per Tab** defaults to 8. Zero turns off undo across
  switches. It leaves working copies of unsaved tabs enabled.
- **Save Time Target** defaults to 0.20 seconds. The estimate includes the
  current working copy and the cost of stepping back and writing each file.
  The target is flexible. A required working copy and the most recent
  available step can take longer. Loading the destination takes extra time.
- Large files may keep fewer steps. Increase the target for longer history
  or reduce it for faster switches. A new edit ends redo. If you move
  backward through changes made after returning, the newest state can be
  redone but intermediate native steps may be lost.
- Loading a stored step can take as long as opening the project. Undo
  files are local to this session and discarded when their tab closes.

### Closing and quitting

- A tab without unsaved changes closes at once.
- A tab with unsaved changes asks, in a Blender dialog laid out like Blender's
  own: **Save changes before closing?** with **Save**, **Don't Save**, and
  **Cancel**. Saving a background tab brings it forward, saves it, closes it,
  and returns you to where you were. An Untitled tab asks for a file name.
- **File → Quit** and **Ctrl+Q** go through the tabs with unsaved changes one
  at a time, starting with the tab in front and then from left to right. Each
  tab is brought forward, with its changes on screen, and Blender asks **Save
  changes before quitting?**:
  - **Save** saves it (an Untitled tab asks for a file name), then moves on
    to the next unsaved tab.
  - **Don't Save** moves on without saving it.
  - **Cancel** (or **Esc**) stops right there, on that tab. Nothing else
    changes, and you can keep working.

  After the last tab, Blender quits. Tabs without unsaved changes are not
  asked about.
- **Closing Blender’s window** or using a system quit command can show
  Blender’s own prompt for the active tab only. Use **File → Quit** for a
  decision on every unsaved tab. Starting Blender after an ordinary exit
  does not reopen background tabs. Unreviewed working copies remain
  available through **Open Recovery Folder** for 30 days.

## Good to know

- The editor loads one project at a time. Switching tabs reloads the
  other project. Running jobs (renders, bakes) stop when you switch.
- Dragging moves a tab among the tabs currently shown in the top bar. Use the
  right-click **Move** commands to carry it further.
- Tabs share the arrangement of windows and workspaces. Project Tabs remembers
  separate 3D views, including camera zoom, pan, locking and local camera
  selection. It also stores geometry for inactive workspace screens.
  Local View and Local Collections operators require a visible window.
- On first open, a low-priority Blender process reads the saved view with
  scripts disabled. The editor can be used immediately. Navigation takes
  priority over a late result. At most one view reader runs, and subsequent
  visits use remembered view data. If no view is available, the scene is framed.

- Tabs follow your **Auto Run Python Scripts** preference and its excluded
  folders, the same as **File → Open Recent**. **File → Open with Blender…**
  opens Blender's own file picker with its Trusted Source and Load UI options.
- Pending asset catalog edits are saved when you switch, because Blender drops
  them when another file loads.
- After a tab has been in the background, Blender may write the next **Save**
  compressed. Set **Compress** in **Save As** if you need it off.
- An Untitled project that uses a custom app template or relative external
  paths needs one **Save As** before it can move to the background.
- On macOS, **Cmd+Q** goes to macOS before Blender sees it and closes Blender
  the way its window's close button does. Use **Ctrl+Q** or **File → Quit**
  to go through each unsaved tab.
- Blender versions use separate configuration and recovery folders.

## Recovery and file conflicts

**After an interruption** the next interactive start checks that the prior
session is no longer running, that its list was explicitly left open and
that a draft still exists. Only unsaved working copies can return.
A force-quit or a power failure has the same effect as a crash. Changes to
the foreground tab since its last snapshot may only be in Blender’s
**File → Recover → Auto Save**. Save often.

**After a normal exit** the recovery list is closed. Unreviewed drafts and
copies left by choosing **Don’t Save** during the quit review are available
manually for 30 days. Choosing **Don’t Save** when closing an individual
tab discards that tab’s ordinary working copy. Disabling the extension
also closes its list. Re-enabling it in the same Blender process can adopt
the existing tabs.

**If the original changes** a clean tab loads the newer file. An unsaved
copy that cannot safely replace the project stays separate as a **Conflict**
tab. This can also happen when a draft was replaced externally, the project
has disappeared, or the same file is already being edited. A missing draft
falls back to its saved file when available. A missing Untitled draft cannot
be restored.

**For manual recovery**, use **Preferences → Add-ons → Project Tabs → Open
Recovery Folder**. Locate the desired session and draft. Open it with
**File → Recover → Auto Save** and use **Save As** to choose a new filename.
Pending crash lists and unreadable lists are protected from routine cleanup.

## Older Blender versions

Blender 4.2 to 5.1 cannot restore a project's save path from a working copy.
There, switching away from a project with unsaved changes uses Blender's
Save / Discard / Cancel prompt, and the File menu and Quit are left as they
are. Use 5.2 or later for the complete workflow.

## Changes in 1.8.2

This release fixes repeated paint edits, project and viewport state, rapid
switching, history rollback and handling of replaced files. It includes
the smooth tab dragging introduced in 1.8.1. See [CHANGELOG.md](CHANGELOG.md)
for release history.

## Development and validation

The extension root contains the manifest and Python modules. Build a ZIP
with `blender --command extension build` in this directory. [Tests and reproduction instructions](tests/README.md)
are available with the source. Test files are excluded from the installable ZIP.

Linux tests use Blender 5.3.1 and 5.2.6 LTS, including real Blender windows
with software OpenGL. Native Windows and macOS behavior still needs testing.
No measurement on these fixtures predicts the time to rebuild a specific
project’s shaders, linked dependencies or simulations.

## Contributors

[ChatGPT (OpenAI Codex)](https://github.com/codex) implemented the original
Project Tabs. Claude (Anthropic) reworked the interaction model in 1.3 and
added per-tab undo, the speed work and the reliability fixes in 1.4–1.6, and
the tab-by-tab quit and the reopening of unsaved tabs in 1.7.
