"""Per-node memory profile of the Python node (Phase 3).

The Phase 2.1 scale benchmark reported 2.8 GB peak RSS for 100,000 events, but that was
*one process holding four nodes* plus the benchmark's own bookkeeping. This script
measures ONE node per process, in three steps, so each cost can be attributed:

  1. ingest  - stream N signed events from a JSONL file into a file-backed node
               (signature check, schema check, authorization, SQLite insert)
  2. graph   - build the derived state the dashboard and allocator read
  3. digest  - the convergence fingerprint the benchmarks poll

For each step it records VmRSS after the step and VmHWM (the process peak), both read
from /proc/self/status. ``--trace`` adds tracemalloc's top allocation sites (slow: use
it at 1k/10k, not 100k).

Usage:
  python benchmarks/memory_profile.py --sizes 1000,10000,100000
  python benchmarks/memory_profile.py --sizes 10000 --trace

All data is synthetic. Results: benchmarks/results/memory_profile.json
"""
from __future__ import annotations

import argparse
import gc
import json
import os
import random
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
# --core lets a baseline copy of the package be profiled with this same script.
CORE = os.environ.get("NEXUS_PROFILE_CORE") or str(ROOT / "core")
sys.path.insert(0, CORE)

from nexus.protocol.envelope import EventType as E  # noqa: E402
from nexus.scenario import (bootstrap_group, load_test_grid, make_node, random_incident_payload,  # noqa: E402
                            save_bootstrap)
from nexus.security.identity import Identity  # noqa: E402
from nexus.security.membership import GroupConfig  # noqa: E402
from nexus.storage.store import EventStore  # noqa: E402


def proc_status() -> dict[str, float]:
    out = {}
    try:
        for line in Path("/proc/self/status").read_text().splitlines():
            k, _, v = line.partition(":")
            if k in ("VmRSS", "VmHWM"):
                out[k] = round(int(v.split()[0]) / 1024, 1)   # kB -> MB
    except OSError:
        pass
    return out


# ------------------------------------------------------------------------------ generator
def generate(n: int, out_dir: Path) -> None:
    """Node A creates n signed incident reports; write them and the enrolment to disk."""
    b = bootstrap_group()
    save_bootstrap(b, out_dir)
    a = make_node(b, 0, EventStore(":memory:"))
    rng, now = random.Random(7), int(time.time() * 1000)
    g = load_test_grid()
    with open(out_dir / "events.jsonl", "w") as f:
        for _ in range(n):
            env = a.create(E.INCIDENT_CREATED, random_incident_payload(g, rng, now))
            f.write(json.dumps(env.to_dict(), separators=(",", ":")) + "\n")
    a.store.close()


