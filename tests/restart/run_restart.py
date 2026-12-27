"""Cross-process Project Tabs test. Run in a private virtual display.

    python run_restart.py --blender /absolute/path/to/blender --source /path/to/addon

Uses a new temporary test root for *every* run. No existing .blend is opened.
Only child processes launched here are stopped. A timeout also stops a stuck child.
"""
from pathlib import Path
import argparse
import hashlib
import json
import os
import signal
import subprocess
import sys
import tempfile
import time


def collect(projects):
    return {p.name: hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(projects.glob("*.blend"))}


def launch(args, root, stage, crash=False):
    config, projects = root / "config", root / "projects"
    for d in (config, projects, root / "home", root / "temp"):
        d.mkdir(exist_ok=True)
    env = dict(os.environ, HOME=str(root / "home"), TMPDIR=str(root / "temp"),
               BLENDER_USER_CONFIG=str(config), BLENDER_USER_EXTENSIONS=str(root / "ext"),
               BLENDER_USER_SCRIPTS=str(root / "scripts"),
               PT_SOURCE=str(args.source.resolve()), PT_CASE=str(root), PT_STAGE=stage)
    command = [str(args.blender.resolve()), "--factory-startup", "--disable-autoexec",
               "--gpu-backend", "opengl", "-noaudio", "--enable-event-simulate",
               "--python-exit-code", "2", "--python", str(Path(__file__).with_name("restart_child.py").resolve())]
    logfile = root / (stage + ".log")
    marker = root / (stage + ".ready")
    report = root / (stage + ".json")
    print(f"{stage}  {logfile}", flush=True)
    start = time.monotonic()
    with logfile.open("wb") as out, subprocess.Popen(command, stdout=out, stderr=subprocess.STDOUT, env=env, cwd=root) as child:
        killed = False
        try:
            while child.poll() is None:
                if time.monotonic() - start > args.timeout:
                    raise TimeoutError(f"Timeout in {stage}. Inspect {logfile}")
                if crash and marker.is_file() and marker.read_text().strip() == str(child.pid):
                    if stage == "abrupt_exit":
                        # A second interactive process shares CONFIG while the
                        # source is still alive. It must not adopt any drafts.
                        observer = launch(args, root, "while_open")
                        if child.poll() is not None:
                            raise RuntimeError("Source Blender exited before observation finished")
                    child.kill()
                    killed = True
                    break
                time.sleep(.05)
            code = child.wait(timeout=10)
        finally:
            if child.poll() is None:
                child.kill()
                child.wait(timeout=10)
    if code != (-signal.SIGKILL if crash else 0) or killed != crash or not report.is_file():
        raise RuntimeError(f"{stage} exit={code}, killed={killed}\n{logfile.read_text(errors='replace')[-2200:]}")
    record = json.loads(report.read_text())
    if "error" in record:
        raise AssertionError(record["error"])
    if stage == "abrupt_exit":
        record["simultaneous_start"] = observer
    record.update(exit_code=code)
    print(json.dumps(record, sort_keys=True), flush=True)
    return record


def run(args):
    target = Path(tempfile.mkdtemp(prefix="pt-restart-", dir=args.output)).resolve()
    print(f"Results at {target}", flush=True)
    summary = {}
    for scenario in args.cases:
        case = target / scenario
        case.mkdir()
        try:
            sequence = [("normal_exit", False), ("after_normal", False)] if scenario == "normal" else [
                ("abrupt_exit", True), ("after_abrupt", True), ("after_discard", False)]
            results = summary[scenario] = {}
            hashes = None
            for stage, hard_stop in sequence:
                results[stage] = launch(args, case, stage, hard_stop)
                current = collect(case / "projects")
                if hashes is None:
                    hashes = results[stage].pop("initial_sha256")
                    assert len(hashes) == 4, hashes
                assert hashes == current, "Original files changed"
            results["original_sha256"] = hashes
            results["ok"] = True
        except Exception as exc:
            print(f"FAIL {scenario} {exc}", flush=True)
            summary[scenario]["failure"] = str(exc)
        (target / "summary.json").write_text(json.dumps(summary, indent=2))
    return 0 if all(r.get("ok") for r in summary.values()) else 1


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--blender", type=Path, required=True)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--output", type=Path, default=Path.cwd())
    parser.add_argument("--timeout", type=int, default=90)
    parser.add_argument("--cases", choices=["normal", "crash"], default=["normal", "crash"], nargs="+")
    sys.exit(run(parser.parse_args()))
