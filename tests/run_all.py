"""Run every test in this folder with this Python (and its `bpy`), one process each.

    python tests/run_all.py

Each run prints `ok  :` per check, ends early with `skip:` on Blender versions
it does not apply to, and exits non-zero on the first failure.
"""
import glob
import os
import subprocess
import sys

here = os.path.dirname(os.path.abspath(__file__))
failed, total = [], 0
for path in sorted(glob.glob(os.path.join(here, "test_*.py"))):
    name = os.path.basename(path)[:-3]
    run = subprocess.run([sys.executable, path], capture_output=True, text=True)
    lines = run.stdout.splitlines()
    checks = sum(line.startswith("ok  :") for line in lines)
    skipped = next((line for line in lines if line.startswith("skip:")), "")
    total += checks
    if run.returncode != 0:
        failed.append(name)
        reason = next((line for line in lines if line.startswith("FAIL")), "") or (run.stderr.strip().splitlines() or [""])[-1]
        print(f"FAIL  {name:28} {checks:4} checks passed before: {reason}")
        tail = (run.stdout + run.stderr).splitlines()[-40:]
        print("      " + "\n      ".join(tail))
    else:
        print(f"{'skip' if skipped else 'ok':5} {name:28} {checks:4} checks  {skipped[5:].strip()}")
print(f"\n{total} checks passed" + (f", {len(failed)} run(s) failed: {', '.join(failed)}" if failed else ""))
sys.exit(1 if failed else 0)
