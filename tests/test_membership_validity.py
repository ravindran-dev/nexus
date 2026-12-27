"""Phase 2A regression tests: certificate expiry, renewal, revocation, delayed delivery and
backdating. Every decision depends only on signed event fields, never on a replica's clock."""
import time

import pytest

from nexus.graph.reducer import reduce_events, state_digest
from nexus.protocol.envelope import EventType as E, build_envelope
from nexus.security.identity import Identity
from nexus.security.membership import CLOCK_SKEW_MS
from tests.conftest import incident_payload

DAY = 86_400_000


def now_ms():
    return int(time.time() * 1000)


def grant(admin, ident, role="rescue_volunteer", valid_from=None, valid_until=None, name="Field phone"):
    n = now_ms()
    return admin.create(E.MEMBERSHIP_GRANTED, {
        "group_id": admin.group.group_id, "node_id": ident.node_id, "public_key": ident.public_key_hex, "role": role,
        "display_name": name, "valid_from": n - DAY if valid_from is None else valid_from,
        "valid_until": n + DAY if valid_until is None else valid_until, "key_epoch": 0})


def signed(ident, seq, created_at, graph, lamport=None):
    """An event signed by ``ident`` with an explicit timestamp, as a device (or attacker) can."""
    return build_envelope(signer=ident, event_type=E.INCIDENT_CREATED, payload=incident_payload(graph),
                          author_seq=seq, logical_clock=lamport if lamport is not None else 10_000 + seq,
                          created_at=created_at)


@pytest.fixture
def group(nodes):
    admin, b, c = nodes[0], nodes[1], nodes[2]
    return admin, b, c, Identity.generate()


def test_event_within_validity_is_accepted(group):
    admin, b, _, x = group
    g = grant(admin, x)
    assert b.replica.ingest(g.to_dict()) == "new"
    assert b.replica.ingest(signed(x, 1, now_ms(), b.road_graph).to_dict()) == "new"
    assert len(b.state()["incidents"]) == 1


def test_expired_certificate_new_event_is_held_not_applied(group):
    admin, b, _, x = group
    g = grant(admin, x, valid_until=now_ms() - DAY)
    b.replica.ingest(g.to_dict())
    env = signed(x, 1, now_ms(), b.road_graph)
    assert b.replica.ingest(env.to_dict()) == "pending"
    assert b.store.get_event(env.event_id) is not None          # kept, in case a renewal is in transit
    assert b.state()["incidents"] == {}                          # but never shown or relayed


def test_skew_tolerance_is_bounded(group):
    admin, b, _, x = group
    until = now_ms() - DAY
    b.replica.ingest(grant(admin, x, valid_until=until).to_dict())
    assert b.replica.ingest(signed(x, 1, until + CLOCK_SKEW_MS - 1, b.road_graph).to_dict()) == "new"
    assert b.replica.ingest(signed(x, 2, until + CLOCK_SKEW_MS + 1, b.road_graph).to_dict()) == "pending"


def test_historical_event_delivered_after_expiry_is_kept(group):
    """Signed while valid, delivered weeks later after a partition: still a legitimate report."""
    admin, b, _, x = group
    until = now_ms() - 10 * DAY
    b.replica.ingest(grant(admin, x, valid_from=until - 30 * DAY, valid_until=until).to_dict())
    env = signed(x, 1, until - DAY, b.road_graph)
    assert b.replica.ingest(env.to_dict()) == "new"
    assert env.event_id in b.state()["incidents"]


def test_expired_device_cannot_author(nodes):
    admin, b = nodes[0], nodes[1]
    renew = admin.replica.grant_membership(b.identity.public_key_hex, "rescue_volunteer", "B", valid_days=-1)
    b.replica.ingest(renew.to_dict())
    with pytest.raises(PermissionError, match="expired"):
        b.create(E.INCIDENT_CREATED, incident_payload(b.road_graph))


