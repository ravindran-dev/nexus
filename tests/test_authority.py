"""Phase 2.1 membership expiry: what happens to events of a device whose certificate has
expired. Trusted time is the newest administrator signature in the log, never a replica's
clock, so every replica holding the same events reaches the same decision."""
import random
import time

from nexus.graph.reducer import reduce_events, state_digest
from nexus.protocol.envelope import EventType as E, build_envelope
from nexus.security.authority import classify
from nexus.security.identity import Identity
from nexus.intelligence.verification import VerificationEngine
from tests.conftest import incident_payload

DAY = 86_400_000
HOUR = 3_600_000


def now_ms():
    return int(time.time() * 1000)


def grant(admin, ident, role="rescue_volunteer", valid_until=None):
    n = now_ms()
    return admin.create(E.MEMBERSHIP_GRANTED, {
        "group_id": admin.group.group_id, "node_id": ident.node_id, "public_key": ident.public_key_hex, "role": role,
        "display_name": "Field phone", "valid_from": n - 30 * DAY,
        "valid_until": n + DAY if valid_until is None else valid_until, "key_epoch": 0})


def signed(ident, seq, created_at, graph, event_type=E.INCIDENT_CREATED, payload=None, refs=None):
    return build_envelope(signer=ident, event_type=event_type,
                          payload=payload if payload is not None else incident_payload(graph),
                          author_seq=seq, logical_clock=10_000 + seq, created_at=created_at, refs=refs)


def advert(ident, seq, created_at, refs):
    """What NexusNode.checkpoint signs: a capability advert whose refs vouch for events."""
    return build_envelope(signer=ident, event_type=E.CAPABILITY_ADVERTISEMENT, payload={
        "display_name": "Admin", "platform": "test", "transports": ["none"], "agents": [], "inference": [],
        "battery_permille": None}, author_seq=seq, logical_clock=20_000 + seq, created_at=created_at, refs=refs)


def expired_setup(nodes, role="rescue_volunteer"):
    """X's certificate expired a day ago; the admin's grant (signed now) is the trusted time."""
    admin = nodes[0]
    x = Identity.generate()
    until = now_ms() - DAY
    return admin, x, until, grant(admin.replica, x, role=role, valid_until=until)


def test_valid_member_events_are_unaffected(nodes):
    admin = nodes[0]
    x = Identity.generate()
    g = grant(admin.replica, x)
    e = signed(x, 1, now_ms(), admin.road_graph)
    assert classify(admin.group, [g, e]) == {}
    st = reduce_events(admin.group, [g, e]).to_dict()
    assert st["incidents"][e.event_id]["authority"] == "valid"
    assert st["authority_review"] == []


def test_unanchored_report_after_expiry_is_uncertain_but_kept(nodes):
    admin, x, until, g = expired_setup(nodes)
    e = signed(x, 1, until - HOUR, admin.road_graph)      # claims to predate expiry; nothing proves it
    st = reduce_events(admin.group, [g, e]).to_dict()
    inc = st["incidents"][e.event_id]
    assert inc["authority"] == "uncertain"                 # visible for review
    labels = VerificationEngine().assess(st, now_ms())
    assert labels[e.event_id]["label"] == "unverified"
    assert any("uncertain authority" in f for f in labels[e.event_id]["factors"])


def test_peer_reference_before_expiry_anchors_history(nodes):
    admin, x, until, g = expired_setup(nodes)
    b = nodes[1]
    e1 = signed(x, 1, until - 3 * HOUR, admin.road_graph)
    e2 = signed(x, 2, until - 2 * HOUR, admin.road_graph)
    e3 = signed(x, 3, until - HOUR, admin.road_graph)
    # Another member referenced e2 before X expired: e1 and e2 provably existed in time.
    seen = signed(b.identity, 900, until - 90 * 60_000, admin.road_graph, refs=[e2.event_id])
    out = classify(admin.group, [g, e1, e2, e3, seen])
    assert e1.event_id not in out and e2.event_id not in out
    assert out[e3.event_id][0] == "uncertain"


def test_admin_checkpoint_anchors_history(nodes):
    admin, x, until, g = expired_setup(nodes)
    e1 = signed(x, 1, until - 2 * HOUR, admin.road_graph)
    cp = advert(admin.identity, 900, until - HOUR, [e1.event_id])
    assert classify(admin.group, [g, e1, cp]) == {}


def test_reference_after_expiry_does_not_anchor(nodes):
    admin, x, until, g = expired_setup(nodes)
    e1 = signed(x, 1, until - 2 * HOUR, admin.road_graph)
    late = advert(admin.identity, 900, until + 2 * HOUR, [e1.event_id])
    assert classify(admin.group, [g, e1, late])[e1.event_id][0] == "uncertain"


def test_backdated_event_is_rejected(nodes):
    """X references an admin event signed after X expired, yet claims an earlier time."""
    admin, x, until, g = expired_setup(nodes)
    later = advert(admin.identity, 900, until + HOUR, [])
    e = signed(x, 1, until - HOUR, admin.road_graph, refs=[later.event_id])
    out = classify(admin.group, [g, later, e])
    assert out[e.event_id][0] == "backdated"
    st = reduce_events(admin.group, [g, later, e]).to_dict()
    assert e.event_id not in st["incidents"]
    assert any(r["event_id"] == e.event_id and r["reason"] == "backdated_after_expiry" for r in st["rejected"])


