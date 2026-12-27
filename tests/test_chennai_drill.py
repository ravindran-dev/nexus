"""Phase 3 controlled Chennai drill (SYNTHETIC, in-process simulation): every check must hold."""

import asyncio
import importlib.util
import sys
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "chennai_drill.py"


def test_chennai_drill_states_are_honest(tmp_path):
    spec = importlib.util.spec_from_file_location("chennai_drill", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["chennai_drill"] = mod
    spec.loader.exec_module(mod)
    res = asyncio.run(mod.run(tmp_path))
    assert res["kind"] == "simulation"
    failed = [k for k, v in res["checks"].items() if not v]
    assert not failed, failed
