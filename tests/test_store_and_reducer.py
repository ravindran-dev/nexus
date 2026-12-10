import random

from nexus.graph.reducer import reduce_events, state_digest
from nexus.protocol.envelope import EventType as E, Priority
from nexus.scenario import ScenarioRunner, grid_loc, make_node
from nexus.storage.store import EventStore
from tests.conftest import incident_payload, now_ms


def test_outbox_survives_restart(boot, tmp_path):
    """FR-02: events are durable before sending; after restart all remain."""
    db = tmp_path / "events.db"
    n = make_node(boot, 1, EventStore(db))
    ids = [n.create(E.INCIDENT_CREATED, incident_payload(n.road_graph, title=f"r{i}")).event_id for i in range(10)]
    n.store.close()
    n2 = make_node(boot, 1, EventStore(db))
    assert all(n2.store.has_event(i) for i in ids)
    missing = n2.store.missing_for({"vv": {}, "extras": {}}, local_origin=n2.node_id)
    assert set(ids) <= {e.event_id for e in missing}
    # sequence numbers continue, never reused after restart
    e = n2.create(E.INCIDENT_CREATED, incident_payload(n2.road_graph, title="after restart"))
    assert e.seq == 11


def test_summary_tracks_gaps():
    s = EventStore()
    from nexus.security.identity import Identity
    from nexus.protocol.envelope import build_envelope
    ident = Identity.generate()
    envs = [build_envelope(signer=ident, event_type="SECURITY_ALERT",
                           payload={"kind": "flooding", "subject_node_id": None, "detail": str(i), "evidence_event_ids": []},
                           author_seq=i, logical_clock=i) for i in range(1, 7)]
    for i in (1, 2, 4, 6):
        s.insert_event(envs[i - 1])
    summ = s.summary()
    assert summ["vv"][ident.node_id] == 2 and summ["extras"][ident.node_id] == [4, 6]
    s.insert_event(envs[2])
    assert s.summary()["vv"][ident.node_id] == 4
    peer_has = {"vv": {ident.node_id: 1}, "extras": {ident.node_id: [4]}}
    assert sorted(e.seq for e in s.missing_for(peer_has)) == [2, 3, 6]


def test_missing_for_orders_membership_then_priority(nodes):
    n = nodes[0]
    lo = n.create(E.INCIDENT_CREATED, incident_payload(n.road_graph, title="low"), priority=Priority.LOW)
    hi = n.create(E.INCIDENT_CREATED, incident_payload(n.road_graph, title="hi"), priority=Priority.CRITICAL)
    out = n.store.missing_for({"vv": {}, "extras": {}})
    types = [e.event_type for e in out]
    assert types[: types.count("MEMBERSHIP_GRANTED")] == ["MEMBERSHIP_GRANTED"] * types.count("MEMBERSHIP_GRANTED")
    ids = [e.event_id for e in out]
    assert ids.index(hi.event_id) < ids.index(lo.event_id)


def test_hop_limit_stops_relay(nodes):
    a, b = nodes[0], nodes[1]
    env = a.create(E.INCIDENT_CREATED, incident_payload(a.road_graph), hop_limit=1)
    b.replica.ingest(env.to_dict(), a.node_id)  # hops becomes 1 == hop_limit
    assert env.event_id not in {e.event_id for e in b.store.missing_for({"vv": {}, "extras": {}}, local_origin=b.node_id)}


def test_reducer_is_order_independent(nodes):
    r = ScenarioRunner(nodes, nodes[0].road_graph, now_ms())
    r.all()
    events = []
    for n in nodes:
        events += n.store.events()
    uniq = {e.event_id: e for e in events}
    events = list(uniq.values())
    digests = set()
    for seed in range(8):
        random.Random(seed).shuffle(events)
        digests.add(state_digest(reduce_events(nodes[0].group, events)))
    assert len(digests) == 1


def _sync_all(nodes):
    events = {e.event_id: e for n in nodes for e in n.store.events()}
    for n in nodes:
        for e in sorted(events.values(), key=lambda e: e.lamport):
            n.replica.ingest(e.to_dict(), "test")


