import asyncio
import copy

import pytest

from nexus.networking.secure_channel import HandshakeError
from nexus.networking.transports import TcpTransport
from nexus.protocol.envelope import EventType as E, build_envelope
from nexus.scenario import bootstrap_group, make_node
from nexus.security.identity import Identity
from nexus.security.roles import can_emit
from tests.conftest import incident_payload, wait_until


def test_role_matrix():
    assert can_emit("civilian_reporter", "INCIDENT_CREATED")
    assert not can_emit("civilian_reporter", "ASSIGNMENT_APPROVED")
    assert not can_emit("rescue_volunteer", "ASSIGNMENT_APPROVED")
    assert can_emit("incident_coordinator", "ASSIGNMENT_APPROVED")
    assert not can_emit("incident_coordinator", "MEMBERSHIP_GRANTED")
    assert not can_emit("observer", "INCIDENT_CREATED")


def test_identity_persistence_with_passphrase(tmp_path):
    i = Identity.generate()
    i.save(tmp_path / "k.pem", b"pass")
    assert Identity.load(tmp_path / "k.pem", b"pass").node_id == i.node_id
    with pytest.raises(Exception):
        Identity.load(tmp_path / "k.pem", b"wrong")
    assert oct((tmp_path / "k.pem").stat().st_mode & 0o777) == "0o600"


def test_valid_event_accepted_and_replay_is_idempotent(nodes):
    a, b = nodes[0], nodes[1]
    env = a.create(E.INCIDENT_CREATED, incident_payload(a.road_graph))
    assert b.replica.ingest(env.to_dict(), a.node_id) == "new"
    for _ in range(5):
        assert b.replica.ingest(env.to_dict(), a.node_id) == "duplicate"
    assert len(b.state()["incidents"]) == 1


def test_invalid_signature_rejected_and_alerted(nodes):
    a, b = nodes[0], nodes[1]
    d = a.create(E.INCIDENT_CREATED, incident_payload(a.road_graph)).to_dict()
    d["signature"] = ("0" if d["signature"][0] != "0" else "1") + d["signature"][1:]
    assert b.replica.ingest(d, a.node_id) == "rejected:bad_signature"
    assert any(x["reason"] == "bad_signature" for x in b.store.quarantined())
    assert any(e.event_type == "SECURITY_ALERT" for e in b.store.events())


def test_forged_author_with_own_key_rejected(nodes):
    """An attacker signs with their own key but claims a member's node id."""
    a, b = nodes[0], nodes[1]
    attacker = Identity.generate()
    attacker.node_id = a.node_id  # spoof
    env = build_envelope(signer=attacker, event_type="INCIDENT_CREATED", payload=incident_payload(a.road_graph),
                         author_seq=99, logical_clock=99)
    assert b.replica.ingest(env.to_dict()) == "rejected:bad_signature"


def test_non_member_events_never_applied(nodes):
    outsider = Identity.generate()
    env = build_envelope(signer=outsider, event_type="INCIDENT_CREATED", payload=incident_payload(nodes[0].road_graph),
                         author_seq=1, logical_clock=1)
    assert nodes[1].replica.ingest(env.to_dict()) == "pending"   # unknown author: held, not applied, not relayed
    assert nodes[1].state()["incidents"] == {}
    assert nodes[1].store.missing_for({"vv": {}, "extras": {}}) and all(
        e.origin != outsider.node_id for e in nodes[1].store.missing_for({"vv": {}, "extras": {}}))


def test_unauthorized_role_rejected(nodes):
    volunteer, coord = nodes[1], nodes[3]
    with pytest.raises(PermissionError):
        volunteer.create(E.ASSIGNMENT_APPROVED, {"assignment_id": "x", "incident_id": "a" * 32, "resource_id": "r", "units": 1})
    # a modified client that signs it anyway is rejected by every peer
    seq, lam = volunteer.store.next_local_clocks(volunteer.node_id)
    env = build_envelope(signer=volunteer.identity, event_type="ASSIGNMENT_APPROVED",
                         payload={"assignment_id": "x", "incident_id": "a" * 32, "resource_id": "r", "units": 1, "note": ""},
                         author_seq=seq, logical_clock=lam)
    assert coord.replica.ingest(env.to_dict(), volunteer.node_id) == "rejected:unauthorized"


