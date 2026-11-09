# Project Tabs for Blender

Open independent `.blend` files as tabs in Blender's top bar.

## Install

In Blender 4.2 or newer, open **Edit → Preferences → Add-ons**. In the
top-right menu, select **Install from Disk** and choose the extension ZIP
without unpacking it. Enable **Project Tabs** if Blender leaves it disabled.

## Use

- Click **+** in the top bar to choose a `.blend` file.
- Click a project tab to return to its working state. Hover for the full file
  path. An asterisk marks detected unsaved changes, including while a tab is
  inactive.
- Right-click a tab and choose **Nickname Tab…** to give it a display name
  for the current session. Clear the field to restore the filename.
- Right-click a saved tab and choose **Preload Tab Files** before switching.
  The Project Tabs dropdown shows progress, completion, and a cancel button.
- Duplicate display names receive numbers. Hover over any tab to check its
  full file path.
- Open the dropdown next to **+** to browse tabs or start a new project.
  Use the **Page** control to jump to any group of tabs.
- Click **×** on a tab to close it. You can close inactive tabs from the dropdown.
  Closing the active tab skips unavailable neighbors and opens a blank project
  if no other tab can load.
- **File → Open** also adds the opened project to the strip. **Save As**
  updates the active tab to the new path.

## Working state and recovery

On Blender 5.2 or newer, switching through the tab strip checkpoints the
current project in a private local cache and resumes the selected tab's
checkpoint. It leaves the original `.blend` files alone. Use normal **Save**
or **Save As** to write a project. Save As gives an Untitled tab its first path.
Blender can omit the asterisk for direct Python edits. The checkpoint still
includes the live project data in that case.
On older Blender versions, the tab strip uses the Save/Discard/Cancel workflow
because those versions lack the autosave API needed to restore the native
save destination.

Blender loads one project at a time. Project data and workspace state can
round-trip, while Undo history and running jobs reset on load. The destination's
window layout can close extra windows. Switch from Object Mode, and save or
pack modified images and resolve pending asset catalogs before switching.
Untitled projects using a custom app template, automatic script execution, or
relative external resources need a first Save As before they can be checkpointed.

If a checkpoint fails, the current tab stays open. If the original file
changes on disk, automatic restore stops to protect both versions. Choose
**Open Draft Folder** in the dropdown to locate the working copy. Use
Blender's **File → Recover → Auto Save** for a named project checkpoint, then
**Save As** to a separate path if the original changed. For an Untitled
checkpoint, open the copy as a `.blend` file and use **Save As**.

Closing an inactive tab keeps its checkpoint for recovery. The tab strip is
session-based, and checkpoints remain available in the Draft Folder after
Blender exits. Edits made after the last checkpoint remain in the active
Blender project until the next switch or save, with Blender's normal autosave
handling active work.

## Review unsaved tabs before quitting

On Blender 5.2 or newer, **File → Quit**, **Ctrl+Q**, and **Review Tabs and
Quit** in the tab dropdown show each unsaved project in order. Choose **Save**
to write it, **Save As** to choose a new `.blend` path, or **Keep Draft** to
leave its checkpoint available in the Draft Folder. **Cancel** stops quitting.
An Untitled project opens the Save As file browser when you choose Save.
If a save or checkpoint fails, the review stops and Blender stays open.

Native window-close requests and the macOS application menu or **Cmd+Q** go
through Blender's own quit workflow. Inactive checkpoints remain available.
On a normal native exit, Project Tabs also tries to checkpoint the live tab
when it can do so safely. Use **File → Quit** for the full review on macOS.

Automatic Python script execution is disabled when the add-on loads a file
from a tab. If a trusted project requires auto-run scripts or scripted drivers,
open it through Blender's native File → Open and use Blender's trust controls.

## Preloading a tab

Preload reads up to 512 MiB into the operating system's file cache, starting
with the selected `.blend` and then its known linked libraries and ordinary
external image textures. The add-on records those dependency paths while a
tab is active. Packed assets are already in the project or library files.
The read runs in a separate process and stops when you switch or save.
Preloading creates no project copies and leaves Blender in charge of its
shader and GPU caches.

This can help when files have fallen out of the operating system's cache.
Blender still deserializes the project, evaluates the scene, and prepares
the viewport. Those stages can dominate large or shader-heavy scenes.

## Save behavior

Project Tabs opens the selected file at its original pathname. Blender's
normal **Save** and **Save As** commands write to the active project. **Save
Copy** leaves the active save destination unchanged. The add-on tracks each
project by its path, including projects that have the same filename in
different folders, and rejects paths too long for Blender's file loader.
Blender's autosave recovery can enable compression for the next native Save.
Choose the desired **Compress** setting in Save As when it matters.

## Validation

Installed and tested on Linux in Blender 5.0.0, 5.0.1, 5.1.2, and 5.2.3 LTS.
Tests compared file hashes and reopened saved projects to verify that edits
landed in the intended files. They also covered failed saves, canceled
switches, Save As, and Save Copy.

To run the path and draft regression tests in disposable project folders on Linux:

```sh
blender --background --factory-startup --python-exit-code 1 --python tests/path_safety.py
blender --background --factory-startup --python-exit-code 1 --python tests/draft_safety.py
```

## Contributors

[ChatGPT (OpenAI Codex)](https://github.com/codex) implemented Project Tabs and validated its Blender compatibility and save-path behavior.
