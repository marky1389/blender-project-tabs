# Project Tabs for Blender

Keep several `.blend` projects open as tabs in Blender's top bar and move
between them the way you would in a browser.

## Install

In Blender 4.2 or newer, open **Edit → Preferences → Add-ons**. In the
top-right menu, select **Install from Disk** and choose the extension ZIP
without unpacking it. Enable **Project Tabs** if Blender leaves it disabled.
Blender 5.2 or newer is needed for tabs that keep unsaved work in the
background (see *Older Blender versions* below).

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

### Each tab is its own project

- Switching works from any mode. You come back to the same mode, selection,
  3D view, and unsaved image edits you left.
- Unsaved changes travel with their tab. A tab with unsaved work shows `*`,
  also while it is in the background. Nothing is written to your `.blend`
  until you save it with Blender's normal **Save** or **Save As**.
- Opening a project from an untouched Untitled tab replaces that tab.
- Opening a file that already has a tab switches to it.

### Undo in each tab

Blender forgets its undo history whenever another file loads, and offers no
way to keep it. Project Tabs works around that: when you leave a tab it steps
back through that project's last undo steps and keeps each one as a working
copy. When you come back, **Ctrl+Z** carries on through those steps once
Blender's own (fresh) history runs out, and **Ctrl+Shift+Z** steps forward
again. Each tab has its own steps.

What to expect:

- Undo steps made since you came back are instant, as always. A step from
  before the switch reloads the project at that step, so it takes about as
  long as switching tabs.
- Each kept step is one more save of the project when you leave the tab.
  **Preferences → Add-ons → Project Tabs** sets how many steps are kept
  (8 by default, 0 turns it off) and how much time a switch may spend on them
  (4 seconds by default). The latest step is always kept. A project that is
  slow to save keeps fewer.
- Making a new change after stepping back ends redo, as in any editor. If you
  step back past changes you made after returning, the newest of them stays
  reachable with redo; the steps in between do not.
- **Edit → Undo** in the menu only knows Blender's own history. Use the
  shortcut for steps from before a switch.
- A tab that comes back with unsaved changes shows `*`, and Blender's title
  bar marks the project as modified, the same as before you switched away.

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
- **Closing Blender's window** (its close button, **Alt+F4**, or **Cmd+Q** on
  macOS): Blender gives add-ons no way to step in here, so the only question
  you get is Blender's own **Save changes before closing?** about the tab in
  front, as without Project Tabs. A tab that came back with unsaved changes
  counts as changed for that question too. The tabs behind it are not lost:
  the next time Blender starts, every tab you were not asked about opens again
  with its unsaved changes, and a message lists them. Use **File → Quit** or
  **Ctrl+Q** when you want to go through every tab before Blender closes.

There is nothing to preload and no cache to manage.

## Good to know

- Blender holds one project in memory at a time, so switching tabs loads the
  other project. Running jobs (renders, bakes) stop when you switch.
- Dragging moves a tab among the tabs currently shown in the top bar. Use the
  right-click **Move** commands to carry it further.
- Tabs keep your current windows and workspaces. The first time a project is
  opened, its saved 3D view is read in the background and applied a moment
  after the project appears, unless you have already moved the view.
- Tabs follow your **Auto Run Python Scripts** preference and its excluded
  folders, the same as **File → Open Recent**. **File → Open with Blender…**
  opens Blender's own file picker with its Trusted Source and Load UI options.
- Pending asset catalog edits are saved when you switch, because Blender drops
  them when another file loads.
- After a tab has been in the background, Blender may write the next **Save**
  compressed. Set **Compress** in **Save As** if you need it off.
- An Untitled project that uses a custom app template or relative external
  paths needs one **Save As** before it can move to the background.
