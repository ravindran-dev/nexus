"""Phase 2B property-based tests (Hypothesis, derandomized so every run is identical).

Histories are generated as interleavings of concurrent updates and partial pairwise syncs
between three authors, so they contain real concurrency, not just shuffles of a fixed list.
"""
import random

from hypothesis import given, settings, strategies as st, HealthCheck

from nexus.graph.reducer import reduce_events, state_digest
from nexus.protocol.envelope import EventType as E, build_envelope
from nexus.scenario import bootstrap_group, make_node
from nexus.storage.store import EventStore
from tests.conftest import incident_payload

BOOT = bootstrap_group()  # keys generated once; each example gets fresh stores
SETTINGS = settings(max_examples=40, deadline=None, derandomize=True,
                    suppress_health_check=[HealthCheck.too_slow, HealthCheck.data_too_large])

ops = st.lists(st.one_of(
    st.tuples(st.just("update"), st.integers(0, 2), st.integers(1, 5)),
    st.tuples(st.just("sync"), st.integers(0, 2), st.integers(0, 2)),
    st.tuples(st.just("road"), st.integers(0, 2), st.sampled_from(["blocked", "flooded", "passable"])),
), min_size=1, max_size=25)


def history(op_list):
    """Run the ops on three authors (nodes 1-3). Returns (authors, all events, incident id)."""
    authors = [make_node(BOOT, i) for i in (1, 2, 3)]
    inc = authors[0].create(E.INCIDENT_CREATED, incident_payload(authors[0].road_graph)).event_id
    sync(authors[0], authors[1]); sync(authors[0], authors[2])
    for op in op_list:
        kind, a, x = op
        if kind == "update":
            authors[a].update_incident(inc, severity=x)
        elif kind == "road":
            authors[a].report_road("seg-1", x)
        elif a != x:
            sync(authors[a], authors[x])
    events = {e.event_id: e for n in authors for e in n.store.events("applied")}
    return authors, list(events.values()), inc


def sync(src, dst):
    for e in sorted(src.store.events("applied"), key=lambda e: e.lamport):
        dst.replica.ingest(e.to_dict(), src.node_id)


def fresh():
    return make_node(BOOT, 0, EventStore(":memory:"))