# ------------------------------------------------------------------------------ target
def profile(data: Path, trace: bool) -> dict:
    import tracemalloc
    d = data / "nodeB"
    enrol = json.loads((d / "enrollment.json").read_text())
    from nexus.scenario import Bootstrap
    b = Bootstrap(GroupConfig.load(d / "group.json"), [Identity.load(data / "nodeA" / "identity.pem"),
                                                        Identity.load(d / "identity.pem")],
                  ["admin", enrol["role"]], ["A", enrol["display_name"]], enrol["membership_events"])
    gc.collect()
    steps: dict[str, dict] = {"baseline": proc_status()}
    if trace:
        tracemalloc.start(8)
    node = make_node(b, 1, EventStore(data / "target.db"))
    t0 = time.perf_counter()
    n = 0
    with open(data / "events.jsonl") as f:
        for line in f:
            r = node.replica.ingest(json.loads(line), "peer")
            n += r in ("applied", "new")
    gc.collect()
    steps["ingest"] = {**proc_status(), "seconds": round(time.perf_counter() - t0, 2), "applied": n}
    if trace:
        steps["ingest"]["traced_current_mb"] = round(tracemalloc.get_traced_memory()[0] / 2**20, 1)
        tracemalloc.reset_peak()

    t0 = time.perf_counter()
    g = node.graph()
    gc.collect()
    steps["graph"] = {**proc_status(), "seconds": round(time.perf_counter() - t0, 2), "incidents": len(g.incidents)}
    if trace:
        cur, peak = tracemalloc.get_traced_memory()
        steps["graph"].update(traced_current_mb=round(cur / 2**20, 1), traced_peak_mb=round(peak / 2**20, 1))
        snap = tracemalloc.take_snapshot()
        steps["graph"]["top_retained_sites"] = [
            {"site": f"{s.traceback[0].filename.replace(str(ROOT) + '/', '')}:{s.traceback[0].lineno}",
             "mb": round(s.size / 2**20, 2), "blocks": s.count}
            for s in snap.statistics("lineno")[:12]]
        tracemalloc.reset_peak()
    del g

    t0 = time.perf_counter()
    node._state_cache = None            # force a rebuild, as each new event does
    dig = node.digest()
    gc.collect()
    steps["digest"] = {**proc_status(), "seconds": round(time.perf_counter() - t0, 2), "digest": dig[:16]}
    if trace:
        cur, peak = tracemalloc.get_traced_memory()
        steps["digest"].update(traced_current_mb=round(cur / 2**20, 1), traced_peak_mb=round(peak / 2**20, 1))
        tracemalloc.stop()
    node.store._db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    node.store.close()
    steps["db_bytes"] = (data / "target.db").stat().st_size
    return steps


def run_size(n: int, trace: bool, core: str) -> dict:
    with tempfile.TemporaryDirectory(prefix="nexus-mem-") as tmp:
        tmp_p = Path(tmp)
        env = dict(os.environ, NEXUS_PROFILE_CORE=core)
        subprocess.run([sys.executable, __file__, "--gen", str(n), "--dir", tmp], check=True, env=env)
        r = subprocess.run([sys.executable, __file__, "--target", "--dir", tmp] + (["--trace"] if trace else []),
                           check=True, capture_output=True, text=True, env=env)
        res = json.loads(r.stdout.strip().splitlines()[-1])
        res["events_file_bytes"] = (tmp_p / "events.jsonl").stat().st_size
    return {"events": n, "traced": trace, **res}


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--sizes", default="1000,10000,100000")
    ap.add_argument("--trace", action="store_true", help="add tracemalloc allocation sites (slow)")
    ap.add_argument("--label", default="", help="label stored with the results, e.g. 'before' or 'after'")
    ap.add_argument("--core", default=str(ROOT / "core"), help="package directory to profile (default: this checkout)")
    ap.add_argument("--out", default=str(ROOT / "benchmarks" / "results" / "memory_profile.json"))
    ap.add_argument("--gen", type=int, help=argparse.SUPPRESS)
    ap.add_argument("--target", action="store_true", help=argparse.SUPPRESS)
    ap.add_argument("--dir", help=argparse.SUPPRESS)
    a = ap.parse_args()
    if a.gen:
        generate(a.gen, Path(a.dir))
        return
    if a.target:
        print(json.dumps(profile(Path(a.dir), a.trace)))
        return
    runs = []
    for n in [int(x) for x in a.sizes.split(",") if x.strip()]:
        print(f"profiling one node with {n} events{' (traced)' if a.trace else ''} ...", flush=True)
        r = run_size(n, a.trace, a.core)
        print(json.dumps({k: v for k, v in r.items()}, indent=1), flush=True)
        runs.append(r)
    out = Path(a.out)
    doc = json.loads(out.read_text()) if out.exists() else {"kind": "measured-local", "runs": []}
    doc["runs"].append({"label": a.label, "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                        "core": "this checkout" if a.core == str(ROOT / "core") else "baseline copy",
                        "python": sys.version.split()[0], "cpus": os.cpu_count(), "sizes": runs})
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(doc, indent=1))
    print(f"wrote {out}")


if __name__ == "__main__":
    main()
