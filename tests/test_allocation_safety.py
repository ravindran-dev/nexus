"""Phase 2C: the most important disaster-response failure, double allocation of one rescue
resource by disconnected coordinators, plus the other ways an assignment can be wrong.

Eventual consistency does NOT prevent double allocation during a partition: both
coordinators act on what they can see. What NEXUS guarantees is that after the partitions
merge the clash is visible, nothing is shown as confirmed, and a human resolves it on record.
"""
import pytest

from nexus.graph.reducer import reduce_events
from nexus.optimization.allocator import Allocator
from nexus.protocol.envelope import EventType as E
from nexus.scenario import bootstrap_group, grid_loc, make_node
from tests.conftest import incident_payload

DEVICES = [("Admin", "administrator"), ("Boat crew", "rescue_volunteer"), ("Coordinator North", "incident_coordinator"),
           ("Coordinator South", "incident_coordinator"), ("Medic", "rescue_volunteer")]


@pytest.fixture
def world():
    b = bootstrap_group(DEVICES)
    admin, crew, north, south, medic = (make_node(b, i) for i in range(5))
    crew.create(E.RESOURCE_ADVERTISEMENT, {"resource_id": "boat-1", "resource_type": "boat", "name": "Boat 1", "capacity": 1,
                                           "available": True, "location": grid_loc(crew.road_graph, "n05")})
    medic.create(E.RESOURCE_ADVERTISEMENT, {"resource_id": "med-1", "resource_type": "medical_team", "name": "Medics",
                                            "capacity": 2, "available": True, "location": grid_loc(medic.road_graph, "n11")})
    roof = crew.create(E.INCIDENT_CREATED, incident_payload(crew.road_graph, title="roof")).event_id
    school = medic.create(E.INCIDENT_CREATED, incident_payload(medic.road_graph, node="n44", title="school")).event_id
    nodes = [admin, crew, north, south, medic]
    sync(nodes)
    return dict(nodes=nodes, admin=admin, crew=crew, north=north, south=south, medic=medic, roof=roof, school=school)


def sync(nodes):
    events = {e.event_id: e for n in nodes for e in n.store.events()}
    for n in nodes:
        for e in sorted(events.values(), key=lambda e: e.lamport):
            n.replica.ingest(e.to_dict(), "test")


def test_partitioned_coordinators_cannot_both_be_confirmed(world):
    w = world
    # Partition: North and South each see the boat free and send it to a different incident.
    w["north"].approve(w["roof"], "boat-1", 1, "asg-north", note="roof first")
    w["south"].approve(w["school"], "boat-1", 1, "asg-south", note="school first")
    for side in ("north", "south"):                      # each side alone: approved, not confirmed
        a = w[side].state()["assignments"][f"asg-{side}"]
        assert a["confirmation"] == "awaiting_owner"
    sync(w["nodes"])
    st = w["admin"].state()
    assert {a["confirmation"] for a in st["assignments"].values()} == {"contested"}
    over = [c for c in st["conflicts"] if c["kind"] == "resource_overallocated"]
    assert len(over) == 1 and over[0]["concurrent"] and over[0]["approved_units"] == 2
    assert {h["by"] for h in over[0]["heads"]} == {w["north"].node_id, w["south"].node_id}
    # same picture on every device
    assert len({n.digest() for n in w["nodes"]}) == 1


def test_human_resolution_is_recorded_and_owner_confirms(world):
    w = world
    w["north"].approve(w["roof"], "boat-1", 1, "asg-north")
    w["south"].approve(w["school"], "boat-1", 1, "asg-south")
    sync(w["nodes"])
    # resolution: South withdraws, citing the conflict; the boat crew accepts North's task
    w["south"].create(E.ASSIGNMENT_CANCELLED, {"assignment_id": "asg-south", "reason": "boat-1 already sent to roof"})
    sync(w["nodes"])
    st = w["crew"].state()
    assert st["conflicts"] == []
    assert st["assignments"]["asg-north"]["confirmation"] == "awaiting_owner"
    assert st["assignments"]["asg-south"]["confirmation"] == "cancelled"
    w["crew"].acknowledge_assignment("asg-north", available=False)
    sync(w["nodes"])
    st = w["admin"].state()
    assert st["assignments"]["asg-north"]["confirmation"] == "confirmed"
    # audit: every step is a signed event with its author, on every device
    trail = [e.event_type for e in sorted(w["admin"].store.events(), key=lambda e: e.lamport)
             if e.event_type in ("ASSIGNMENT_APPROVED", "ASSIGNMENT_CANCELLED", "RESOURCE_UPDATED")]
    assert trail.count("ASSIGNMENT_APPROVED") == 2 and "ASSIGNMENT_CANCELLED" in trail and "RESOURCE_UPDATED" in trail
    assert any("owner accepted" in x["summary"] for x in w["admin"].graph().timeline[w["roof"]])


def test_only_the_resource_owner_can_confirm(world):
    w = world
    w["north"].approve(w["roof"], "boat-1", 1, "asg-north")
    sync(w["nodes"])
    with pytest.raises(PermissionError):
        w["medic"].acknowledge_assignment("asg-north")
    # a coordinator's own resource update referencing the approval does not count as acceptance
    w["south"].create(E.RESOURCE_UPDATED, {"resource_id": "boat-1", "note": "I say it's fine"},
                      refs=[w["north"].state()["assignments"]["asg-north"]["approval"]["event_id"]])
    sync(w["nodes"])
    assert w["admin"].state()["assignments"]["asg-north"]["confirmation"] == "awaiting_owner"


