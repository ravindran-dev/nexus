"""Phase 3 memory work: the streamed paths must give exactly the old answers.

``state_digest`` now hashes the state one entity at a time and ``NexusNode.graph`` folds
events page by page from SQLite with a light metadata pass for the authority checks.
These tests compare both against the straightforward whole-list computations."""

import hashlib
import json
import random

from nexus.graph.reducer import reduce_events, reduce_stream, state_digest
from nexus.protocol.envelope import EventType as E
from nexus.scenario import ScenarioRunner, make_node
from nexus.security.authority import classify
from nexus.storage.store import EventStore
from tests.conftest import incident_payload, now_ms
from tests.test_allocation_safety import sync, world  # noqa: F401  (pytest fixture)


def reference_digest(state) -> str:
    """The Phase 2 implementation: build the whole export, dump it, hash it."""
    d = state.to_dict()
    for inc in d["incidents"].values():
        inc.pop("priority", None)
    blob = json.dumps(
        d, sort_keys=True, default=lambda o: sorted(o) if isinstance(o, set) else str(o)
    )
    return hashlib.sha256(blob.encode()).hexdigest()[:16]


def _all_events(nodes):
    return list({e.event_id: e for n in nodes for e in n.store.events()}.values())


def test_streamed_digest_matches_whole_dump_on_scenario(nodes):
    ScenarioRunner(nodes, nodes[0].road_graph, now_ms()).all()
    st = reduce_events(nodes[0].group, _all_events(nodes))
    assert st.incidents and st.resources and st.roads
    assert state_digest(st) == reference_digest(st)


def test_streamed_digest_matches_with_conflicts_and_bookings(world):
    w = world
    w["north"].approve(w["roof"], "boat-1", 1, "asg-1")
    w["south"].approve(w["school"], "boat-1", 1, "asg-2")  # concurrent: over-allocation
    sync(w["nodes"])
    w["crew"].acknowledge_assignment("asg-1")
    sync(w["nodes"])
    g = w["admin"].graph()
    assert g.to_dict()["conflicts"]
    assert state_digest(g) == reference_digest(g)


def test_store_stream_equals_list_reduce(boot, tmp_path):
    store = EventStore(tmp_path / "n.db")
    n = make_node(boot, 1, store)
    for i in range(25):
        n.create(E.INCIDENT_CREATED, incident_payload(n.road_graph, title=f"r{i}"))
    events = store.events("applied")
    bound = store.snapshot_bound()
    meta = store.event_meta("applied", bound)
    assert [m.event_id for m in meta] == [e.event_id for e in events]
    assert classify(n.group, meta) == classify(n.group, events)
    streamed = reduce_stream(
        n.group, meta, store.iter_events("applied", bound, page=4)
    )  # many small pages
    assert state_digest(streamed) == state_digest(reduce_events(n.group, events))
    assert n.digest() == state_digest(reduce_events(n.group, events))


def test_paged_replay_ignores_rows_inserted_after_the_snapshot(boot, tmp_path):
    store = EventStore(tmp_path / "n.db")
    n = make_node(boot, 1, store)
    for i in range(5):
        n.create(E.INCIDENT_CREATED, incident_payload(n.road_graph, title=f"r{i}"))
    bound = store.snapshot_bound()
    meta = store.event_meta("applied", bound)
    it = store.iter_events("applied", bound, page=2)
    first = next(it)
    late = n.create(E.INCIDENT_CREATED, incident_payload(n.road_graph, title="late"))
    rest = [first] + list(it)
    assert late.event_id not in {e.event_id for e in rest}
    assert len(rest) == len(meta)
    # The node itself sees the new event on its next read (the store version changed).
    assert late.event_id in n.graph().incidents


def test_authority_and_anomalies_unchanged_on_shuffled_light_rows(nodes):
    ScenarioRunner(nodes, nodes[0].road_graph, now_ms()).all()
    store = EventStore(":memory:")
    for e in _all_events(nodes):
        store.insert_event(e)
    events = store.events("applied")
    meta = store.event_meta("applied")
    random.Random(3).shuffle(meta)
    assert classify(nodes[0].group, meta) == classify(nodes[0].group, events)
    st = reduce_stream(
        nodes[0].group,
        meta,
        iter(sorted(events, key=lambda e: (e.lamport, e.event_id))),
    )
    assert state_digest(st) == state_digest(reduce_events(nodes[0].group, events))
