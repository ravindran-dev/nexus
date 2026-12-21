"""Controlled Chennai drill (SYNTHETIC) - Phase 3.

    python scripts/chennai_drill.py              # in-process simulation, prints a status table
    python scripts/chennai_drill.py --physical   # prints the same drill as steps for real devices

Five devices, all synthetic:
    R  resident's phone        (civilian_reporter)
    V  volunteer's phone       (rescue_volunteer)  - the only one who walks between groups
    C1 north coordinator laptop (administrator)
    C2 south coordinator laptop (incident_coordinator)
    O  boat crew's phone       (authorized_responder) - controls boat-1, capacity 1

Every report is shown with separate, honest states:
    saved         stored durably on the author's device
    acknowledged  a device in direct contact confirmed it holds the report (link-level ack)
    relayed       some device received it second-hand (2+ hops from the author)
    delivered     a coordination laptop holds it
    unverified    shown to coordinators, but not corroborated by independent sources
    confirmed     a coordinator approved a resource for it AND the resource's crew accepted

"Author's view" is what the resident's phone itself can know. The drill observer sees every
device; the author cannot, so the author's phone never claims "delivered" on its own.

SIMULATION: the in-process mode runs the full stack (signatures, encrypted links, SQLite, sync)
over in-memory links in one process. It shows protocol and coordination behaviour, not radio
range, battery or Android background behaviour. Results: benchmarks/results/chennai_drill_sim.json
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "core"))

from nexus.networking.transports import MemoryNetwork, MemoryTransport  # noqa: E402
from nexus.protocol.envelope import EventType as E, Priority  # noqa: E402
from nexus.scenario import bootstrap_group, grid_loc, make_node  # noqa: E402
from nexus.storage.store import EventStore  # noqa: E402

DEVICES = [("C1 north coordinator (SYNTHETIC)", "administrator"), ("R resident (SYNTHETIC)", "civilian_reporter"),
           ("V volunteer (SYNTHETIC)", "rescue_volunteer"), ("C2 south coordinator (SYNTHETIC)", "incident_coordinator"),
           ("O boat crew (SYNTHETIC)", "authorized_responder")]
C1, R, V, C2, O = range(5)
TAGS = ["C1", "R", "V", "C2", "O"]

PHYSICAL_STEPS = """\
Controlled Chennai drill on real devices (all data SYNTHETIC). Record every step with
scripts/device_harness.py; nothing counts as a result unless a measurement file exists.

Setup: one group, five devices enrolled from C1's join code. Wi-Fi off on R (it starts alone).
 1. R (phone, alone) submits "Family on rooftop (SYNTHETIC)".     Expect on R: "saved on this phone, not sent yet".
 2. V walks into range of R (same hotspot).                       Expect on R: "sending to 1 connected device"; V holds it.
    harness: device_harness.py deliver --config B ...
 3. V leaves R and joins C1's network.                            Expect: C1's dashboard shows the report, hops 2.
    R still shows only what it can know (V acknowledged).
 4. V also reports the same rooftop.                              Expect: C1 suggests a duplicate; nothing merged.
 5. O advertises boat-1 while connected to C1 and C2.
 6. Split the networks: {R, V, C1} and {C2, O} (separate hotspots, no router between them).
    C1 approves boat-1 for the rooftop; C2 approves boat-1 for the underpass.
    Expect: C1 shows "waiting for the boat crew", never "confirmed". O accepts C2's booking.
 7. Force-stop V's app (adb shell am force-stop org.nexus.app) and restart it.  Expect: V keeps every report.
 8. Join both groups again.                                       Expect on both laptops: boat-1 CONTESTED.
 9. C1 cancels its booking (a human decision), recording why.     Expect: the underpass booking confirmed,
    the rooftop needs another resource; every device shows the same state (harness snapshot on each).
