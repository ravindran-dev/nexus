import math
import random
import time

from nexus.geo.routing import RoadGraph
from nexus.intelligence.verification import Report, VerificationEngine, reports_from_state
from nexus.scenario import load_test_grid as load_default_roads
from nexus.optimization.allocator import Allocator
from nexus.protocol.envelope import EventType as E
from nexus.scenario import ScenarioRunner, grid_loc, random_incident_payload
from tests.conftest import incident_payload, now_ms


def R(id, lat, lon, t, origin="o1", cat="flooding", acc=10, stance="supports"):
    return Report(id, "incident", cat, lat, lon, acc, t, origin, "rescue_volunteer", stance=stance)


def test_duplicate_scoring_rules():
    v = VerificationEngine()
    base = R("a", 12.98, 80.22, 0)
    assert v.pair_score(base, R("b", 12.98, 80.2201, 60_000)).score > 0.8        # ~11 m, 1 min
    assert v.pair_score(base, R("c", 12.98, 80.23, 60_000)) is None               # ~1 km
    assert v.pair_score(base, R("d", 12.98, 80.22, 30 * 60_000)) is None          # 30 min later
    assert v.pair_score(base, R("e", 12.98, 80.22, 0, cat="fire")) is None        # incompatible category
    # location uncertainty widens the gate
    far = R("f", 12.98, 80.2215, 0, acc=80)
    assert v.pair_score(base, far) is not None


def test_scenario_duplicate_precision_recall(nodes):
    r = ScenarioRunner(nodes, nodes[0].road_graph, now_ms())
    r.all()
    st = nodes[0].state()
    for n in nodes[1:]:
        for e in n.store.events():
            nodes[0].replica.ingest(e.to_dict())
    st = nodes[0].state()
    cands = nodes[0].verifier.duplicate_candidates(reports_from_state(st))
    predicted = {frozenset((c.a, c.b)) for c in cands}
    truth = r.truth_pairs()
    tp = len(predicted & truth)
    precision = tp / len(predicted)
    recall = tp / len(truth)
    assert precision >= 0.8 and recall >= 0.8, (precision, recall)
    # the old, separate event O6 must never be merged with the underpass incident
    assert frozenset((r.ids["O6"], r.ids["I2"])) not in predicted


def test_relayed_copies_and_same_device_do_not_inflate_confidence(nodes):
    a, b, c = nodes[0], nodes[1], nodes[2]
    inc = b.create(E.INCIDENT_CREATED, incident_payload(b.road_graph)).event_id
    for _ in range(3):  # same volunteer reports again and again
        b.create(E.INCIDENT_OBSERVATION, {"incident_id": inc, "category": "flooding", "description": "still flooded",
                                          "location": grid_loc(b.road_graph, "n13"), "observed_at": now_ms(),
                                          "reported_urgency": 4, "source_type": "human"})
    for e in b.store.events():
        c.replica.ingest(e.to_dict(), b.node_id)        # relay hop 1
    for e in c.store.events():
        a.replica.ingest(e.to_dict(), c.node_id)        # relay hop 2
    one = a.assessment()[inc]
    assert one["independent_sources"] == 1 and one["label"] == "unverified"
    c.create(E.INCIDENT_OBSERVATION, {"incident_id": inc, "category": "flooding", "description": "confirmed",
                                      "location": grid_loc(c.road_graph, "n13"), "observed_at": now_ms(),
                                      "reported_urgency": 4, "source_type": "human"})
    for e in c.store.events():
        a.replica.ingest(e.to_dict(), c.node_id)
    two = a.assessment()[inc]
    assert two["independent_sources"] == 2 and two["confidence"] > one["confidence"]
    assert two["label"] == "partially_corroborated"


def test_contradiction_lowers_confidence_and_flags(nodes):
    a, c = nodes[0], nodes[2]
    inc = a.create(E.INCIDENT_CREATED, incident_payload(a.road_graph)).event_id
    before = a.assessment()[inc]["confidence"]
    for e in a.store.events():
        c.replica.ingest(e.to_dict())
    c.create(E.INCIDENT_OBSERVATION, {"incident_id": inc, "category": "flooding", "description": "no water here",
                                      "location": grid_loc(c.road_graph, "n13"), "observed_at": now_ms(),
                                      "reported_urgency": 1, "source_type": "human", "stance": "contradicts"})
    for e in c.store.events():
        a.replica.ingest(e.to_dict())
    after = a.assessment()[inc]
    assert after["label"] == "conflicting" and after["confidence"] < before


def test_stale_label():
    from nexus.intelligence.verification import VerificationConfig
    v = VerificationEngine(VerificationConfig(stale_after_ms=1000))
    state = {"incidents": {"x" * 32: {"id": "x" * 32, "category": "flooding", "location": {"lat": 1, "lon": 1, "accuracy_m": 5},
                                      "observed_at": 0, "created_by": "o", "reporter_role": "rescue_volunteer",
                                      "status": {"value": "reported"}, "lamport": 1}},
             "observations": {}, "links": {}}
    assert v.assess(state, now_ms=10_000)["x" * 32]["label"] == "stale"


