# Changelog

All notable changes to Project Tabs for Blender, starting from the original
version 1.2.1.

## 1.8.2

- Keep repeated paint strokes on the same image and paint buffers in
  Untitled drafts. Pause close or quit if saving an image fails or further
  edits arrive during a save.
- Separate camera and shading settings across active and hidden workspace
  views. Rebind text and image editors within the newly loaded file. Keep
  duplicate filenames identifiable when dragging.
- Handle rapid switches and edits made immediately after a load. Recognize
  common direct changes to meshes, transforms, texts, cameras and properties
  even if a script skips Blender's Undo system.
- Keep the writer's identity when saving over a clean open tab. Keep a
  displaced dirty copy as a conflict. Check file and draft identities when
  restoring a session, even if a replacement preserves size and timestamp.
- Recover from interrupted native history replay. Preserve the current
  position on failed history writes and prevent stale Undo and Redo from
  crossing over to a replacement file.
- Integrate Blender project and Auto Pack support from the 5.3 development
  branch. Keep Untitled tabs in their original project and guard unsaved
  project configurations. Limit temporary link cleanup to verified aliases.
- Retain Auto Pack and the list of temporary fake users in recovery metadata.

## 1.8.1

- Drag a tab continuously in the top bar. Other tabs slide aside and a
  released tab eases into place. Escape and right-click animate back.
- Adjust Tab Slide Time in the add-on preferences. The default is 140 ms.
  Set it to zero for immediate slot changes.
- Keep the drop position stable when other tabs are hidden. Use Blender's
  UI scale and pixel width for tracking. Handle a rapid drag even when
  pointer motion first arrives with the release.
- Redraw the moving header while motion is in progress. Stop the timer
  during a stationary hold, after settling and on interruption.

## 1.8.0

- Separate viewport state by tab and screen, including inactive workspaces,
  split views, local cameras, zoom, pan, clip settings and camera locking.
  Protect navigation from late first-open results. Keep the original saved
  camera available if an edit creates a draft before the first view arrives.
- Remove the 250 ms first-visit wait. Limit the background view reader to
  one process and release it on failed opens, close and shutdown.
- Default to a 0.20 s save target, including the working copy and native
  undo costs. Preserve the newest available undo when history is enabled.
  Avoid joining history across a failed capture.
- Read image edit flags in bulk for large image lists. Reuse tab labels
  during redraw and release dynamic enum strings on disable.
- Reopen unsaved drafts automatically only after an interrupted session.
  Keep normal-exit copies available by hand for 30 days. Label file conflicts
  separately, remove closed tabs from the recovery list before deleting
  their copies and restore eligibility when quitting fails.
- Avoid rewriting an unchanged draft list just because focus moved.
  Deduplicate transferred copies and retry only unfinished transfers.

## 1.7.1

- Check compatibility with Blender 5.3 and retain the Blender 5.2 workflow.
- Exclude Blender's aggregate data collection from the project scan, avoiding
  duplicate work and treating shared interface properties as project edits.
- Keep the previously listed recovery copy when publishing a replacement
  recovery list fails.
- Retain an ended session's source copies until the receiving session has
  recorded its recovery copies.
- Flush an undo copy before loading it, so a disk flush failure can be
  retried while the current working state remains open.

## 1.7.0

Quitting and closing:

- **File → Quit** and **Ctrl+Q** go through the tabs with unsaved changes one
  at a time, the way Clip Studio Paint does. The tab in front comes first,
  then the others from left to right. Each one is brought forward with its
  changes on screen and Blender asks **Save changes before quitting?**:
  **Save** saves it and moves on, **Don't Save** moves on, **Cancel** (or
  **Esc**) stops on that tab with nothing else changed. After the last tab,
  Blender quits. This replaces the single **Save All and Quit** question.
- All questions and messages are Blender dialogs laid out like Blender's own
  **Save changes before closing?**, with the button order Blender uses on
  Windows, macOS and Linux and **Save** as the default. They stay open until
  answered; the pop-up menus used before vanished when the pointer moved away.
- Removed the Windows message box that appeared after closing Blender's window
  and could save tabs while Blender was shutting down. Nothing is asked or
  saved from outside Blender any more.
- Tabs left with unsaved changes when Blender's window is closed, when Blender
  crashes, or when the add-on is disabled open again at the next start, with
  their changes and a message listing them. Tabs answered **Don't Save** are
  not brought back; their copies stay in the recovery folder for 30 days.