def test_local_approval_guards(world):
    w = world
    north = w["north"]
    with pytest.raises(ValueError, match="does not match"):
        north.approve(w["roof"], "med-1", 1)                   # roof needs a boat
    with pytest.raises(ValueError, match="free"):
        north.approve(w["roof"], "boat-1", 3)                  # capacity 1
    with pytest.raises(ValueError, match="not known"):
        north.approve(w["roof"], "heli-9", 1)
    w["crew"].update_resource("boat-1", available=False)
    sync(w["nodes"])
    with pytest.raises(ValueError, match="unavailable"):
        north.approve(w["roof"], "boat-1", 1)
    with pytest.raises(ValueError):                             # override needs a reason
        north.approve(w["roof"], "boat-1", 1, override=True)
    env = north.approve(w["roof"], "boat-1", 1, "asg-override", note="crew confirmed on radio", override=True)
    assert env.payload["note"] == "crew confirmed on radio"


def test_reducer_flags_wrong_type_and_excess_units_from_other_devices(world):
    """Approvals from other devices are not filtered by our local guard; the shared state
    still flags them for review."""
    w = world
    w["north"].create(E.ASSIGNMENT_APPROVED, {"assignment_id": "asg-x", "incident_id": w["roof"], "resource_id": "med-1",
                                              "units": 1, "note": ""})
    w["north"].create(E.ASSIGNMENT_APPROVED, {"assignment_id": "asg-y", "incident_id": w["school"], "resource_id": "boat-1",
                                              "units": 3, "note": ""})
    w["north"].create(E.ASSIGNMENT_APPROVED, {"assignment_id": "asg-z", "incident_id": w["school"], "resource_id": "ghost",
                                              "units": 1, "note": ""})
    sync(w["nodes"])
    st = w["admin"].state()
    kinds = {c["kind"] for c in st["conflicts"]}
    assert {"incompatible_resource_type", "assignment_exceeds_capacity", "unknown_resource"} <= kinds
    assert all(st["assignments"][a]["confirmation"] == "contested" for a in ("asg-x", "asg-y", "asg-z"))


def test_unavailable_stale_and_conflicted_resources_are_not_recommended(world):
    w = world
    a = w["admin"]
    w["crew"].update_resource("boat-1", available=False)
    sync(w["nodes"])
    rec = a.recommendations()
    assert {x["resource_id"]: x["reason"] for x in rec["excluded_resources"]}["boat-1"] == "reported unavailable"
    # stale: a clock 3 hours ahead sees every advertisement as old
    g = a.graph()
    st = g.to_dict()
    later = max(r["updated_at"] for r in st["resources"].values()) + 3 * 3_600_000
    res = Allocator(a.road_graph).recommend(st, a.verifier.assess(st), g.road_status_map(), now_ms=later).to_dict()
    assert all("stale" in x["reason"] or "unavailable" in x["reason"] for x in res["excluded_resources"])
    assert res["recommendations"] == []


def test_infeasible_and_insufficient_capacity_are_reported_as_unmet(world):
    w = world
    a = w["admin"]
    for k in range(3):   # three boat needs, one boat
        w["crew"].create(E.INCIDENT_CREATED, incident_payload(a.road_graph, title=f"extra {k}", node="n33"))
    sync(w["nodes"])
    for algo in ("greedy", "mincost"):
        rec = a.recommendations(algo)
        boats = [x for x in rec["recommendations"] if x["resource_type"] == "boat"]
        assert sum(x["units"] for x in boats) <= 1
        assert sum(u["units_short"] for u in rec["unmet"] if u["resource_type"] == "boat") >= 3
        assert all(x["provisional"] for x in rec["recommendations"])  # never automatic dispatch
    # infeasible: a medical need with every road blocked (boats may cross blocked roads by
    # design, see docs/RESOURCE_ALLOCATION_RULES.md, so the medical team, which travels by vehicle, is used)
    inc = w["medic"].create(E.INCIDENT_CREATED, incident_payload(a.road_graph, title="injured", node="n50",
                                                                 needs=[{"resource_type": "medical_team", "units": 1}]))
    sync(w["nodes"])
    blocked = {sid: "blocked" for sid in a.road_graph.segments}
    st = a.state()
    res = Allocator(a.road_graph).recommend(st, a.verifier.assess(st), blocked).to_dict()
    assert not [x for x in res["recommendations"] if x["resource_type"] == "medical_team"]
    med = next(u for u in res["unmet"] if u["incident_id"] == inc.event_id)
    assert any("no vehicle route" in r for r in med["reasons"]), med


def test_optimizer_never_worse_than_greedy_on_these_cases(world):
    a = world["admin"]
    for algo in ("greedy", "mincost"):
        assert a.recommendations(algo)["objective"] >= 0
    g, m = a.recommendations("greedy"), a.recommendations("mincost")
    assert m["objective"] <= g["objective"] + 1e-6


def test_assignment_state_is_order_independent(world):
    w = world
    w["north"].approve(w["roof"], "boat-1", 1, "asg-north")
    w["south"].approve(w["school"], "boat-1", 1, "asg-south")
    events = {e.event_id: e for n in w["nodes"] for e in n.store.events()}
    import random
    views = set()
    for seed in range(5):
        ev = list(events.values())
        random.Random(seed).shuffle(ev)
        st = reduce_events(w["admin"].group, ev).to_dict()
        views.add(tuple(sorted((k, v["confirmation"]) for k, v in st["assignments"].items())))
    assert views == {(("asg-north", "contested"), ("asg-south", "contested"))}
