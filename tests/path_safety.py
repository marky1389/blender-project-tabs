"""Run with Blender on Linux using disposable project files.

blender --background --factory-startup --python-exit-code 1 --python tests/path_safety.py
"""

from hashlib import sha256
from importlib.util import module_from_spec, spec_from_file_location
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

import bpy


def load_addon():
    source = Path(__file__).resolve().parents[1] / "__init__.py"
    spec = spec_from_file_location("project_tabs_under_test", source)
    addon = module_from_spec(spec)
    sys.modules[spec.name] = addon
    spec.loader.exec_module(addon)
    return addon


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def check_active(addon, path):
    assert bpy.data.filepath == addon._active.path == str(path)


def switch_operator(path):
    window = bpy.context.window_manager.windows[0]
    with bpy.context.temp_override(window=window):
        return bpy.ops.project_tabs.switch(filepath=str(path))


def switch(addon, path):
    assert switch_operator(path) == {"FINISHED"}
    check_active(addon, path)


def check_aliases(addon, source, symlink, hardlink):
    baseline = digest(source)
    for name, alias in (("symlink", symlink), ("hardlink", hardlink)):
        switch(addon, alias)
        assert [tab.path for tab in addon._tabs][-2:] == [
            str(source if alias == symlink else symlink),
            str(alias),
        ]
        resolved = bpy.path.abspath(bpy.context.scene.render.filepath)
        assert Path(resolved) == alias.parent / "resources"
        bpy.context.scene.name = f"Saved through {name} pathname"
        assert bpy.ops.wm.save_mainfile() == {"FINISHED"}
        check_active(addon, alias)
        assert not os.path.samefile(source, alias)
        assert digest(alias) != baseline
        assert digest(source) == baseline
        print(f"PASS {name} keeps its own tab and native Save target", flush=True)


def check_path_limit(addon, root, source, active):
    limit = bpy.ops.wm.open_mainfile.get_rna_type().properties["filepath"].length_max
    deep = root
    while len(os.fsencode(deep)) + 200 < limit:
        deep /= "x" * 180
    deep.mkdir(parents=True)
    name_size = limit - 2 - len(os.fsencode(deep)) - len(".blend")
    short = deep / (("a" * name_size) + ".blend")
    long = Path(str(short) + "_different.blend")
    assert len(os.fsencode(short)) == limit - 1
    assert len(os.fsencode(long)) >= limit
    short.write_bytes(source.read_bytes())
    long.write_bytes(active.read_bytes())
    expected_tabs = [tab.path for tab in addon._tabs]
    try:
        result = switch_operator(long)
    except RuntimeError as error:
        assert "too long" in str(error), error
    else:
        assert result == {"CANCELLED"}, result
    window = bpy.context.window_manager.windows[0]
    with bpy.context.temp_override(window=window):
        try:
            result = bpy.ops.project_tabs.open(
                filepath=str(short), directory=str(deep), filename=long.name
            )
        except RuntimeError as error:
            assert "too long" in str(error), error
        else:
            assert result == {"CANCELLED"}, result
    check_active(addon, active)
    assert [tab.path for tab in addon._tabs] == expected_tabs
    assert digest(short) == digest(source)
    assert digest(long) == digest(active)
    print("PASS overlong path cannot open its existing truncated prefix", flush=True)


def main(root):
    source = root / "original" / "A.blend"
    symlink = root / "symlink" / "A.blend"
    hardlink = root / "hardlink" / "A.blend"
    for path in (source, symlink, hardlink):
        path.parent.mkdir()
    bpy.context.scene.render.filepath = "//resources/"
    assert bpy.ops.wm.save_as_mainfile(filepath=str(source)) == {"FINISHED"}
    symlink.symlink_to(source)
    os.link(source, hardlink)
    addon = load_addon()
    addon.register()
    try:
        check_aliases(addon, source, symlink, hardlink)
        check_path_limit(addon, root, source, hardlink)
    finally:
        addon.unregister()


if __name__ == "__main__":
    with TemporaryDirectory(prefix="project-tabs-path-safety-") as directory:
        main(Path(directory))

    if not bpy.app.background and "--quit" in sys.argv:
        bpy.ops.wm.quit_blender("EXEC_DEFAULT")
