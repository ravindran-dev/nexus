"""The one-command demo must start four node processes, pass every scripted check, and clean
up only the temporary directory it created."""
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_demo_runs_end_to_end_and_cleans_up():
    before = set(Path(tempfile.gettempdir()).glob("nexus-demo-*"))
    env = dict(os.environ, PYTHONPATH=str(ROOT / "core"))
    r = subprocess.run([sys.executable, str(ROOT / "scripts" / "demo_scenario.py"), "--fast"], cwd=ROOT, env=env,
                       capture_output=True, text=True, timeout=300)
    out = r.stdout + r.stderr
    assert r.returncode == 0, out[-3000:]
    m = re.search(r"(\d+)/(\d+) checks passed", out)
    assert m and m.group(1) == m.group(2) and int(m.group(2)) >= 12, out[-2000:]
    for needle in ("forged and tampered events rejected", "double booking shown as a conflict", "C caught up"):
        assert f"[PASS] {needle}" in out, out[-2000:]
    data_dir = Path(re.search(r"Data: (\S+)", out).group(1))
    assert not data_dir.exists()                                   # its own directory removed
    assert set(Path(tempfile.gettempdir()).glob("nexus-demo-*")) <= before      # nothing left behind