- If the same project is already open, untouched, at the next start, its
  unsaved version opens in its place; otherwise it comes back as a Recovery tab
  beside it. A project file changed meanwhile is handled like any file changed
  on disk: the newer file opens and the unsaved copy is kept beside it.
- A tab that comes back with unsaved changes counts as modified for Blender as
  well, so its title bar shows it and Blender's own close prompt asks about
  it. This adds no undo step.

Data safety:

- Each session folder lists its unsaved working copies on disk, updated before
  an old copy is removed, so a crash at any point leaves every unsaved tab
  listed.
- Each running Blender holds an operating-system lock on its session folder.
  Another Blender never reopens, prunes, or moves the copies of one that is
  still running, even when process numbers are reused (common on Windows).
- Sessions with tabs waiting to be reopened are never pruned, however old.
- Working copies and the list are flushed to the drive itself on macOS
  (`F_FULLFSYNC`), not only to its cache.
- A working copy loaded by **Ctrl+Z** across a switch is flushed to disk like
  every other copy of unsaved work.
- Two paths to the same file (letter case on macOS and Windows, Unicode forms
  on macOS, links) always share one tab.
- Leaving a tab while quitting no longer leaves undo steps that would skip the
  changes made since returning to it.
- A Blender run from the command line (renders, scripts) never leaves tabs
  behind for the next interactive start.
- A damaged or tampered list of tabs is ignored; it can only name copies inside
  its own session folder.

Other:

- Tests moved into the repository (`tests/`), 297 checks in seven runs.

## 1.6.1

- Fixed: a change made by a script or another add-on in the first moments
  after a tab loaded could be dropped if you then switched away without
  touching anything. A tab now counts as settled the moment it finishes
  loading, and every change after that counts.
- Changes Blender gives no notice of now count too: custom properties set by
  scripts (`obj["key"] = value`), text written by scripts, and new datablocks.

## 1.6.0

Faster:

- Switching to a tab you only looked at writes nothing; the tab reopens from
  its file or from the copy it came from.
- Working copies are moved into the recovery folder instead of copied, and
  read in place instead of copied again first.
- The first visit to a project no longer waits up to a second for its saved
  3D view.
- **Ctrl+Z** across a switch reuses the copy the tab came from.
- Private copies of Untitled projects skip the preview image.

On a 392 MB test project: switching to a tab 2.3 s instead of 5.0 s,
switching after three edits (keeping their undo steps) 8.3 s instead of
13.3 s, and **Ctrl+Z** across a switch 2.5 s instead of 4.8 s.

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

## 1.5.0

- **Ctrl+Z** and **Ctrl+Shift+Z** keep working in each tab after switching
  away and back: the last undo steps of a tab are kept as working copies when
  you leave it, and undo carries on through them once Blender's own history
  runs out. **Preferences → Add-ons → Project Tabs** sets how many steps are
  kept and how much time a switch may spend on them.

## 1.4.0

- Hold a tab and drag it left or right to reorder it. **Esc** or right-click
  puts it back.
- One close button, on the tab in front.
- Closing Blender's window asked about unsaved tabs behind the one in front
  (Windows only; replaced in 1.7.0), and the Quit prompt named the tabs
  concerned.

## 1.3.1

- Fixed a crash when choosing **Open in New Tab** from the popup Blender shows
  after dropping a `.blend` outside the top bar.

## 1.3.0

A rework of the interaction model to make tabs behave like independent
projects without settings to manage:

- Tabs switch from any mode (Edit, Sculpt, paint modes) and with unsaved image
  edits; each tab comes back in the same mode, selection and view.
- Removed the numbered drag grips, the page control, **Preload Tab Files**,
  the per-tab quit review, and the **Keep Recovery Draft** option.
- Every tab has a close button. Close and Quit ask a single
  **Save / Don't Save / Cancel** question, and clean tabs close without asking.
- Dropping a project on the top bar opens it straight away.
- Switching no longer waits on helper processes. Reading a project's saved
  view happens beside the load.
- Working copies are cleaned up automatically.
- A project file that changes on disk no longer leaves its tab stuck.
- Tabs follow the **Auto Run Python Scripts** preference instead of always
  disabling scripts.

## 1.2.1

The original version, implemented by ChatGPT (OpenAI Codex): `.blend` files
as tabs in the top bar, private working copies for background tabs on Blender
5.2, numbered grips for reordering, preloading, a per-tab quit review with
**Save / Save As / Keep Draft**, and a Save / Discard / Cancel path for
Blender 4.2–5.1.