# ------------------------------------------------------------------ routing
def test_astar_matches_dijkstra_and_avoids_blocks():
    g = load_default_roads()
    rng = random.Random(1)
    nodes = list(g.nodes)
    status = {s: rng.choice(["blocked", "flooded", "passable", "unknown"]) for s in rng.sample(list(g.segments), 20)}
    for _ in range(40):
        a, b = rng.sample(nodes, 2)
        for mode in ("vehicle", "boat", "walk"):
            r1 = g.route(a, b, mode, status, "astar")
            r2 = g.route(a, b, mode, status, "dijkstra")
            assert r1.found == r2.found
            if r1.found:
                assert math.isclose(r1.travel_s, r2.travel_s, rel_tol=1e-9)
                assert r1.expanded <= r2.expanded
                if mode == "vehicle":
                    assert not any(status.get(s) in ("blocked", "flooded") for s in r1.segments)
                assert any("not verified safe" in w for w in r1.warnings)


def test_no_route_reported_when_cut_off():
    g = load_default_roads()
    status = {s: "blocked" for s, seg in g.segments.items() if "n00" in (seg.a, seg.b)}
    r = g.route("n00", "n55", "vehicle", status)
    assert not r.found and r.warnings


# ------------------------------------------------------------------ allocation
def _alloc_state(nodes, runner=True):
    r = ScenarioRunner(nodes, nodes[0].road_graph, now_ms())
    r.all()
    for n in nodes[1:]:
        for e in n.store.events():
            nodes[0].replica.ingest(e.to_dict())
    return nodes[0], r


def test_recommendations_respect_hard_constraints(nodes):
    n, r = _alloc_state(nodes)
    rec = n.recommendations()
    st = n.state()
    used: dict[str, int] = {}
    for x in rec["recommendations"]:
        res = st["resources"][x["resource_id"]]
        inc = st["incidents"][x["incident_id"]]
        assert res["type"] in {nd["resource_type"] for nd in inc["needs"]["value"]}
        used[x["resource_id"]] = used.get(x["resource_id"], 0) + x["units"]
        assert x["rationale"] and x["warnings"] and x["provisional"]
    for rid, u in used.items():
        assert u <= st["resources"][rid]["capacity"]["value"]


def test_unavailable_and_stale_resources_excluded(nodes):
    n, r = _alloc_state(nodes)
    owner = nodes[2]  # boat-1 owner
    owner.update_resource("boat-1", available=False)
    for e in owner.store.events():
        n.replica.ingest(e.to_dict())
    rec = n.recommendations()
    assert all(x["resource_id"] != "boat-1" for x in rec["recommendations"])
    assert any(x["resource_id"] == "boat-1" for x in rec["excluded_resources"])
    stale = Allocator(n.road_graph, stale_after_ms=1).recommend(n.state(), n.assessment(), {}, now_ms=now_ms() + 10_000)
    assert stale["recommendations"] == [] if isinstance(stale, dict) else stale.recommendations == []


def test_mincost_never_worse_than_greedy_on_random_cases():
    """50 synthetic cases: no hard-constraint violation; optimised objective <= greedy."""
    g = load_default_roads()
    alloc = Allocator(g)
    rng = random.Random(7)
    worse = 0
    for case in range(50):
        now = now_ms()
        incidents, resources = {}, {}
        for i in range(rng.randint(3, 12)):
            p = random_incident_payload(g, rng, now)
            iid = f"{case:04d}{i:028d}"
            incidents[iid] = {"id": iid, "title": p["title"], "category": p["category"], "status": {"value": "reported"},
                              "severity": {"value": p["severity"]}, "people_affected": {"value": p["people_affected"]},
                              "needs": {"value": p["needs"]}, "location": {"lat": p["location"]["lat_e7"] / 1e7, "lon": p["location"]["lon_e7"] / 1e7}}
        for j in range(rng.randint(2, 8)):
            node = rng.choice(list(g.nodes))
            rt = rng.choice(["boat", "medical_team", "vehicle", "food_water"])
            resources[f"r{j}"] = {"id": f"r{j}", "name": f"r{j}", "type": rt, "owner": "o", "updated_at": now,
                                  "available": {"value": True, "conflicted": False}, "capacity": {"value": rng.randint(1, 3), "conflicted": False},
                                  "location": {"value": {"lat": g.nodes[node][0], "lon": g.nodes[node][1]}}}
        st = {"incidents": incidents, "resources": resources, "assignments": {}}
        ass = {k: {"confidence": rng.random(), "label": "unverified", "is_primary": True} for k in incidents}
        status = {s: rng.choice(["blocked", "flooded"]) for s in rng.sample(list(g.segments), 10)}
        gr = alloc.recommend(st, ass, status, "greedy")
        mc = alloc.recommend(st, ass, status, "mincost")
        for res in (gr, mc):
            used = {}
            for x in res.recommendations:
                assert resources[x["resource_id"]]["type"] == x["resource_type"]
                used[x["resource_id"]] = used.get(x["resource_id"], 0) + x["units"]
            for rid, u in used.items():
                assert u <= resources[rid]["capacity"]["value"]
        assert mc.objective <= gr.objective + 1e-6
        worse += mc.objective > gr.objective + 1e-6
    assert worse == 0


def test_hungarian_fallback_matches_ortools_objective(nodes, monkeypatch):
    n, r = _alloc_state(nodes)
    st, ass, roads = n.state(), n.assessment(), n.graph().road_status_map()
    a = Allocator(n.road_graph)
    mc = a.recommend(st, ass, roads, "mincost")
    d, s, _ = a.build(st, ass, roads)
    cand = {(i, j): a.candidate(si, dj, roads) for i, si in enumerate(s) for j, dj in enumerate(d)}
    flows = a._hungarian(s, d, cand)
    hung = a._explain("mincost", "scipy_hungarian", s, d, cand, flows, [])
    assert math.isclose(hung.objective, mc.objective, rel_tol=1e-3)