def test_equivocation_detected(nodes):
    a, b = nodes[1], nodes[0]
    p1 = incident_payload(a.road_graph, title="one")
    p2 = incident_payload(a.road_graph, title="two")
    e1 = build_envelope(signer=a.identity, event_type="INCIDENT_CREATED", payload=p1, author_seq=7, logical_clock=7)
    e2 = build_envelope(signer=a.identity, event_type="INCIDENT_CREATED", payload=p2, author_seq=7, logical_clock=7)
    assert b.replica.ingest(e1.to_dict()) == "new"
    assert b.replica.ingest(e2.to_dict()) == "rejected:equivocation"
    alerts = b.state()["alerts"]
    assert alerts and alerts[0]["kind"] == "equivocation"


def test_revocation_is_deterministic_by_sequence(nodes):
    admin, vol, other = nodes[0], nodes[1], nodes[2]
    before = vol.create(E.INCIDENT_CREATED, incident_payload(vol.road_graph, title="before"))
    rev = admin.replica.revoke_membership(vol.node_id, "device reported stolen", max_valid_seq=before.seq)
    after = vol.create(E.INCIDENT_CREATED, incident_payload(vol.road_graph, title="after"))
    # `other` receives in the "wrong" order: after, revocation, before
    other.replica.ingest(after.to_dict())
    other.replica.ingest(rev.to_dict())
    other.replica.ingest(before.to_dict())
    titles = {i["title"] for i in other.state()["incidents"].values()}
    assert titles == {"before"}
    assert vol.node_id in other.replica.membership.revoked


def test_resource_update_requires_owner(nodes):
    owner, vol = nodes[2], nodes[1]
    from nexus.scenario import grid_loc
    owner.create(E.RESOURCE_ADVERTISEMENT, {"resource_id": "boat-x", "resource_type": "boat", "name": "b", "capacity": 1,
                                            "available": True, "location": grid_loc(owner.road_graph, "n00")})
    for ev in owner.store.events():
        vol.replica.ingest(ev.to_dict())
    vol.update_resource("boat-x", available=False)
    st = vol.state()
    assert st["resources"]["boat-x"]["available"]["value"] is True
    assert any(r["reason"] == "resource_update_not_owner" for r in st["rejected"])


def test_flooding_peer_rate_limited_and_blocked():
    """A malicious enrolled peer streaming garbage is cut off."""
    async def run():
        b = bootstrap_group()
        n0, n1 = make_node(b, 0), make_node(b, 1)
        await n0.start([TcpTransport(n0, "127.0.0.1", 0)])
        await n1.start([TcpTransport(n1, "127.0.0.1", 0)])
        n1.add_static_peer(f"127.0.0.1:{n0.transports[0].port}")
        await wait_until(lambda: n0.sessions)
        s = n1.sessions[n0.node_id]
        await s.link.send({"t": "SYNC_RESPONSE", "events": [{"body": {}, "signature": "x"}] * 50})
        await wait_until(lambda: n1.node_id in n0.blocked_until, 5)
        assert n0.metrics["rejected"] >= 20
        await n0.stop(); await n1.stop()
    asyncio.run(run())


def test_handshake_rejects_outsider_and_wrong_group():
    async def run():
        b = bootstrap_group()
        n0 = make_node(b, 0)
        await n0.start([TcpTransport(n0, "127.0.0.1", 0)])
        b2 = bootstrap_group()  # a different group
        stranger = make_node(b2, 1)
        await stranger.start([TcpTransport(stranger, "127.0.0.1", 0)])
        with pytest.raises((HandshakeError, ConnectionError, asyncio.IncompleteReadError)):
            await stranger.transports[0].connect(f"127.0.0.1:{n0.transports[0].port}")
        assert not n0.sessions
        await n0.stop(); await stranger.stop()
    asyncio.run(run())


def test_encrypted_frames_tamper_evident():
    from cryptography.exceptions import InvalidTag
    from nexus.networking.secure_channel import SecureLink, PeerInfo

    async def run():
        r = asyncio.StreamReader()

        class W:
            buf = b""
            def write(self, d): W.buf += d
            async def drain(self): pass
        k = b"k" * 32
        sender = SecureLink(None, W(), k, k, PeerInfo("p", "q", "g"), True)
        await sender.send({"t": "HEARTBEAT"})
        data = bytearray(W.buf)
        data[-1] ^= 1
        r.feed_data(bytes(data))
        recv = SecureLink(r, None, k, k, PeerInfo("p", "q", "g"), False)
        with pytest.raises(InvalidTag):
            await recv.recv()
    asyncio.run(run())
