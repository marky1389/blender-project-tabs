# Running the tests

Use disposable Blender profiles, a clean factory startup and an isolated
display for window tests. These scripts load generated files, change the active
file, and can quit their test Blender. Never run them inside a work session.
Set HOME, TMPDIR, BLENDER_USER_CONFIG, BLENDER_USER_EXTENSIONS and
BLENDER_USER_SCRIPTS to fresh temporary locations.

## Background

From the repository root, run each test in its own Blender process.
For example, on Linux, with the temporary environment above and Blender 5.2
or newer on PATH, run the following command.

```sh
for script in tests/test_*.py
do
    blender --background --factory-startup --disable-autoexec --python-exit-code 1 --python "$script" || exit 1
done
```

The outcome matrix uses six fixed seeds of 80 attempted operations each.
Override PT_SEEDS and PT_STEPS for a longer run. Tests that require Blender
projects use 5.3 or later. Use test_legacy.py on Blender 4.2 through 5.1
for the older workflow with native save prompts.

## Window tests

The following commands assume a fresh 1440 × 960 virtual display on Linux.
Check the final pass message in each log. Use an absolute path to the
installer for the independent file test. For ui_drag.py the source directory
must be named project_tabs. The project configuration test needs Blender 5.3.

```sh
blender --factory-startup --python-exit-code 1 --python tests/ui_views.py
blender --factory-startup --python-exit-code 1 --python tests/ui_isolation.py
blender --factory-startup --python-exit-code 1 --python tests/ui_projects.py
blender --factory-startup --enable-event-simulate --python-exit-code 1 --python tests/ui_drag.py -- "$PWD"
blender --factory-startup --python-exit-code 1 --python tests/ui_independence.py -- "$ZIP" --long --coalesced --immediate-edit
python3 tests/restart/run_restart.py --blender "$(command -v blender)" --source "$PWD" --output "$TMPDIR"
```

The restart harness uses Linux process signals. It stops only the child
instances that it launches in its own temporary profile. It checks a clean
exit, an overlapping process, a forced exit, recovery of unsaved drafts and
a subsequent forced exit after those drafts have been discarded.
