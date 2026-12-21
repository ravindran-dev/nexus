"""Reproducible Chennai flood simulation (Phase 2I). All data is SYNTHETIC.

Four enrolled devices run the full NEXUS stack: Ed25519 identities, encrypted links,
SQLite files on disk and sync sessions. They connect over the in-process transport in a
chain A - B - C - D. The script walks through:

  1. initial reports, resources and road status (scenario data in nexus.scenario)
  2. duplicate reports of the same emergency -> suggestions, not merges
  3. a partition {A, B} | {C, D} in which both coordinators reserve the same boat
  4. healing -> the clash is visible as `contested` on every device
  5. human resolution on record, then owner acceptance -> `confirmed`
  6. unauthorised events: an unenrolled outsider, and a member outside its role
  7. a restart of device C from its database file while others keep reporting
  8. final check: every device holds the same events and the same state digest

Run:   python scripts/simulate_chennai.py [--seed N] [--out PATH]
This simulates protocol and coordination behaviour on one machine. It says nothing
about radio range, packet loss, battery or real phones (see
docs/PHYSICAL_DEVICE_TEST_PLAN.md).
"""
from __future__ import annotations

import argparse
import asyncio
import json
import platform
import random
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "core"))

from nexus.networking.transports import MemoryNetwork, MemoryTransport  # noqa: E402
from nexus.protocol.envelope import EventType as E, build_envelope  # noqa: E402
from nexus.scenario import DEVICES, ScenarioRunner, bootstrap_group, make_node, random_incident_payload  # noqa: E402
from nexus.security.identity import Identity  # noqa: E402
from nexus.storage.store import EventStore  # noqa: E402

A, B, C, D = range(4)
OUT = ROOT / "benchmarks" / "results" / "chennai_simulation.json"


def say(msg: str) -> None:
    print(f"\n== {msg}")


async def wait_for(pred, timeout: float = 30.0) -> float:
    t0 = time.perf_counter()
    while time.perf_counter() - t0 < timeout:
        if pred():
            return round(time.perf_counter() - t0, 3)
        await asyncio.sleep(0.05)
    raise SystemExit(f"FAILED: condition not reached within {timeout}s")


def converged(nodes) -> bool:
    return len({n.store.counts().get("applied", 0) for n in nodes}) == 1 and len({n.digest() for n in nodes}) == 1


def link_chain(nodes) -> None:
    for x, y in zip(nodes, nodes[1:]):
        x.add_static_peer(y.node_id)


