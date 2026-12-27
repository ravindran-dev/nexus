"""Operation Chennai Flood (SYNTHETIC): one command, four independent NEXUS node processes.

    python scripts/demo_scenario.py            # paced for watching; dashboards on the printed URLs
    python scripts/demo_scenario.py --fast     # no pauses (used by tests/test_demo.py)

What it does:
  * creates a throwaway synthetic group in a new temporary directory (never your real data),
  * starts four `nexus node` processes in a chain A - B - C - D over localhost TCP,
  * walks through: relay over 2 hops, duplicate reports, a forged/tampered event that the
    receiver rejects, a network partition with a double-booked boat, reconnection and
    conflict resolution, and a node restart that keeps its data and catches up,
  * checks each step and exits non-zero if any check fails,
  * stops every process it started and deletes the directory it created (--keep to inspect).

These are locally hosted test nodes on one machine. This demonstrates protocol and coordination
behaviour, NOT radio range, battery life or physical mesh performance.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import platform
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
MARKER = ".nexus-demo"
RESULTS = ROOT / "benchmarks" / "results" / "demo_run.json"
LABELS = "ABCD"

# Fixed synthetic content (Velachery, Chennai) so every run tells the same story.
ROOF = {"lat": 12.97762, "lon": 80.22266}
RESOURCES = [  # owner, payload
    ("C", {"resource_id": "boat-1", "resource_type": "boat", "name": "Fishermen boat team (SYNTHETIC)", "capacity": 1,
           "lat": 12.97850, "lon": 80.22150}),
    ("A", {"resource_id": "boat-2", "resource_type": "boat", "name": "Fire service boat (SYNTHETIC)", "capacity": 1,
           "lat": 12.98400, "lon": 80.22350}),
    ("A", {"resource_id": "med-1", "resource_type": "medical_team", "name": "Mobile medical unit (SYNTHETIC)", "capacity": 2,
           "lat": 12.98700, "lon": 80.22450}),
    ("D", {"resource_id": "aid-1", "resource_type": "first_aid_kit", "name": "First-aid depot (SYNTHETIC)", "capacity": 40,
           "lat": 12.98200, "lon": 80.21900}),
]


def free_ports(n: int) -> list[int]:
    socks, ports = [], []
    for _ in range(n):
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        socks.append(s)
        ports.append(s.getsockname()[1])
    for s in socks:
        s.close()
    return ports


class Demo:
    def __init__(self, base: Path, fast: bool):
        self.base, self.fast = base, fast
        p = free_ports(9)
        self.peer_port = dict(zip(LABELS, p[:4]))
        self.api_port = dict(zip(LABELS, p[4:8]))
        self.rogue_port = p[8]
        self.procs: dict[str, subprocess.Popen] = {}
        self.cl = {k: httpx.Client(base_url=f"http://127.0.0.1:{self.api_port[k]}", timeout=10) for k in LABELS}
        self.checks: list[tuple[str, bool, str]] = []
        self.metrics: dict = {}

    # ------------------------------------------------------------------ plumbing
    def say(self, msg: str) -> None:
        print(f"\n== {msg}", flush=True)

    def pause(self, s: float = 1.5) -> None:
        if not self.fast:
            time.sleep(s)

    def check(self, name: str, ok: bool, detail: str = "") -> None:
        self.checks.append((name, bool(ok), detail))
        print(f"   [{'PASS' if ok else 'FAIL'}] {name}" + (f" - {detail}" if detail else ""), flush=True)

    def wait(self, pred, timeout: float = 30.0, step: float = 0.1) -> float | None:
        t0 = time.perf_counter()
        while time.perf_counter() - t0 < timeout:
            try:
                if pred():
                    return time.perf_counter() - t0
            except (httpx.HTTPError, KeyError, ValueError):
                pass
            time.sleep(step)
        return None

    def get(self, k: str, path: str):
        r = self.cl[k].get(path)
        r.raise_for_status()
        return r.json()

    def post(self, k: str, path: str, body: dict, ok=(200,)):
        r = self.cl[k].post(path, json=body)
        if r.status_code not in ok:
            raise RuntimeError(f"{k} {path}: HTTP {r.status_code} {r.text[:200]}")
        return r.json()

    def start_node(self, k: str) -> None:
        i = LABELS.index(k)
        cmd = [sys.executable, "-m", "nexus.cli", "node", "--data", str(self.base / f"node{k}"), "--host", "127.0.0.1",
               "--port", str(self.peer_port[k]), "--api-port", str(self.api_port[k])]
        if i < 3:                                    # chain: each node dials the next one
            cmd += ["--peer", f"127.0.0.1:{self.peer_port[LABELS[i + 1]]}"]
        env = dict(os.environ, PYTHONPATH=str(ROOT / "core"), NEXUS_API_TOKEN="")
        log = open(self.base / f"node{k}.log", "ab")
        self.procs[k] = subprocess.Popen(cmd, cwd=self.base, env=env, stdout=log, stderr=subprocess.STDOUT)

    def stop_node(self, k: str) -> None:
        p = self.procs.pop(k, None)
        if p and p.poll() is None:
            p.send_signal(signal.SIGINT)
            try:
                p.wait(10)
            except subprocess.TimeoutExpired:
                p.kill()
                p.wait()

    def stop_all(self) -> None:
        for k in list(self.procs):
            self.stop_node(k)

    def peers(self, k: str) -> int:
        return len(self.get(k, "/api/status")["connected_peers"])

    def digests(self) -> set[str]:
        return {self.get(k, "/api/status")["digest"] for k in LABELS}

    # ------------------------------------------------------------------ setup
    def bootstrap(self) -> None:
        sys.path.insert(0, str(ROOT / "core"))
        from nexus.scenario import DEVICES, bootstrap_group, save_bootstrap
        b = bootstrap_group(DEVICES + [("E - Spare handset", "rescue_volunteer")])
        save_bootstrap(b, self.base)
        self.ids = {k: b.identities[i].node_id for i, k in enumerate(LABELS)}

    # ------------------------------------------------------------------ story
    def run(self) -> None:
        self.say("1. Four node processes in a chain A - B - C - D (A and D never connect directly)")
        for k in LABELS:
            self.start_node(k)
        t = self.wait(lambda: all(self.peers(k) >= (1 if k in "AD" else 2) for k in LABELS), timeout=45)
        self.check("all four processes up and linked", t is not None, f"{t:.1f} s" if t else "timeout")
        if t is None:
            raise SystemExit(1)
        for k in LABELS:
            s = self.get(k, "/api/status")
            print(f"   {s['display_name']:<24} pid {self.procs[k].pid:<7} http://127.0.0.1:{self.api_port[k]}")
        for owner, r in RESOURCES:
            self.post(owner, "/api/resources", dict(r, synthetic=True))
        self.pause()

        self.say("2. Volunteer B reports a family on a rooftop; it relays B -> C -> D and B -> A")
        iid = self.post("B", "/api/reports", {
            "category": "stranded_people", "title": "Family stranded on rooftop (SYNTHETIC)",
            "description": "Two adults, three children waving from roof", **ROOF, "accuracy_m": 15, "location_source": "gps",
            "severity": 5, "people_affected": 5, "synthetic": True,
            "needs": [{"resource_type": "boat", "units": 1}, {"resource_type": "first_aid_kit", "units": 2}]})["event_id"]
        t = self.wait(lambda: iid in self.get("D", "/api/state")["incidents"])
        hops = self.get("D", f"/api/events/{iid}")["relay"]["hops"] if t else None
        self.check("report reached D over 2 relays", t is not None and hops == 2, f"{t * 1000:.0f} ms, hops={hops}" if t else "")
        self.metrics["report_to_2hop_peer_ms"] = round(t * 1000, 1) if t else None
        self.pause()

        self.say("3. Responder C reports the same rooftop independently: flagged as a likely duplicate")
        obs = self.post("C", "/api/observations", {
            "category": "stranded_people", "description": "People on roof near canal, water at first floor",
            "lat": 12.97781, "lon": 80.22281, "accuracy_m": 25, "reported_urgency": 5, "synthetic": True})["event_id"]
        self.wait(lambda: obs in self.get("A", "/api/state")["observations"])
        dup = next((d for d in self.get("A", "/api/duplicates") if {d["a"], d["b"]} == {iid, obs}), None)
        self.check("duplicate suggested on A (not merged automatically)", dup is not None,
                   f"evidence score {dup['score']}" if dup else "")
        self.post("A", "/api/links", {"source_id": obs, "target_id": iid, "relation": "DUPLICATE_OF",
                                      "rationale": "same rooftop, confirmed by coordinator"})
        t = self.wait(lambda: self.get("D", f"/api/incidents/{iid}")["assessment"]["independent_sources"] == 2)
        both = iid in self.get("D", "/api/state")["incidents"] and obs in self.get("D", "/api/state")["observations"]
        self.check("coordinator link propagates; both originals kept", t is not None and both)
        self.pause()

        self.say("4. A spare handset (E) sends a forged and a tampered event to A: both rejected")
        before = len(self.get("A", "/api/security")["quarantine"])
        r = subprocess.run([sys.executable, __file__, "--rogue", str(self.base / "nodeE"), "--rogue-port", str(self.rogue_port),
                            "--target", f"127.0.0.1:{self.peer_port['A']}", "--impersonate", self.ids["B"]],
                           env=dict(os.environ, PYTHONPATH=str(ROOT / "core")), capture_output=True, text=True, timeout=60)
        sent = json.loads(r.stdout.strip().splitlines()[-1]) if r.returncode == 0 and r.stdout.strip() else {}
        t = self.wait(lambda: len(self.get("A", "/api/security")["quarantine"]) >= before + 2, timeout=15)
        q = self.get("A", "/api/security")["quarantine"]
        reasons = sorted({x["reason"] for x in q[: len(q) - before]})
        st = self.get("A", "/api/state")
        applied = [e for e in sent.get("event_ids", []) if e in st["incidents"]]
        self.check("forged and tampered events rejected by A", t is not None and not applied,
                   f"quarantined: {', '.join(reasons)}" if reasons else (r.stderr[-300:] or "no rejection recorded"))
        self.pause()

        self.say("5. Partition {A,B} | {C,D}; both halves keep working and both book the same boat")
        left, right = "AB", "CD"
        for k in LABELS:
            other = right if k in left else left
            self.post(k, "/api/demo/partition", {"isolate": [self.ids[o] for o in other]})
        self.wait(lambda: self.peers("B") <= 1 and self.peers("C") <= 1)
        l_inc = self.post("A", "/api/reports", {"category": "medical", "title": "Injured elder at relief camp (SYNTHETIC)",
                                                 "lat": 12.98756, "lon": 80.22501, "severity": 4, "synthetic": True,
                                                 "needs": [{"resource_type": "boat", "units": 1}]})["event_id"]
        r_inc = self.post("C", "/api/reports", {"category": "stranded_people", "title": "Residents trapped in school (SYNTHETIC)",
                                                 "lat": 12.98521, "lon": 80.22271, "severity": 5, "people_affected": 12,
                                                 "synthetic": True, "needs": [{"resource_type": "boat", "units": 1}]})["event_id"]
        self.wait(lambda: r_inc in self.get("D", "/api/state")["incidents"])
        self.post("A", "/api/assignments/approve", {"incident_id": l_inc, "resource_id": "boat-2", "assignment_id": "asg-left-boat2",
                                                    "note": "partition left"})
        self.post("D", "/api/assignments/approve", {"incident_id": r_inc, "resource_id": "boat-2", "assignment_id": "asg-right-boat2",
                                                    "note": "partition right"})
        dA, dD = self.get("A", "/api/status")["digest"], self.get("D", "/api/status")["digest"]
        right_state = self.get("D", "/api/state")["assignments"].get("asg-right-boat2", {})
        self.check("halves diverge while partitioned", dA != dD)
        self.check("booking made without the boat's owner stays tentative",
                   right_state.get("confirmation") in ("awaiting_owner", "proposed"), f"D sees {right_state.get('confirmation')}")
        self.pause()

        self.say("6. Reconnect: replicas converge and the double booking is surfaced, not silently resolved")
        for k in LABELS:
            self.post(k, "/api/demo/partition", {"isolate": []})
        t = self.wait(lambda: len(self.digests()) == 1, timeout=60)
        self.metrics["partition_reconciliation_s"] = round(t, 3) if t else None
        conf = self.get("B", "/api/conflicts") if t else []
        kinds = sorted({c["kind"] for c in conf})
        self.check("all four digests equal after reconnect", t is not None, f"{t:.2f} s" if t else "")
        self.check("double booking shown as a conflict", "resource_overallocated" in kinds,
                   ", ".join(kinds))
        self.metrics["conflicts_surfaced"] = kinds
        self.post("D", "/api/assignments/asg-right-boat2/cancel", {"reason": "boat-2 already committed by Control Room"})
        t = self.wait(lambda: all(not [c for c in self.get(k, "/api/conflicts") if "boat-2" in json.dumps(c)] for k in LABELS))
        self.check("human cancellation clears the conflict everywhere", t is not None)
        self.pause()

        self.say("7. Restart C: its data survives and it catches up on what it missed")
        c_before = self.get("C", "/api/status")["digest"]
        n_before = self.get("C", "/api/state")["event_count"]
        self.stop_node("C")
        missed = self.post("B", "/api/reports", {"category": "blocked_road", "title": "Tree across 100 Feet Road (SYNTHETIC)",
                                                  "lat": 12.98010, "lon": 80.21820, "severity": 2, "synthetic": True})["event_id"]
        # While C is down, read its database directly: what it holds survived the stop.
        v = subprocess.run([sys.executable, "-m", "nexus.cli", "verify", "--data", str(self.base / "nodeC")],
                           env=dict(os.environ, PYTHONPATH=str(ROOT / "core")), capture_output=True, text=True, timeout=60)
        m = v.stdout.split("ok: ")[-1].split(" events")[0] if v.returncode == 0 else ""
        on_disk = int(m) if m.isdigit() else 0
        self.check("C's database intact while stopped", on_disk >= n_before,
                   f"{on_disk} events on disk, integrity and hashes pass" if on_disk else (v.stdout + v.stderr)[-200:])
        self.start_node("C")
        t = self.wait(lambda: missed in self.get("C", "/api/state")["incidents"] and len(self.digests()) == 1, timeout=45)
        self.check("C caught up and all replicas agree", t is not None, f"{t:.2f} s" if t else f"digest before {c_before}")
        self.metrics["restart_catch_up_s"] = round(t, 3) if t else None

        self.metrics["per_node_metrics"] = {k: self.get(k, "/api/sync")["metrics"] for k in LABELS}


# ---------------------------------------------------------------------------- rogue
def rogue(data: str, port: int, target: str, impersonate: str) -> None:
    """Separate process: an enrolled spare handset that tries to slip bad events to A."""
    from nexus.cli import _load_node
    from nexus.networking.transports import TcpTransport
    from nexus.protocol.envelope import EventType as E, build_envelope, compute_event_id
    from nexus.protocol.envelope import LinkMessage as L

    async def main():
        node = _load_node(Path(data))
        await node.start([TcpTransport(node, "127.0.0.1", port)])
        node.add_static_peer(target)
        for _ in range(200):
            if node.sessions:
                break
            await asyncio.sleep(0.05)
        s = next(iter(node.sessions.values()))
        payload = {"category": "flooding", "title": "Fake all-clear (SYNTHETIC)", "description": "", "severity": 1,
                   "location": {"lat_e7": 129776200, "lon_e7": 802226600, "accuracy_m": 10, "source": "gps", "label": None},
                   "people_affected": None, "needs": [], "observed_at": int(time.time() * 1000), "evidence_refs": [],
                   "review_after_ms": None, "synthetic": True}
        # 1. tampered: signed by E, then the payload is changed in transit (content hash breaks).
        good = build_envelope(signer=node.identity, event_type=E.INCIDENT_CREATED, payload=payload, author_seq=900,
                              logical_clock=900)
        tampered = good.to_dict()
        tampered["body"]["payload"]["severity"] = 5
        # 2. forged: claims to come from volunteer B, but E signed it.
        forged = build_envelope(signer=node.identity, event_type=E.INCIDENT_CREATED, payload=payload, author_seq=901,
                                logical_clock=901).to_dict()
        forged["body"]["origin_node_id"] = impersonate      # id recomputed, so only the signature gives it away
        forged["body"]["event_id"] = compute_event_id({k: v for k, v in forged["body"].items() if k != "event_id"})
        await s.link.send({"t": L.SYNC_RESPONSE.value, "events": [tampered, forged]})
        await asyncio.sleep(1.0)
        await node.stop()
        print(json.dumps({"event_ids": [tampered["body"]["event_id"], forged["body"]["event_id"]]}))

    asyncio.run(main())


# ---------------------------------------------------------------------------- main
def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--fast", action="store_true", help="no pauses between steps")
    ap.add_argument("--keep", action="store_true", help="keep the demo directory and stop at the end (to inspect logs)")
    ap.add_argument("--hold", action="store_true", help="leave the four nodes running until Ctrl+C")
    ap.add_argument("--record", action="store_true", help=f"also write measurements to {RESULTS.relative_to(ROOT)}")
    ap.add_argument("--rogue", help=argparse.SUPPRESS)
    ap.add_argument("--rogue-port", type=int, help=argparse.SUPPRESS)
    ap.add_argument("--target", help=argparse.SUPPRESS)
    ap.add_argument("--impersonate", help=argparse.SUPPRESS)
    a = ap.parse_args()
    if a.rogue:
        rogue(a.rogue, a.rogue_port, a.target, a.impersonate)
        return 0

    base = Path(tempfile.mkdtemp(prefix="nexus-demo-"))
    (base / MARKER).write_text("synthetic NEXUS demo data; safe to delete\n")
    demo = Demo(base, a.fast)
    print(f"NEXUS demo (SYNTHETIC). Data: {base}\nLocally hosted test nodes: protocol behaviour, not radio performance.")
    t0 = time.perf_counter()
    try:
        demo.bootstrap()
        demo.run()
        if a.hold:
            print("\nNodes still running. Dashboards: " + ", ".join(f"http://127.0.0.1:{demo.api_port[k]}" for k in LABELS))
            print("Press Ctrl+C to stop and clean up.")
            while True:
                time.sleep(3600)
    except KeyboardInterrupt:
        pass
    except Exception as exc:  # a failed step is a failed demo, reported as such
        demo.check("demo ran to completion", False, f"{type(exc).__name__}: {exc}")
    finally:
        demo.stop_all()
        passed = sum(ok for _, ok, _ in demo.checks)
        out = {"name": "demo_run", "title": "Scripted demo: 4 node processes, localhost TCP (SYNTHETIC)",
               "kind": "measured - locally hosted processes over localhost TCP (not radio)",
               "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
               "environment": {"platform": platform.platform(), "python": platform.python_version()},
               "results": {"checks": [{"name": n, "pass": ok, "detail": d} for n, ok, d in demo.checks],
                           "passed": passed, "total": len(demo.checks), "wall_s": round(time.perf_counter() - t0, 2)}
                          | demo.metrics}
        (base / "demo_run.json").write_text(json.dumps(out, indent=2))
        if a.record:
            RESULTS.write_text(json.dumps(out, indent=2))
        print(f"\n{passed}/{len(demo.checks)} checks passed in {time.perf_counter() - t0:.1f} s")
        if a.keep:
            print(f"kept {base}")
        elif (base / MARKER).exists():           # only ever delete the directory this run created
            shutil.rmtree(base, ignore_errors=True)
    return 0 if demo.checks and all(ok for _, ok, _ in demo.checks) else 1


if __name__ == "__main__":
    sys.exit(main())
