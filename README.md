# Project Tabs for Blender

Open independent `.blend` files as tabs in Blender's top bar.

## Install

In Blender 4.2 or newer, open **Edit → Preferences → Add-ons**. In the
top-right menu, select **Install from Disk** and choose the extension ZIP
without unpacking it. Enable **Project Tabs** if Blender leaves it disabled.

## Use

- Click **+** in the top bar to choose a `.blend` file.
- Click a project tab to switch to it. Hover for the full file path.
- Right-click a tab and choose **Nickname Tab…** to give it a display name
  for the current session. Clear the field to restore the filename.
- Right-click a saved tab and choose **Preload Tab Files** before switching.
  The Project Tabs dropdown shows progress, completion, and a cancel button.
- Duplicate display names receive numbers. Hover over any tab to check its
  full file path.
- Open the dropdown next to **+** to see all tabs or start a new project.
- Click **×** on a tab to close it. You can close inactive tabs from the dropdown.
  Closing the active tab skips unavailable neighbors and opens a blank project
  if no other tab can load.
- **File → Open** also adds the opened project to the strip. **Save As**
  updates the active tab to the new path.

Tabs are kept for the current Blender session. Blender loads one project at
a time, so a switch reloads the selected file and its saved workspaces. Undo
history and running jobs reset on a project load. Blender restores the
destination's saved window layout, which can close extra windows.

The add-on checks the destination path once before handing the load to Blender.
Blender's save prompt lets you save, discard, or cancel when switching away
from unsaved work. Tab switching still checks for edits when the global Save
Prompt is off, including asset catalog edits. It also confirms before leaving
an autosave recovery whose changes Blender marks as clean. To keep edits when
closing a tab, save the project before clicking **×**. Save an Untitled project
to keep it in the strip when you
switch away. If the switch prompt opens Save As for an Untitled project,
click the destination tab again after saving.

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

## Validation

Installed and tested on Linux in Blender 5.0.0, 5.0.1, 5.1.2, and 5.2.3 LTS.
Tests compared file hashes and reopened saved projects to verify that edits
landed in the intended files. They also covered failed saves, canceled
switches, Save As, and Save Copy.

To run the path regression tests in disposable project folders on Linux:

```sh
blender --background --factory-startup --python-exit-code 1 --python tests/path_safety.py
```

## Contributors

[ChatGPT (OpenAI Codex)](https://github.com/codex) implemented Project Tabs and validated its Blender compatibility and save-path behavior.