async def run(seed: int, workdir: Path) -> dict:
    rng = random.Random(seed)
    report: dict = {"seed": seed, "steps": {}, "checks": {}}
    steps, checks = report["steps"], report["checks"]
    b = bootstrap_group(DEVICES)
    net = MemoryNetwork()
    paths = [workdir / f"{name[0]}.db" for name, _ in DEVICES]
    nodes = [make_node(b, i, store=EventStore(paths[i])) for i in range(4)]
    for n in nodes:
        await n.start([MemoryTransport(n, net)])
    link_chain(nodes)
    names = {n.node_id: DEVICES[i][0] for i, n in enumerate(nodes)}
    print("devices:", ", ".join(f"{DEVICES[i][0]} ({DEVICES[i][1]})" for i in range(4)))

    say("1. Initial reports, resources and road status")
    runner = ScenarioRunner(nodes, nodes[A].road_graph, int(time.time() * 1000))
    runner.all()
    steps["initial_sync_s"] = await wait_for(lambda: converged(nodes))
    st = nodes[D].state()
    print(f"   D sees {len(st['incidents'])} incidents, {len(st['resources'])} resources, {len(st['roads'])} road reports")
    checks["initial_reports_reach_far_end"] = len(st["incidents"]) >= 5

    say("2. Duplicate reports of the same emergency")
    sugg = nodes[A].duplicate_suggestions()
    truth = runner.truth_pairs()
    found = {frozenset((s["a"], s["b"])) for s in sugg if "a" in s and "b" in s}
    print(f"   {len(sugg)} suggestions, {len(found & truth)} match ground truth; nothing merged automatically")
    steps["duplicate_suggestions"] = len(sugg)
    steps["duplicate_true_positives"] = len(found & truth)
    checks["duplicates_suggested_not_merged"] = len(sugg) > 0 and len(nodes[A].state()["incidents"]) == len(st["incidents"])

    say("3. Partition {A, B} | {C, D}; both coordinators reserve boat-3")
    left = {nodes[A].node_id, nodes[B].node_id}
    for n in nodes:
        n.set_link_policy(lambda s, d: (s in left) == (d in left))
    await asyncio.sleep(0.5)
    i1, i2 = runner.ids["I1"], runner.ids["I2"]
    nodes[A].approve(i1, "boat-3", 1, "asg-A", note="rooftop family first")
    nodes[D].approve(i2, "boat-3", 1, "asg-D", note="underpass first")
    during = [nodes[k].create(E.INCIDENT_CREATED, random_incident_payload(nodes[k].road_graph, rng, int(time.time() * 1000))).event_id
              for k in (A, B, C, D) for _ in range(5)]
    await asyncio.sleep(1.0)
    split_digests = len({n.digest() for n in nodes})
    print(f"   during the split: {split_digests} different states; A sees asg-A as "
          f"{nodes[A].state()['assignments']['asg-A']['confirmation']}, D sees asg-D as "
          f"{nodes[D].state()['assignments']['asg-D']['confirmation']}")
    checks["partition_really_split"] = split_digests > 1

    say("4. Heal")
    t0 = time.perf_counter()
    for n in nodes:
        n.set_link_policy(None)
    link_chain(nodes)
    steps["heal_convergence_s"] = await wait_for(lambda: converged(nodes))
    st = nodes[C].state()
    confs = {aid: st["assignments"][aid]["confirmation"] for aid in ("asg-A", "asg-D")}
    over = [c for c in st["conflicts"] if c["kind"] == "resource_overallocated"]
    print(f"   converged in {steps['heal_convergence_s']}s; assignments: {confs}; conflict: {[c['key'] for c in over]}")
    checks["double_reservation_contested_everywhere"] = (
        set(confs.values()) == {"contested"} and len(over) == 1
        and all({n.state()["assignments"][a]["confirmation"] for a in confs} == {"contested"} for n in nodes))

    say("5. Human resolution on record, then owner acceptance")
    nodes[D].create(E.ASSIGNMENT_CANCELLED, {"assignment_id": "asg-D", "reason": "boat-3 already sent to the rooftop family"})
    await wait_for(lambda: converged(nodes) and nodes[B].state()["assignments"]["asg-D"]["state"] == "cancelled")
    nodes[B].acknowledge_assignment("asg-A", available=False, note="on our way")
    await wait_for(lambda: converged(nodes) and nodes[A].state()["assignments"]["asg-A"]["confirmation"] == "confirmed")
    st = nodes[D].state()
    print(f"   asg-A: {st['assignments']['asg-A']['confirmation']}, asg-D: {st['assignments']['asg-D']['confirmation']}, "
          f"open assignment conflicts: {sum(1 for c in st['conflicts'] if 'assign' in c['kind'] or 'alloc' in c['kind'])}")
    checks["resolution_then_owner_confirms"] = (
        st["assignments"]["asg-A"]["confirmation"] == "confirmed" and st["assignments"]["asg-D"]["confirmation"] == "cancelled")
    checks["resolution_in_audit_timeline"] = any("owner accepted" in x["summary"] for x in nodes[D].graph().timeline[i1])

    say("6. Unauthorised events")
    outsider = Identity.generate()
    fake = build_envelope(signer=outsider, event_type=E.INCIDENT_CREATED, author_seq=1, logical_clock=10_000,
                          payload=random_incident_payload(nodes[A].road_graph, rng, int(time.time() * 1000)))
    r_out = nodes[C].replica.ingest(fake.to_dict(), "simulation")
    seq_b = max(e.seq for e in nodes[B].store.events() if e.origin == nodes[B].node_id) + 1
    forbidden = build_envelope(signer=b.identities[B], event_type=E.ASSIGNMENT_APPROVED, author_seq=seq_b, logical_clock=10_001,
                               payload={"assignment_id": "asg-fake", "incident_id": i2, "resource_id": "boat-1", "units": 1,
                                        "note": "volunteer tries to approve"})
    r_role = nodes[C].replica.ingest(forbidden.to_dict(), "simulation")
    try:
        nodes[B].approve(i2, "boat-1", 1, "asg-local")
        local = "accepted"
    except PermissionError as e:
        local = f"refused: {e}"
    await asyncio.sleep(0.5)
    print(f"   outsider event on C: {r_out}; volunteer-signed approval on C: {r_role}; volunteer approving locally: {local}")
    steps["unauthorised"] = {"outsider": r_out, "role_violation": r_role, "local_approval": local}
    checks["unauthorised_not_applied"] = (
        all(fake.event_id not in {e.event_id for e in n.store.events()} for n in nodes)
        and all("asg-fake" not in n.state()["assignments"] for n in nodes) and local.startswith("refused"))

    say("7. Restart device C from its database while others keep reporting")
    before_c = nodes[C].store.counts().get("applied", 0)
    await nodes[C].stop()
    nodes[C].store.close()
    while_down = [nodes[k].create(E.INCIDENT_CREATED, random_incident_payload(nodes[k].road_graph, rng, int(time.time() * 1000))).event_id
                  for k in (A, B, D) for _ in range(10)]
    await asyncio.sleep(0.5)
    nodes[C] = make_node(b, C, store=EventStore(paths[C]))
    after_reopen = nodes[C].store.counts().get("applied", 0)
    await nodes[C].start([MemoryTransport(nodes[C], net)])
    link_chain(nodes)
    steps["restart_catch_up_s"] = await wait_for(lambda: converged(nodes))
    print(f"   C held {before_c} events before stopping, {after_reopen} after reopening, caught up in {steps['restart_catch_up_s']}s")
    checks["restart_loses_nothing"] = after_reopen == before_c and not nodes[C].store.integrity_problems()

    say("8. Final state")
    created = set(during) | set(while_down) | set(runner.ids.values())
    held = [{e.event_id for e in n.store.events()} for n in nodes]
    missing = {names[n.node_id]: len(created - h) for n, h in zip(nodes, held)}
    digests = {names[n.node_id]: n.digest()[:16] for n in nodes}
    print(f"   events per device: {[len(h) for h in held]}; missing created events: {missing}; digests: {set(digests.values())}")
    checks["no_event_lost"] = all(v == 0 for v in missing.values())
    checks["identical_state_everywhere"] = len(set(digests.values())) == 1
    report["final"] = {"events_per_device": dict(zip(names.values(), (len(h) for h in held))), "digests": digests,
                       "missing_created_events": missing}
    for n in nodes:
        await n.stop()
        n.store.close()
    return report


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--seed", type=int, default=2015)
    ap.add_argument("--out", type=Path, default=OUT)
    a = ap.parse_args()
    with tempfile.TemporaryDirectory(prefix="nexus-chennai-") as d:
        t0 = time.perf_counter()
        report = asyncio.run(run(a.seed, Path(d)))
    report["wall_s"] = round(time.perf_counter() - t0, 2)
    report["environment"] = {"python": platform.python_version(), "platform": platform.platform(),
                             "transport": "in-process memory links (no radio)", "data": "SYNTHETIC"}
    ok = all(report["checks"].values())
    report["result"] = "PASS" if ok else "FAIL"
    a.out.parent.mkdir(parents=True, exist_ok=True)
    a.out.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
    print("\nchecks:")
    for k, v in report["checks"].items():
        print(f"   {'PASS' if v else 'FAIL'}  {k}")
    print(f"\n{report['result']} in {report['wall_s']}s -> {a.out}")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