def test_uncertain_coordinator_cannot_silently_apply_privileged_ops(nodes):
    admin, x, until, g = expired_setup(nodes, role="incident_coordinator")
    victim = signed(nodes[1].identity, 1, now_ms(), admin.road_graph)
    tomb = signed(x, 1, until - HOUR, admin.road_graph, event_type=E.TOMBSTONE,
                  payload={"target_event_id": victim.event_id, "reason": "duplicate"})
    g_b = grant(admin.replica, nodes[1].identity)
    st = reduce_events(admin.group, [g, g_b, victim, tomb]).to_dict()
    assert victim.event_id in st["incidents"] and not st["incidents"][victim.event_id].get("tombstoned")
    held = [r for r in st["authority_review"] if r["event_id"] == tomb.event_id]
    assert held and held[0]["type"] == "TOMBSTONE" and held[0]["status"] == "uncertain"


def test_same_tombstone_applies_when_anchored(nodes):
    admin, x, until, g = expired_setup(nodes, role="incident_coordinator")
    g_b = grant(admin.replica, nodes[1].identity)
    victim = signed(nodes[1].identity, 1, until - 3 * HOUR, admin.road_graph)
    tomb = signed(x, 1, until - 2 * HOUR, admin.road_graph, event_type=E.TOMBSTONE,
                  payload={"target_event_id": victim.event_id, "reason": "duplicate"})
    cp = advert(admin.identity, 900, until - HOUR, [tomb.event_id])
    st = reduce_events(admin.group, [g, g_b, victim, tomb, cp]).to_dict()
    assert st["authority_review"] == []
    assert victim.event_id not in st["incidents"] or st["incidents"][victim.event_id].get("tombstoned")


def test_classification_is_order_independent(nodes):
    admin, x, until, g = expired_setup(nodes)
    b = nodes[1]
    evs = [g, grant(admin.replica, b.identity)]
    evs += [signed(x, i, until - (10 - i) * HOUR, admin.road_graph) for i in range(1, 6)]
    evs.append(signed(b.identity, 1, until - 6 * HOUR, admin.road_graph, refs=[evs[3].event_id]))
    want = classify(admin.group, evs)
    digest = state_digest(reduce_events(admin.group, evs))
    rng = random.Random(7)
    for _ in range(5):
        shuffled = evs[:]
        rng.shuffle(shuffled)
        assert classify(admin.group, shuffled) == want
        assert state_digest(reduce_events(admin.group, shuffled)) == digest


def test_node_checkpoint_references_member_events(nodes):
    admin, b = nodes[0], nodes[1]
    e = b.replica.create(E.INCIDENT_CREATED, incident_payload(b.road_graph))
    admin.replica.ingest(e.to_dict())
    cp = admin.checkpoint()
    assert cp is not None and e.event_id in cp.refs
    assert admin.checkpoint() is None                     # nothing new to vouch for
    assert b.checkpoint() is None                         # only the administrator checkpoints


def _owner_booking(nodes, approval_at, ack_at):
    """Boat owned by X (authorized_responder) whose certificate expired a day ago. The resource
    advert is anchored by an admin checkpoint signed before the expiry."""
    admin, x, until, g = expired_setup(nodes, role="authorized_responder")
    g_r = grant(admin.replica, nodes[1].identity)
    inc = signed(nodes[1].identity, 1, until - 5 * HOUR, admin.road_graph)
    boat = signed(x, 1, until - 4 * HOUR, admin.road_graph, event_type=E.RESOURCE_ADVERTISEMENT, payload={
        "resource_id": "boat-x", "resource_type": "boat", "name": "Boat (SYNTHETIC)", "capacity": 1, "available": True,
        "location": incident_payload(admin.road_graph)["location"], "capabilities": [], "constraints": "", "synthetic": True})
    cp = advert(admin.identity, 900, until - 3 * HOUR, [boat.event_id])
    appr = signed(admin.identity, 901, approval_at(until), admin.road_graph, event_type=E.ASSIGNMENT_APPROVED,
                  payload={"assignment_id": "asg-x", "incident_id": inc.event_id, "resource_id": "boat-x", "units": 1,
                           "note": "drill"})
    # A real device's clock is always above the events it references.
    ack = build_envelope(signer=x, event_type=E.RESOURCE_UPDATED, payload={"resource_id": "boat-x", "note": "accepted"},
                         author_seq=2, logical_clock=appr.lamport + 1, created_at=ack_at(until), refs=[appr.event_id])
    return admin, ack, reduce_events(admin.group, [g, g_r, inc, boat, cp, appr, ack]).to_dict()


def test_uncertain_owner_acceptance_does_not_confirm_a_booking(nodes):
    """Phase 3 recheck: an owner whose authority is uncertain (expired, nothing anchors the
    acceptance) cannot turn a booking into 'confirmed'; the acceptance waits for a human."""
    admin, ack, st = _owner_booking(nodes, approval_at=lambda u: u - 2 * HOUR, ack_at=lambda u: u - HOUR)
    assert st["assignments"]["asg-x"]["confirmation"] == "awaiting_owner"
    held = [r for r in st["authority_review"] if r["event_id"] == ack.event_id]
    assert held and held[0]["type"] == "OWNER_ACK" and held[0]["status"] == "uncertain"


def test_backdated_owner_acceptance_is_rejected(nodes):
    """The acceptance claims a time before the expiry but references an approval signed after
    it: provably backdated, refused, and the booking is not confirmed."""
    admin, ack, st = _owner_booking(nodes, approval_at=lambda u: u + HOUR, ack_at=lambda u: u - HOUR)
    assert st["assignments"]["asg-x"]["confirmation"] != "confirmed"
    assert any(r["event_id"] == ack.event_id and r["reason"] == "backdated_after_expiry" for r in st["rejected"])