@SETTINGS
@given(ops, st.randoms(use_true_random=False))
def test_any_delivery_order_with_duplicates_converges(op_list, rnd):
    """Same authorised event set, any order, any duplication, membership certificates late:
    identical state. Unknown authors are held as pending and released when the cert lands."""
    _, events, _ = history(op_list)
    reference = state_digest(reduce_events(BOOT.group, events))
    wire = [e.to_dict() for e in events] + BOOT.membership_events
    wire += [rnd.choice(wire) for _ in range(len(wire) // 2)]             # duplicates
    rnd.shuffle(wire)
    # a replica that has not seen any membership event yet
    from nexus.node import NexusNode, NodeConfig
    r = NexusNode(BOOT.identities[0], BOOT.group, EventStore(":memory:"), NodeConfig(), None)
    for d in wire:
        assert not r.replica.ingest(d).startswith("rejected")
    assert r.store.counts().get("pending", 0) == 0
    assert r.digest() == reference


@SETTINGS
@given(ops)
def test_sync_is_idempotent_and_replay_safe(op_list):
    _, events, _ = history(op_list)
    r = fresh()
    first = [r.replica.ingest(e.to_dict()) for e in events]
    d1 = r.digest()
    second = [r.replica.ingest(e.to_dict()) for e in events]
    assert set(second) == {"duplicate"} and r.digest() == d1
    assert first.count("new") + first.count("duplicate") == len(events)


@SETTINGS
@given(ops, st.integers(0, 10_000))
def test_equivocation_never_replaces_an_accepted_event(op_list, pick):
    """Re-signing a different body under an already-used (origin, seq) is rejected, whatever
    the event and whatever the change."""
    authors, events, _ = history(op_list)
    victim = sorted(events, key=lambda e: e.event_id)[pick % len(events)]
    if victim.event_type.startswith("MEMBERSHIP"):
        return
    owner = next(a for a in authors if a.node_id == victim.origin) if victim.origin != BOOT.group.admin_node_id else None
    if owner is None:
        return
    r = fresh()
    for e in events:
        r.replica.ingest(e.to_dict())
    view = lambda: {k: r.state()[k] for k in ("incidents", "roads", "resources", "assignments", "links")}
    before = view()
    payload = dict(victim.payload, note="forged") if "note" in victim.payload else dict(victim.payload, title="forged")
    forged = build_envelope(signer=owner.identity, event_type=victim.event_type, payload=payload,
                            author_seq=victim.seq, logical_clock=victim.lamport, refs=victim.refs)
    assert r.replica.ingest(forged.to_dict()) in ("rejected:equivocation", "rejected:schema")
    assert not r.store.has_event(forged.event_id) and r.store.has_event(victim.event_id)
    assert view() == before   # only a signed SECURITY_ALERT is added, nothing is replaced


@SETTINGS
@given(ops)
def test_concurrent_writes_are_preserved_as_heads(op_list):
    """Causal register law: the severity heads are exactly the severity writes no other
    write superseded. Concurrent values are never silently dropped."""
    _, events, inc = history(op_list)
    writes, superseded = {inc}, set()
    for e in events:
        if e.event_type == E.INCIDENT_UPDATED.value and e.payload.get("severity") is not None:
            writes.add(e.event_id)
            superseded |= set(e.refs)
    expected = sorted(writes - superseded)
    reg = reduce_events(BOOT.group, events).to_dict()["incidents"][inc]["severity"]
    assert reg["heads"] == expected
    assert reg["conflicted"] == (len(set(reg["values"])) > 1)


def test_truncated_summary_never_starves_a_gap():
    """Regression for a sync stall found in Phase 2B: a receiver missing one low-priority
    event and holding >256 later ones out of order must get the gap in the next batch."""
    a = make_node(BOOT, 1)
    created = [a.create(E.CAPABILITY_ADVERTISEMENT, {"display_name": "x", "platform": "python", "transports": ["tcp"],
                                                     "agents": [], "inference": [], "battery_permille": None},
                        priority=0)]
    created += [a.create(E.INCIDENT_CREATED, incident_payload(a.road_graph, title=f"e{k}")) for k in range(400)]
    rx = make_node(BOOT, 2)
    for e in created[1:]:                       # everything except the low-priority first event
        rx.replica.ingest(e.to_dict())
    summary = rx.store.summary()
    assert summary["truncated"] == [a.node_id]
    batch = a.store.missing_for(summary, local_origin=a.node_id)
    seqs = {e.seq for e in batch if e.origin == a.node_id}
    assert created[0].seq in seqs
    assert not any(rx.store.has_event(e.event_id) for e in batch)   # no wasted duplicates
    random.seed(0)


def test_permanent_gap_neither_stalls_nor_resends_duplicates():
    """Regression: a seq that no peer can supply (expired or hop-limited) must not block
    delivery of the author's later events, and held events must not be re-sent."""
    a = make_node(BOOT, 1)
    created = [a.create(E.INCIDENT_CREATED, incident_payload(a.road_graph, title=f"e{k}")) for k in range(700)]
    rx, relay = make_node(BOOT, 2), make_node(BOOT, 3)
    gap = created[1]                                  # never reaches rx or relay
    for e in created[2:400]:
        rx.replica.ingest(e.to_dict())
    for e in created:
        if e is not gap:
            relay.replica.ingest(e.to_dict())
    summary = rx.store.summary()
    assert summary["truncated"] == [a.node_id] and summary["ranges_truncated"] == []
    sent = []
    for _ in range(5):                                # a few anti-entropy rounds
        batch = relay.store.missing_for(rx.store.summary())
        assert not any(rx.store.has_event(e.event_id) for e in batch)
        for e in batch:
            rx.replica.ingest(e.to_dict())
        sent += batch
    assert {e.seq for e in sent} >= {e.seq for e in created[400:]} | {created[0].seq}
    assert not rx.store.has_event(gap.event_id)