def test_renewal_releases_held_events_in_any_order(group):
    admin, b, c, x = group
    expired = grant(admin, x, valid_until=now_ms() - DAY)
    renewed = grant(admin, x)  # later grant for the same key: the admin's latest wins
    env = signed(x, 1, now_ms(), b.road_graph, lamport=renewed.lamport + 1)
    # b: event first, renewal later
    b.replica.ingest(expired.to_dict())
    assert b.replica.ingest(env.to_dict()) == "pending"
    b.replica.ingest(renewed.to_dict())
    # c: renewal first
    for e in (expired, renewed, env):
        c.replica.ingest(e.to_dict())
    assert env.event_id in b.state()["incidents"] and env.event_id in c.state()["incidents"]
    assert b.store.counts().get("pending", 0) == 0


def test_admin_renews_expiring_members(nodes):
    admin, b = nodes[0], nodes[1]
    short = admin.replica.grant_membership(b.identity.public_key_hex, "rescue_volunteer", "B", valid_days=2)
    b.replica.ingest(short.to_dict())
    renewed = admin.renew_expiring()
    assert b.node_id in renewed
    assert admin.replica.membership.expires_at(b.node_id) > now_ms() + 20 * DAY
    assert admin.renew_expiring() == []  # nothing left to renew
    with pytest.raises(PermissionError):
        b.renew_membership(admin.node_id)  # only the administrator renews


def test_revoked_member_cannot_be_renewed(nodes):
    admin, b = nodes[0], nodes[1]
    admin.replica.revoke_membership(b.node_id, "lost device")
    with pytest.raises(PermissionError):
        admin.renew_membership(b.node_id)
    assert b.node_id not in admin.renew_expiring(within_ms=365 * DAY)


def test_revocation_keeps_history_and_blocks_new_events(nodes):
    """Events up to max_valid_seq stay valid and can arrive through an authorised relay;
    anything newer is refused. The revoked device itself cannot open a session."""
    admin, b, c = nodes[0], nodes[1], nodes[2]
    old = [b.create(E.INCIDENT_CREATED, incident_payload(b.road_graph, title=f"r{i}")) for i in range(3)]
    for e in old[:2]:
        admin.replica.ingest(e.to_dict(), b.node_id)
    rev = admin.replica.revoke_membership(b.node_id, "device stolen", max_valid_seq=old[-1].seq)
    after = b.create(E.INCIDENT_CREATED, incident_payload(b.road_graph, title="after revocation"))
    c.replica.ingest(rev.to_dict(), admin.node_id)
    for e in old:                                    # c learns b's history via relays, not from b
        assert c.replica.ingest(e.to_dict(), admin.node_id) == "new"
    assert c.replica.ingest(after.to_dict(), admin.node_id) == "rejected:revoked_author"

    class Peer:  # what authorize_peer sees after the handshake
        node_id, public_key, cert = b.node_id, b.identity.public_key_hex, None
    ok, why = c.authorize_peer(Peer())
    assert not ok and why == "membership revoked"


def test_backdated_event_is_flagged_deterministically(group):
    """A lapsed device can sign an old timestamp. That cannot be prevented offline, but the
    regression against its own earlier events is visible to coordinators on every replica."""
    admin, b, c, x = group
    until = now_ms() - DAY
    g = grant(admin, x, valid_from=until - 10 * DAY, valid_until=until)
    honest = signed(x, 1, until - 3600_000, b.road_graph)
    backdated = signed(x, 2, until - 5 * DAY, b.road_graph)
    for node, order in ((b, (g, honest, backdated)), (c, (g, backdated, honest))):
        for e in order:
            node.replica.ingest(e.to_dict())
    for node in (b, c):
        anomalies = node.state()["time_anomalies"]
        assert [a["event_id"] for a in anomalies] == [backdated.event_id]
    assert b.digest() == c.digest()


def test_state_does_not_depend_on_replica_clock(group, monkeypatch):
    admin, b, _, x = group
    until = now_ms() - DAY
    events = [grant(admin, x, valid_until=until), signed(x, 1, until - 1000, b.road_graph)]
    for e in events:
        b.replica.ingest(e.to_dict())
    applied = b.store.events("applied")
    d1 = state_digest(reduce_events(b.group, applied))
    real = time.time
    monkeypatch.setattr(time, "time", lambda: real() + 400 * 86400)  # a replica a year ahead
    assert state_digest(reduce_events(b.group, applied)) == d1