"""


def _ms() -> int:
    return int(time.time() * 1000)


async def wait(pred, timeout=25.0):
    t0 = time.monotonic()
    while time.monotonic() - t0 < timeout:
        if pred():
            return round(time.monotonic() - t0, 2)
        await asyncio.sleep(0.05)
    raise AssertionError("drill step did not complete within %.0fs" % timeout)


class Drill:
    def __init__(self, workdir: Path):
        self.workdir = workdir
        self.b = bootstrap_group(DEVICES)
        self.net = MemoryNetwork()
        self.inrange: set[frozenset] = set()
        self.nodes = [make_node(self.b, i, EventStore(workdir / f"{TAGS[i]}.db")) for i in range(5)]
        self.log: list[dict] = []

    def policy(self, s, d):
        return frozenset((s, d)) in self.inrange

    async def start(self, i):
        n = self.nodes[i]
        n.set_link_policy(self.policy)
        await n.start([MemoryTransport(n, self.net)])
        for j, m in enumerate(self.nodes):
            if j != i:
                n.add_static_peer(m.node_id)

    def link(self, *pairs, up=True):
        for a, c in pairs:
            key = frozenset((self.nodes[a].node_id, self.nodes[c].node_id))
            (self.inrange.add if up else self.inrange.discard)(key)
        for n in self.nodes:
            n.set_link_policy(self.policy)            # closes links that just went out of range

    def holds(self, i, eid):
        return self.nodes[i].store.has_event(eid)

    def status(self, eid: str, author: int, incident: str | None = None) -> dict:
        a = self.nodes[author]
        acked = a.store.acked_by(eid)
        relayed = any(self.holds(i, eid) and self.nodes[i].store.get_event(eid).relay.hops >= 2 for i in range(5))
        coord = [TAGS[i] for i in (C1, C2) if self.holds(i, eid)]
        inc = incident or eid
        view = self.nodes[C1] if self.holds(C1, eid) else self.nodes[C2]
        label = view.assessment().get(inc, {}).get("label") if coord else None
        confirmed = any(x["incident_id"] == inc and x["confirmation"] == "confirmed"
                        for x in view.state()["assignments"].values()) if coord else False
        return {"saved": a.store.has_event(eid), "acknowledged_by": [TAGS[self.idx(p)] for p in acked],
                "relayed": relayed, "delivered_to": coord, "verification": label, "confirmed": confirmed,
                "authors_view": a.store.delivery_states(a.node_id).get(eid, {}).get("state")}

    def idx(self, node_id):
        return next(i for i, n in enumerate(self.nodes) if n.node_id == node_id)

    def step(self, title, **facts):
        self.log.append({"step": title, **facts})
        print(f"\n== {title}")
        for k, v in facts.items():
            print(f"   {k}: {v}")


async def run(workdir: Path) -> dict:
    d = Drill(workdir)
    N = d.nodes
    for i in range(5):
        await d.start(i)
    g = N[C1].road_graph
    checks: dict[str, bool] = {}

    # Enrolment and the boat: everyone meets once at the staging area, then disperses.
    d.link((C1, V), (C1, C2), (C2, O), (C1, O), (V, R))
    boat = N[O].create(E.RESOURCE_ADVERTISEMENT, {
        "resource_id": "boat-1", "resource_type": "boat", "name": "Fishermen boat (SYNTHETIC)", "capacity": 1,
        "available": True, "location": grid_loc(g, "n05"), "capabilities": [], "constraints": "", "synthetic": True},
        priority=Priority.HIGH).event_id
    await wait(lambda: all(d.holds(i, boat) for i in range(5)))
    d.link((C1, V), (C1, C2), (C2, O), (C1, O), (V, R), up=False)
    await asyncio.sleep(0.3)

    def incident(i, title, node, **kw):
        p = {"category": "stranded_people", "title": title, "description": "drill (SYNTHETIC)", "location": grid_loc(g, node),
             "severity": 5, "people_affected": 4, "needs": [{"resource_type": "boat", "units": 1}],
             "observed_at": _ms(), "evidence_refs": [], "synthetic": True}
        p.update(kw)
        return N[i].create(E.INCIDENT_CREATED, p, priority=Priority.HIGH).event_id

    # 1. Resident alone.
    roof = incident(R, "Family on rooftop (SYNTHETIC)", "n13")
    await asyncio.sleep(0.5)
    s1 = d.status(roof, R)
    d.step("1 resident reports while alone", **s1)
    checks["1_saved_not_sent"] = s1["saved"] and not s1["acknowledged_by"] and s1["authors_view"] == "local_only"

    # 2. Volunteer comes into range.
    d.link((R, V))
    await wait(lambda: N[R].store.acked_by(roof))
    s2 = d.status(roof, R)
    d.step("2 volunteer in range of resident", **s2)
    checks["2_acknowledged_not_delivered"] = s2["acknowledged_by"] == ["V"] and not s2["delivered_to"]

    # 3. Volunteer walks to the north coordinator (data mule).
    d.link((R, V), up=False)
    d.link((V, C1))
    t = await wait(lambda: d.holds(C1, roof))
    s3 = d.status(roof, R)
    d.step("3 volunteer reaches north coordinator", seconds=t, hops_at_C1=N[C1].store.get_event(roof).relay.hops, **s3)
    checks["3_delivered_but_author_cannot_know"] = (s3["delivered_to"] == ["C1"] and s3["relayed"]
                                                    and s3["authors_view"] == "peer_acknowledged"
                                                    and s3["verification"] == "unverified")

    # 4. Volunteer reports the same rooftop.
    dup = incident(V, "People on a roof near the canal (SYNTHETIC)", "n13")
    await wait(lambda: d.holds(C1, dup))
    sugg = N[C1].duplicate_suggestions()
    pair = any({x.get("a"), x.get("b")} == {roof, dup} for x in sugg)
    d.step("4 duplicate report", duplicate_suggested=pair, incidents_at_C1=len(N[C1].state()["incidents"]))
    checks["4_duplicate_suggested_not_merged"] = pair and {roof, dup} <= set(N[C1].state()["incidents"])

    # 5/6. Partition: {R, V, C1} | {C2, O}; both coordinators book boat-1.
    under = incident(C2, "Underpass: car trapped (SYNTHETIC)", "n23")
    d.link((C2, O))
    await wait(lambda: d.holds(O, under))
    N[C1].approve(roof, "boat-1", 1, "asg-north", note="drill: rooftop first")
    N[C2].approve(under, "boat-1", 1, "asg-south", note="drill: underpass first")
    await wait(lambda: d.holds(O, N[C2].state()["assignments"]["asg-south"]["approval"]["event_id"]))
    N[O].acknowledge_assignment("asg-south", note="drill: crew heading to underpass")
    await wait(lambda: N[C2].state()["assignments"]["asg-south"]["confirmation"] == "confirmed")
    north = N[C1].state()["assignments"]["asg-north"]["confirmation"]
    d.step("6 partition: both coordinators book boat-1", north_at_C1=north,
           south_at_C2=N[C2].state()["assignments"]["asg-south"]["confirmation"])
    checks["6_unaccepted_booking_never_confirmed"] = north == "awaiting_owner"

    # 7. Volunteer's phone crashes and restarts from disk.
    held_before = N[V].store.counts().get("applied", 0)
    await N[V].stop()
    N[V].store.close()
    N[V] = make_node(d.b, V, EventStore(workdir / "V.db"))
    await d.start(V)
    held_after = N[V].store.counts().get("applied", 0)
    d.step("7 volunteer phone crash + restart", events_before=held_before, events_after=held_after)
    checks["7_crash_keeps_reports"] = held_after == held_before

    # 8. Groups meet again.
    d.link((V, C1), (C1, C2), (C2, O), (V, R))
    t = await wait(lambda: len({n.digest() for n in N}) == 1, timeout=40)
    asg = N[C1].state()["assignments"]
    d.step("8 groups reconnect", seconds_to_identical_state=t,
           north=asg["asg-north"]["confirmation"], south=asg["asg-south"]["confirmation"],
           conflicts=len(N[C1].state()["conflicts"]))
    checks["8_double_booking_flagged"] = asg["asg-north"]["confirmation"] == "contested" and N[C1].state()["conflicts"] != []

    # 9. A human settles it.
    N[C1].cancel_assignment("asg-north", reason="drill: boat already with the underpass crew; find another boat")
    await wait(lambda: len({n.digest() for n in N}) == 1 and
               N[R].state()["assignments"]["asg-north"]["confirmation"] == "cancelled", timeout=40)
    final = {TAGS[i]: {k: v["confirmation"] for k, v in N[i].state()["assignments"].items()} for i in range(5)}
    s9 = d.status(roof, R)
    d.step("9 human resolution and recovery", assignments=final["R"], roof=s9,
           underpass=d.status(under, C2, under))
    checks["9_all_devices_agree"] = all(f == final["C1"] for f in final.values())
    checks["9_rooftop_not_falsely_confirmed"] = not s9["confirmed"]
    checks["9_underpass_confirmed"] = d.status(under, C2, under)["confirmed"]

    for n in N:
        await n.stop()
        n.store.close()
    return {"kind": "simulation", "note": "in-process, in-memory links; not a radio or device measurement",
            "at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "steps": d.log, "checks": checks,
            "passed": all(checks.values())}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--physical", action="store_true", help="print the drill as steps for real devices")
    ap.add_argument("--out", default=str(ROOT / "benchmarks" / "results" / "chennai_drill_sim.json"))
    a = ap.parse_args()
    if a.physical:
        print(PHYSICAL_STEPS)
        return 0
    with tempfile.TemporaryDirectory(prefix="nexus-drill-") as tmp:
        res = asyncio.run(run(Path(tmp)))
    Path(a.out).parent.mkdir(parents=True, exist_ok=True)
    Path(a.out).write_text(json.dumps(res, indent=1, default=str))
    print("\nchecks:")
    for k, v in res["checks"].items():
        print(f"   {'PASS' if v else 'FAIL'}  {k}")
    print(f"\nwrote {a.out}")
    return 0 if res["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
