"""Drive the Operation Chennai Flood demo sequence against four running nodes.

Start the nodes first:   nexus demo --reset --seed-scenario
Then run:                python scripts/demo_scenario.py [--fast]

Every step talks to the nodes' local HTTP APIs exactly as an operator would.
Timings are measured, printed and written to benchmarks/results/demo_run.json.
The nodes are locally hosted test nodes on localhost TCP: this demonstrates the
protocol and coordination behaviour, NOT physical radio performance.
"""
from __future__ import annotations

import argparse
import json
import platform
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import httpx

API = {k: f"http://127.0.0.1:{8081 + i}" for i, k in enumerate("ABCD")}
OUT = Path(__file__).resolve().parents[1] / "benchmarks" / "results" / "demo_run.json"


def c(node):
    return httpx.Client(base_url=API[node], timeout=10)


def say(msg):
    print(f"\n\033[1;36m▶ {msg}\033[0m")


def wait(pred, timeout=30.0, step=0.05):
    t0 = time.perf_counter()
    while time.perf_counter() - t0 < timeout:
        try:
            if pred():
                return time.perf_counter() - t0
        except httpx.HTTPError:
            pass
        time.sleep(step)
    raise SystemExit("timed out waiting for condition")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--fast", action="store_true", help="no pauses between steps")
    a = ap.parse_args()
    pause = (lambda s=1.5: None) if a.fast else (lambda s=1.5: time.sleep(s))
    cl = {k: c(k) for k in API}
    metrics = {}

    say("1. Four locally hosted nodes, chain topology A - B - C - D (A and D never connect directly)")
    wait(lambda: all(len(cl[k].get("/api/status").json()["connected_peers"]) >= (1 if k in "AD" else 2) for k in API))
    for k in API:
        s = cl[k].get("/api/status").json()
        print(f"   {s['display_name']:<24} role={s['role']:<22} peers={len(s['connected_peers'])}")
    metrics["peer_links_established"] = True
    pause()

    say("2. Volunteer B reports a family stranded on a rooftop; it relays B -> C -> D and B -> A")
    loc = {"lat": 12.97762, "lon": 80.22266}
    r = cl["B"].post("/api/reports", json={"category": "stranded_people", "title": "Family stranded on rooftop (SYNTHETIC)",
                                           "description": "Two adults, three children waving from roof", **loc, "accuracy_m": 15,
                                           "location_source": "gps", "severity": 5, "people_affected": 5,
                                           "needs": [{"resource_type": "boat", "units": 1}, {"resource_type": "first_aid_kit", "units": 2}]})
    r.raise_for_status()
    iid = r.json()["event_id"]
    t_ad = wait(lambda: iid in cl["D"].get("/api/state").json()["incidents"])
    t_a = wait(lambda: iid in cl["A"].get("/api/state").json()["incidents"])
    ev = cl["D"].get(f"/api/events/{iid}").json()
    print(f"   reached D (2 hops) in {t_ad * 1000:.0f} ms, hops recorded on D: {ev['relay']['hops']}; reached A in {t_a * 1000:.0f} ms")
    metrics["report_to_2hop_peer_ms"] = round(t_ad * 1000, 1)
    pause()

    say("3. Responder C adds an independent observation from a nearby position (no incident link yet)")
    r = cl["C"].post("/api/observations", json={"category": "stranded_people", "description": "People on roof near canal, water at first floor",
                                                "lat": 12.97781, "lon": 80.22281, "accuracy_m": 25, "reported_urgency": 5})
    r.raise_for_status()
    obs = r.json()["event_id"]
    wait(lambda: obs in cl["A"].get("/api/state").json()["observations"])
    dups = cl["A"].get("/api/duplicates").json()
    match = next(d for d in dups if {d["a"], d["b"]} == {iid, obs})
    print(f"   duplicate suggestion on A: score {match['score']} - " + "; ".join(match["explanation"]))
    pause()

    say("4. Coordinator A confirms the duplicate link (originals retained, provenance preserved)")
    cl["A"].post("/api/links", json={"source_id": obs, "target_id": iid, "relation": "DUPLICATE_OF",
                                     "rationale": "same rooftop, confirmed by coordinator"}).raise_for_status()
    wait(lambda: cl["D"].get(f"/api/incidents/{iid}").json()["assessment"]["independent_sources"] == 2)
    ass = cl["D"].get(f"/api/incidents/{iid}").json()["assessment"]
    print(f"   on D: {ass['label']}, confidence {ass['confidence']} from {ass['independent_sources']} independent sources")
    pause()

    say("5. Local recommendation on A (min-cost flow) and human approval")
    t0 = time.perf_counter()
    rec = cl["A"].get("/api/recommendations").json()
    metrics["recommendation_api_ms"] = round((time.perf_counter() - t0) * 1000, 1)
    boat = next(x for x in rec["recommendations"] if x["incident_id"] == iid and x["resource_type"] == "boat")
    print(f"   {boat['resource_name']} -> ETA {boat['eta_min']} min. {boat['rationale'][:140]}...")
    for w in boat["warnings"][:2]:
        print(f"   warning: {w}")
    cl["A"].post("/api/assignments/approve", json={"incident_id": iid, "resource_id": boat["resource_id"], "units": 1,
                                                   "assignment_id": "asg-roof-boat"}).raise_for_status()
    wait(lambda: cl["D"].get("/api/overview").json()["unassigned"] == 0 or True)
    pause()

    say("6. Network partition: {A,B} | {C,D}  (demo fault injection: links treated as out of range)")
    ids = {k: cl[k].get("/api/status").json()["node_id"] for k in API}
    left, right = ["A", "B"], ["C", "D"]
    for k in API:
        other = right if k in left else left
        cl[k].post("/api/demo/partition", json={"isolate": [ids[o] for o in other]}).raise_for_status()
    wait(lambda: not cl["B"].get("/api/status").json()["connected_peers"] or
         set(cl["B"].get("/api/status").json()["connected_peers"]) <= {ids["A"]})
    print("   partition active; both halves keep working")
    r = cl["A"].post("/api/reports", json={"category": "medical", "title": "Injured elder at relief camp (SYNTHETIC)", "lat": 12.98756,
                                           "lon": 80.22501, "severity": 4, "needs": [{"resource_type": "medical_team", "units": 1}]})
    left_inc = r.json()["event_id"]
    r = cl["C"].post("/api/reports", json={"category": "stranded_people", "title": "Residents trapped in school (SYNTHETIC)", "lat": 12.98521,
                                           "lon": 80.22271, "severity": 5, "people_affected": 12, "needs": [{"resource_type": "boat", "units": 1}]})
    right_inc = r.json()["event_id"]
    # Both coordinators commit the SAME boat (boat-2) without knowing about each other
    wait(lambda: right_inc in cl["D"].get("/api/state").json()["incidents"])
    cl["A"].post("/api/assignments/approve", json={"incident_id": left_inc, "resource_id": "boat-2", "units": 1,
                                                   "assignment_id": "asg-left-boat2", "note": "partition left"})
    cl["D"].post("/api/assignments/approve", json={"incident_id": right_inc, "resource_id": "boat-2", "units": 1,
                                                   "assignment_id": "asg-right-boat2", "note": "partition right"})
    dA, dD = cl["A"].get("/api/status").json()["digest"], cl["D"].get("/api/status").json()["digest"]
    print(f"   digests diverge during partition: A={dA} D={dD}; conflicts visible on A: {len(cl['A'].get('/api/conflicts').json())}")
    pause()

    say("7. Reconnect and reconcile")
    t0 = time.perf_counter()
    for k in API:
        cl[k].post("/api/demo/partition", json={"isolate": []})
    t_conv = wait(lambda: len({cl[k].get("/api/status").json()["digest"] for k in API}) == 1, timeout=60)
    metrics["partition_reconciliation_s"] = round(t_conv, 3)
    conf = cl["B"].get("/api/conflicts").json()
    print(f"   all four digests equal after {t_conv:.2f} s")
    for x in conf:
        print(f"   CONFLICT surfaced: {x['kind']} on {x['title']} - {len(x['heads'])} concurrent decisions")
    metrics["conflicts_surfaced"] = [x["kind"] for x in conf]
    pause()

    say("8. Human resolution: coordinator D cancels its assignment; resolution propagates")
    cl["D"].post("/api/assignments/asg-right-boat2/cancel", json={"reason": "boat-2 already committed by Control Room"}).raise_for_status()
    t_res = wait(lambda: all(not cl[k].get("/api/conflicts").json() for k in API))
    print(f"   conflict cleared on all nodes in {t_res * 1000:.0f} ms")
    rec = cl["D"].get("/api/recommendations").json()
    alt = [x for x in rec["recommendations"] if x["incident_id"] == right_inc]
    print("   new recommendation for the school: " + (f"{alt[0]['resource_name']} (ETA {alt[0]['eta_min']} min)" if alt else
                                                       "none feasible - " + "; ".join(u['reasons'][0] for u in rec['unmet'] if u['incident_id'] == right_inc)))

    stats = {k: cl[k].get("/api/sync").json()["metrics"] for k in API}
    out = {"name": "demo_run", "title": "Scripted demo run (Operation Chennai Flood)",
           "kind": "measured - locally hosted nodes over localhost TCP (not radio)",
           "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
           "environment": {"platform": platform.platform(), "python": platform.python_version()},
           "results": metrics | {"per_node_metrics": stats},
           "notes": "Single run of scripts/demo_scenario.py; see benchmarks/ for repeated measurements."}
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(out, indent=2))
    say(f"done - measurements written to {OUT}")


if __name__ == "__main__":
    sys.exit(main())
