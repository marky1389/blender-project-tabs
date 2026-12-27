"""Interactive Blender child for run_restart.py. This module never kills a process."""
from pathlib import Path
import hashlib
import importlib.util
import json
import os
import sys
import traceback

import bpy


root = Path(os.environ["PT_CASE"])
stage = os.environ["PT_STAGE"]
source = Path(os.environ["PT_SOURCE"])
projects = {k: root / "projects" / (k + ".blend") for k in ("Alpha", "Beta", "Closed", "Last")}
edits = {"Alpha": 11.25, "Beta": -32.5, "Closed": 63.75}
build = tuple(bpy.app.version)
record = {"stage": stage, "version": build}
assert not bpy.app.background and not bpy.data.filepath
assert Path(bpy.utils.user_resource("CONFIG")).resolve() == root / "config"
assert root.parent.name.startswith("pt-restart-")
assert source.is_absolute() and root.is_absolute()
assert stage in ("normal_exit", "abrupt_exit", "after_normal", "after_abrupt", "after_discard", "while_open")

bpy.context.preferences.view.show_splash = False
spec = importlib.util.spec_from_file_location("project_tabs", source / "__init__.py", submodule_search_locations=[str(source)])
pt = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = pt
spec.loader.exec_module(pt)


def output():
    path = root / (stage + ".json")
    path.write_text(json.dumps(record, indent=2))
    print("TEST", stage, json.dumps(record), flush=True)


def ok(res):
    assert res == {"FINISHED"}, repr(res)


def with_window(fn, *args, **kwargs):
    win = next(w for w in bpy.context.window_manager.windows if not w.parent)
    area = next(a for a in win.screen.areas if a.type == "VIEW_3D")
    reg = next(r for r in area.regions if r.type == "WINDOW")
    with bpy.context.temp_override(window=win, area=area, region=reg):
        return fn(*args, **kwargs)


def names():
    return [tab.label for tab in pt._tabs]


def inspect():
    return dict(tabs=names(), unsaved=[tab.label for tab in pt._tabs if pt._tab_unsaved(tab)],
                dialogs=[dialog.title for dialog in pt._dialogs.values()])


def find(label):
    return next(tab for tab in pt._tabs if tab.label == label)


def manifest():
    folder = Path(pt._draft_directory)
    assert folder.is_relative_to(root / "config"), folder
    path = folder / "tabs.json"
    if not path.exists():
        return []
    content = json.loads(path.read_text())
    return sorted(Path(t["path"]).stem for t in content["tabs"])