- Blender 5.3 projects (a folder with a `.blender_project` folder) follow the
  tab in front: a tab whose file lies in a project brings that project with
  it, including when it comes back with unsaved changes, and with the
  project's color configuration. To get that, Project Tabs reads the tab's
  working copy through a hard link (a second name, nothing copied) in a
  private folder inside the project's `.blender_project` folder, removed
  right after. Where no link can be made there (another drive, a read-only
  project, no hard links), the project is reconnected after the read, and a
  project with its own colors (ACES, a custom OpenColorIO file) shows
  Blender's default colors until the file is opened again; Project Tabs says
  so the first time. An Untitled tab stays in the project that was active
  when it was made or last shown, as **File → New** does.
- **File → External Data → Automatically Pack Resources** stays with each tab.
- On macOS, **Cmd+Q** goes to macOS before Blender sees it and closes Blender
  the way its window's close button does. Use **Ctrl+Q** or **File → Quit**
  to go through each unsaved tab.
- The recovery folder is in Blender's configuration folder, which is separate
  for each Blender version. Tabs a Blender version leaves behind come back the
  next time that version starts.

## If something goes wrong

Background tabs keep their unsaved state as working copies in a private
recovery folder. They are deleted when you save the tab, or close it and
choose **Don't Save**.

- **A project file was changed on disk by another program** (a sync tool,
  another Blender). A tab without unsaved work simply loads the newer file. A
  tab with unsaved work is never merged or overwritten: you can still switch
  away from it, and when you come back the newer file opens with your unsaved
  state beside it as a **Recovery** tab.
- **Files were deleted from the recovery folder while Blender runs.** A tab
  whose working copy is gone opens its saved file instead and tells you so. An
  Untitled tab in that state closes. A working copy changed by something else
  is never loaded as the project; it stays as a **Recovery** tab.
- **Blender crashed, or closed while tabs had unsaved changes.** The next
  time Blender starts, those tabs open again with their unsaved changes as of
  your last tab switch. For a crash, changes made after that in the tab you
  were working in may still be in Blender's own **File → Recover → Auto
  Save**. If the same project is already open and untouched, its unsaved
  version opens in its place; otherwise it comes back as a **Recovery** tab
  beside it. If another Blender is still running, its tabs stay with it.
- **You chose Don't Save while quitting.** That tab is not brought back, but
  its working copy stays in the recovery folder for 30 days, in case it was a
  slip.

To recover a working copy by hand, open **Preferences → Add-ons → Project Tabs →
Open Recovery Folder** (also in the **☰** menu while a Recovery tab exists),
open the file with **File → Recover → Auto Save**, and use **Save As**.
Copies waiting to be reopened are never removed; other leftovers are removed
after 30 days.

## Older Blender versions

Blender 4.2 to 5.1 cannot restore a project's save path from a working copy.
There, switching away from a project with unsaved changes uses Blender's
Save / Discard / Cancel prompt, and the File menu and Quit are left as they
are. Everything else works the same.

## Changes

### 1.7.2

- Blender 5.3 projects: a tab with unsaved changes now comes back in its
  Blender project, with its path variables, asset libraries, Project menu and
  color configuration. Blender's own **Recover → Auto Save** left it without
  them.
- Opening a file through Project Tabs' **Open** no longer makes the tab you
  leave keep a working copy and come back "(Recovered)".
- Tabs reopened after a crash show in the tab bar at once.
- **Automatically Pack Resources** no longer turns itself off when a tab with
  unsaved changes comes back.
- Tests for the Blender 4.2–5.1 code path and a runner for all tests.

### 1.7.1

- Blender 5.3 compatibility checks and regression coverage.
- Faster project scans that exclude shared interface data.
- Safer replacement of recovery copies and transfer of tabs from an ended
  session when the recovery list cannot be written.

### 1.7

Quitting and closing:

- **File → Quit** and **Ctrl+Q** now go through the tabs with unsaved changes
  one at a time, the way Clip Studio Paint does: each is brought forward and
  asked about (**Save**, **Don't Save**, **Cancel**) before the next. This
  replaces the single **Save All and Quit** question.
- Questions are Blender dialogs, laid out like Blender's own **Save changes
  before closing?** for each system. They stay open until you answer, where
  the old pop-up menus vanished when the pointer moved away.
- The Windows message box that appeared after closing Blender's window is
  gone. Nothing is asked or saved from outside Blender any more.
- Tabs with unsaved changes left behind when Blender's window is closed, when
  Blender crashes, or when the add-on is disabled open again at the next start,
  with a message listing them.
- A tab that comes back with unsaved changes now counts as modified for
  Blender too: its title bar shows it, and its own close prompt asks about it.
  This adds no undo step.

Safer:

- Working copies and the list of unsaved tabs are flushed to the drive itself
  on macOS (`F_FULLFSYNC`), not only to the drive's cache.
- A working copy loaded by **Ctrl+Z** across a switch is now flushed to disk
  as well, like every other copy of unsaved work.
- Two paths that lead to the same file (letter case on macOS and Windows,
  Unicode forms on macOS, links) always share one tab.
- Each running Blender holds a lock on its session folder, so another Blender
  never reopens, prunes, or takes the working copies of one still running,
  even when the operating system reuses process numbers.
- Leaving a tab while quitting no longer keeps undo steps that would skip the
  changes made since you came back to it.
- A Blender run from the command line (renders, scripts) never leaves tabs
  behind for the next interactive start.

### 1.6.1

- Fixed: a change made by a script or another add-on in the first moments
  after a tab loaded could be dropped if you then switched away without
  touching anything. A tab now counts as settled the moment it finishes
  loading, and every change after that counts.
- Changes Blender gives no notice of now count too: custom properties set by
  scripts (`obj["key"] = value`), text written by scripts, and new datablocks.
  A tab with any of these is saved to its working copy before you leave it.

### 1.6

Faster:

- Switching to a tab you only looked at writes nothing; the tab reopens from
  its file or from the copy it came from.
- Working copies are moved into the recovery folder instead of copied, and
  read in place instead of copied again first.
- The first visit to a project no longer waits up to a second for its saved
  3D view.
- **Ctrl+Z** across a switch reuses the copy the tab came from.
- Private copies of Untitled projects skip the preview image.

On a 392 MB test project, switching to a tab took 2.3 s instead of 5.0 s,
switching after three edits (keeping their undo steps) 8.3 s instead of 13.3 s,
and **Ctrl+Z** across a switch 2.5 s instead of 4.8 s.

More reliable:

- A tab whose file was changed on disk by another program no longer blocks
  switching away from it.
- Working copies deleted or changed outside the add-on no longer leave a tab
  that cannot be opened, and the recovery folder is recreated if it was
  deleted while Blender runs.
- A staging file left by a crash during an autosave no longer blocks
  switching.
- A second Blender cleaning up old recovery folders no longer removes those of
  a Blender that is still running.
- **Ctrl+Z** across a switch never jumps over steps Blender itself dropped
  under its **Undo Steps** limit.
- Saving over a file that another tab has open drops that tab's outdated undo
  steps.
- On Windows, paths that differ only in letter case open the same tab.
- Updating or re-enabling the add-on keeps the open tabs.
- An interrupted save-and-close or save-and-quit can no longer leave the tabs
  blocked.
- Quitting with nothing unsaved goes through Blender's own check, which also
  covers unsaved asset catalogs.
- The tab right-click commands no longer appear on the workspace tabs.

### 1.5

- Ctrl+Z and Ctrl+Shift+Z keep working in each tab after switching away and
  back.

### 1.4

- Hold a tab and drag to reorder it.
- One close button, on the tab in front.
- Closing Blender's window asks about unsaved tabs behind the one in front
  (Windows), and the Quit prompt names the tabs concerned.

### 1.3.1

- Fixed a crash when choosing **Open in New Tab** from the popup Blender shows
  after dropping a `.blend` outside the top bar.

### 1.3

- Tabs switch from any mode and with unsaved image edits.
- Removed the numbered drag grips, the page control, **Preload Tab Files**,
  the per-tab quit review, and the **Keep Recovery Draft** option.
- Every tab has a close button. Close and Quit ask a single
  Save / Don't Save / Cancel question, and clean tabs close without asking.
- Dropping a project on the top bar opens it straight away.
- Switching no longer waits on helper processes. Reading a project's saved
  view happens beside the load.
- Working copies are cleaned up automatically.
- A project file that changes on disk no longer leaves its tab stuck.
- Tabs follow the Auto Run preference instead of always disabling scripts.

## Validation

Version 1.7.2 is checked with the Python modules (`bpy`) of Blender 5.3.0,
5.2.5 LTS, 5.1.2 and 4.2.0 on Linux, without a window: 402 checks on 5.3,
345 on 5.2, and the 4.2–5.1 code path on 5.1 and 4.2. The same runs pass in
a full Blender 5.3.0 on macOS, started in the background: 402 checks.
Blender 5.3 projects are covered by their own run
(`tests/test_blender_projects.py`), and `tests/test_outcome_matrix.py` ran
800 random steps each on 5.3 and 5.2 (10,524 and 8,445 checks). Version
1.7.1 was checked with Blender 5.3.0 and 5.2.4 LTS. The regression runs cover opening,
switching from Edit, Sculpt and paint modes, unsaved image edits, undo and
redo across switches (with Blender's real undo system, including a trimmed
history), which changes make a tab count as touched, reordering, the
click-or-drag logic, closing, the tab-by-tab quit (order, Save, Don't Save,
Cancel, Esc, answers that arrive after a load), closing Blender's window,
reopening tabs after a normal close and after a crash (including the same
project already open, a project file changed meanwhile, a second Blender
still running, and damaged or tampered lists), pruning, Blender's own
modified flag, files changed on disk, working copies removed or replaced,
script trust, add-on reloads, and the 4.2–5.1 code path. Additional failure
tests check that a recovery-list write failure retains the previously listed
copy, that interrupted startup recovery keeps its source session, and that
Undo can be retried after a disk flush fails. The dialogs' layout
was checked against Blender's interface functions for Windows, macOS and
Linux. File hashes confirmed that only saved projects were written.

The 1.7.2 package was also used by hand in a Blender 5.3.0 window on macOS:
**Cmd+O**, switching between files in Blender projects and outside them,
**Cmd+Z** and **Cmd+Shift+Z** across a switch, Auto Pack, the close dialog
and the quit review with each answer, dragging tabs, a forced quit followed
by **Unsaved Tabs Reopened**, and a project with an ACES color
configuration (a tab with unsaved changes comes back with the project's
colors and saves without Blender's color prompt). The 1.7.1 package was
tested the same way in a Blender 5.3.0 window on Linux.

Windows was not run in this validation pass. The test workflow runs there,
but file locking, and file moves while a virus scanner holds a file, need
validation on a Windows machine.

## Development

The repository root is the extension itself. `tests/` holds the test runs
(excluded from the extension package). They need Blender's Python module for
the same Blender version, for example `pip install bpy==5.3.*` with Python
3.13, and run without a window:

```sh
python tests/run_all.py          # every run, with a summary
python tests/test_tabs.py        # or any single tests/test_*.py
```

Runs that do not apply to a Blender version end early with `skip:`.
`.github/workflows/tests.yml` runs them on Windows, macOS and Linux for
Blender 5.3, 5.2 LTS, 5.1 and 4.2 LTS on every push and pull request.

Build the extension package with `blender --command extension build` from
the repository root.

## Contributors

[ChatGPT (OpenAI Codex)](https://github.com/codex) implemented the original
Project Tabs. Claude (Anthropic) reworked the interaction model in 1.3 and
added per-tab undo, the speed work and the reliability fixes in 1.4–1.6, and
the tab-by-tab quit and the reopening of unsaved tabs in 1.7.