def test_concurrent_status_updates_conflict_then_resolve(nodes):
    a, c, d = nodes[0], nodes[2], nodes[3]
    inc = a.create(E.INCIDENT_CREATED, incident_payload(a.road_graph)).event_id
    _sync_all(nodes)
    # partition: C and D update concurrently, without seeing each other
    c.update_incident(inc, status="under_review", note="team on the way")
    d.update_incident(inc, severity=2, note="water receding")
    d.update_incident(inc, status="resolved", note="area cleared")
    _sync_all(nodes)
    conflicts = a.graph().conflicts()
    assert [x["field"] for x in conflicts] == ["status"]
    assert {h["value"] for h in conflicts[0]["heads"]} == {"under_review", "resolved"}
    # deterministic everywhere
    assert len({n.digest() for n in nodes}) == 1
    chosen = conflicts[0]["heads"][0]["event_id"]
    a.resolve_conflict(conflicts[0]["key"], chosen, "coordinator verified by radio")
    _sync_all(nodes)
    assert all(n.graph().conflicts() == [] for n in nodes)
    assert len({n.digest() for n in nodes}) == 1


def test_sequential_updates_do_not_conflict(nodes):
    a = nodes[0]
    inc = a.create(E.INCIDENT_CREATED, incident_payload(a.road_graph)).event_id
    a.update_incident(inc, status="under_review")
    a.update_incident(inc, status="assigned")
    a.update_incident(inc, status="resolved")
    st = a.state()["incidents"][inc]
    assert st["status"]["value"] == "resolved" and not st["status"]["conflicted"]


def test_partitioned_double_assignment_surfaced(nodes):
    a, d = nodes[0], nodes[3]
    a.create(E.RESOURCE_ADVERTISEMENT, {"resource_id": "boat-1", "resource_type": "boat", "name": "Boat", "capacity": 1,
                                        "available": True, "location": grid_loc(a.road_graph, "n05")})
    a.create(E.RESOURCE_ADVERTISEMENT, {"resource_id": "boat-2", "resource_type": "boat", "name": "Boat 2", "capacity": 1,
                                        "available": True, "location": grid_loc(a.road_graph, "n55")})
    i1 = a.create(E.INCIDENT_CREATED, incident_payload(a.road_graph, title="roof")).event_id
    i2 = a.create(E.INCIDENT_CREATED, incident_payload(a.road_graph, node="n44", title="school")).event_id
    _sync_all(nodes)
    # Two coordinators in two partitions: same boat to different incidents; two boats to the same incident
    a.approve(i1, "boat-1", 1, "asg-a")
    d.approve(i2, "boat-1", 1, "asg-d")
    d.approve(i1, "boat-2", 1, "asg-d2")
    _sync_all(nodes)
    kinds = sorted(c["kind"] for c in a.graph().conflicts())
    assert kinds == ["duplicate_assignment", "resource_overallocated"]
    over = next(c for c in a.graph().conflicts() if c["kind"] == "resource_overallocated")
    assert over["concurrent"] and over["approved_units"] == 2
    # resolve: cancel one, then record resolution
    a.create(E.ASSIGNMENT_CANCELLED, {"assignment_id": "asg-d", "reason": "boat-1 already committed"})
    a.create(E.ASSIGNMENT_CANCELLED, {"assignment_id": "asg-d2", "reason": "duplicate"})
    _sync_all(nodes)
    assert a.graph().conflicts() == []
    assert len({n.digest() for n in nodes}) == 1


def test_link_and_manual_split(nodes):
    a, c = nodes[0], nodes[2]
    i1 = a.create(E.INCIDENT_CREATED, incident_payload(a.road_graph, title="x")).event_id
    i2 = c.create(E.INCIDENT_CREATED, incident_payload(a.road_graph, title="y")).event_id
    _sync_all(nodes)
    link = c.create(E.OBSERVATION_LINKED, {"source_id": i2, "target_id": i1, "relation": "DUPLICATE_OF", "rationale": "same roof"})
    _sync_all(nodes)
    ass = a.assessment()
    assert ass[i2]["cluster_root"] == ass[i1]["cluster_root"] and ass[i1]["independent_sources"] == 2
    assert set(a.state()["incidents"]) == {i1, i2}  # originals retained
    c.create(E.OBSERVATION_UNLINKED, {"link_event_id": link.event_id, "rationale": "different buildings"})
    _sync_all(nodes)
    assert a.assessment()[i2]["cluster_root"] == i2