def main():
    if stage in ("normal_exit", "abrupt_exit"):
        for name, file in projects.items():
            assert not file.exists()
            bpy.data.objects["Cube"].location.x = 0.0
            bpy.context.scene["fixture"] = name
            ok(with_window(bpy.ops.wm.save_as_mainfile, filepath=str(file), copy=True, check_existing=False))
        assert not bpy.data.filepath
        record["initial_sha256"] = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in projects.values()}
        yield .25
    pt.register()
    yield 1.25
    for _ in range(25):
        if not bpy.app.timers.is_registered(pt._restore_left_tabs):
            break
        yield .15
    assert not bpy.app.timers.is_registered(pt._restore_left_tabs)
    record["initial"] = inspect()
    print(stage, "initial", record["initial"], flush=True)
    if stage in ("after_normal", "after_discard", "while_open"):
        assert names() == ["Untitled"] and not pt._dialogs, record["initial"]
        if stage == "after_normal":
            # A normal quit is silent and leaves unsaved work available manually.
            saved = list((root / "config").rglob("*_autosave.blend"))
            assert len(saved) == 2, saved
            record["manual"] = {}
            pt.unregister()
            bpy.context.preferences.filepaths.use_load_ui = False
            for draft in sorted(saved):
                ok(with_window(bpy.ops.wm.recover_auto_save, filepath=str(draft), use_scripts=False))
                yield .3
                name = bpy.context.scene["fixture"]
                assert name in ("Alpha", "Beta") and bpy.data.filepath == str(projects[name])
                record["manual"][name] = bpy.data.objects["Cube"].location.x
            assert record["manual"] == {key: edits[key] for key in ("Alpha", "Beta")}
        elif stage == "while_open":
            # Merely reading the live manifest must never move/remove its files.
            files = list((root / "config").rglob("tabs.json"))
            assert len(files) == 1, files
            entries = json.loads(files[0].read_text())["tabs"]
            assert sorted(Path(row["path"]).stem for row in entries) == ["Alpha", "Beta"]
            assert all((files[0].parent / row["draft"]).is_file() for row in entries)
        return
    if stage in ("normal_exit", "abrupt_exit"):
        for name, path in projects.items():
            ok(with_window(bpy.ops.project_tabs.open, filepath=str(path)))
            yield .3
            assert bpy.data.filepath == str(path) and bpy.context.scene["fixture"] == name, names()
            if name in edits:
                bpy.data.objects["Cube"].location.x = edits[name]
                ok(with_window(bpy.ops.ed.undo_push, message="Change " + name))
                yield .3
                assert pt._tab_unsaved(pt._active), inspect()
        closed = find("Closed")
        assert closed.draft_dirty and Path(closed.draft_path).exists()
        ok(with_window(bpy.ops.project_tabs.close, tab_id=closed.tab_id, action="DISCARD"))
        yield .25
        record["before_exit"] = inspect()
        record["listed"] = manifest()
        assert "Closed" not in names() and record["listed"] == ["Alpha", "Beta"], record
        return
    assert stage == "after_abrupt"
    assert sorted(t.label for t in pt._tabs if t.path) == ["Alpha", "Beta"], inspect()
    assert sorted(record["initial"]["unsaved"]) == ["Alpha", "Beta"], inspect()
    assert len(pt._dialogs) == 1, inspect()
    win = next(w for w in bpy.context.window_manager.windows if not w.parent)
    for val in ("PRESS", "RELEASE"):
        win.event_simulate(type="ESC", value=val, x=win.width//2, y=win.height//2)
    yield .5
    assert not pt._dialogs, inspect()
    record["recoveries"] = []
    for name in ("Beta", "Alpha"):
        tab = find(name)
        assert not tab.recovery_only and tab.draft_dirty
        ok(with_window(bpy.ops.project_tabs.switch, tab_id=tab.tab_id))
        yield .4
        x = bpy.data.objects["Cube"].location.x
        assert x == edits[name] and bpy.context.scene["fixture"] == name, (name, x)
        assert bpy.data.filepath == str(projects[name]), bpy.data.filepath
        for _ in range(16):
            if bpy.data.is_dirty:
                break
            yield .20
        assert pt._tab_unsaved(pt._active) and bpy.data.is_dirty, (
            name, inspect(), pt._recovered, pt._modal_running(), pt._tagged, pt._load_generation, bpy.data.is_dirty)

        record["recoveries"].append([name, x, True])
    for name in ("Beta", "Alpha"):
        ok(with_window(bpy.ops.project_tabs.close, tab_id=find(name).tab_id, action="DISCARD"))
        yield .3
    record["after_close"] = inspect()
    assert names() == ["Untitled"] and not manifest(), record


steps = main()


def run():
    try:
        return next(steps)
    except StopIteration:
        output()
        if stage in ("abrupt_exit", "after_abrupt"):
            # The test parent verifies this is its own subprocess before SIGKILL.
            (root / (stage + ".ready")).write_text(str(os.getpid()))
        else:
            bpy.ops.wm.quit_blender("EXEC_DEFAULT")
    except Exception:
        record["error"] = traceback.format_exc()
        output()
        bpy.ops.wm.quit_blender("EXEC_DEFAULT")
    return None


bpy.app.timers.register(run, first_interval=.5, persistent=True)
