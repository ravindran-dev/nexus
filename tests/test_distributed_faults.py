"""Phase 2B: distributed behaviour at several sizes and under injected faults.

Every node runs the full stack (Ed25519 identities, X25519 + ChaCha20-Poly1305 links,
SQLite, sync sessions) over the in-memory transport. Randomness comes from fixed seeds.
This is localhost simulation: it says nothing about radio range, loss or battery.
"""
import asyncio
import random

import pytest

from nexus.networking.transports import MemoryNetwork, MemoryTransport
from nexus.protocol.envelope import EventType as E
from nexus.scenario import bootstrap_group, make_node
from tests.conftest import converged, incident_payload, wait_until


def devices(n):
    return [(f"N{i:02d}", "administrator" if i == 0 else "rescue_volunteer") for i in range(n)]


async def mesh(n, seed=0):
    b = bootstrap_group(devices(n))
    net = MemoryNetwork()
    nodes = [make_node(b, i) for i in range(n)]
    for node in nodes:
        await node.start([MemoryTransport(node, net)])
    return b, nodes


async def stop(nodes):
    for n in nodes:
        await n.stop()


def link_chain(nodes):
    for a, c in zip(nodes, nodes[1:]):
        a.add_static_peer(c.node_id)


def test_hop_limit_bounds_relay_in_a_16_node_chain():
    """Reports carry hop_limit=8 by default: in a 16-device chain where only neighbours ever
    meet, a report reaches the 8 devices after its author and no further. This is the
    designed bound on flooding cost, and a real limit on how far a report can be carried
    hand to hand (see docs/KNOWN_LIMITATIONS.md)."""
    async def run():
        _, nodes = await mesh(16)
        link_chain(nodes)
        ev = nodes[0].create(E.INCIDENT_CREATED, incident_payload(nodes[0].road_graph, title="from head")).event_id
        await wait_until(lambda: nodes[8].store.has_event(ev), timeout=20)
        await asyncio.sleep(8)                         # >2 heartbeat rounds: nothing more moves
        assert [x.store.has_event(ev) for x in nodes] == [True] * 9 + [False] * 7
        assert nodes[8].store.get_event(ev).relay.hops == 8
        # membership certificates use hop_limit=16, so every device can still verify authors
        assert all(len(x.replica.membership.certs) == 16 for x in nodes)
        await stop(nodes)
    asyncio.run(run())


@pytest.mark.parametrize("n", [2, 4, 8])
def test_chain_multi_hop_delivery(n):
    """Only neighbours ever connect; reports from both ends reach every node."""
    async def run():
        _, nodes = await mesh(n)
        link_chain(nodes)
        first = nodes[0].create(E.INCIDENT_CREATED, incident_payload(nodes[0].road_graph, title="from head")).event_id
        last = nodes[-1].create(E.INCIDENT_CREATED, incident_payload(nodes[-1].road_graph, title="from tail")).event_id
        await wait_until(lambda: converged(nodes), timeout=10 + 3 * n)
        assert all(n_.store.has_event(first) and n_.store.has_event(last) for n_ in nodes)
        assert nodes[-1].store.get_event(first).relay.hops == n - 1
        await stop(nodes)
    asyncio.run(run())


def test_32_nodes_sparse_random_topology():
    """32 nodes, each dialling 2 seeded-random others (diameter > 1), 3 reports each."""
    async def run():
        _, nodes = await mesh(32)
        rng = random.Random(32)
        for i, node in enumerate(nodes):
            node.add_static_peer(nodes[(i + 1) % 32].node_id)          # ring keeps it connected
            node.add_static_peer(rng.choice(nodes).node_id)
        for node in nodes:
            for k in range(3):
                node.create(E.INCIDENT_CREATED, incident_payload(node.road_graph, title=f"{node.config.display_name}-{k}"))
        await wait_until(lambda: converged(nodes), timeout=90)
        assert all(len(x.state()["incidents"]) == 96 for x in nodes)
        await stop(nodes)
    asyncio.run(run())


def test_eight_node_partition_heal_with_concurrent_conflict():
    """Seeded split into two groups; both sides keep working and update the same field;
    after healing all replicas hold the same state and the conflict is preserved."""
    async def run():
        b, nodes = await mesh(8)
        for i, x in enumerate(nodes):
            for y in nodes[i + 1:]:
                x.add_static_peer(y.node_id)
        coord = b.identities  # noqa: F841 - all volunteers may update status fields they are allowed to
        inc = nodes[1].create(E.INCIDENT_CREATED, incident_payload(nodes[1].road_graph)).event_id
        await wait_until(lambda: converged(nodes))
        rng = random.Random(8)
        side = {x.node_id: rng.random() < 0.5 for x in nodes}
        side[nodes[1].node_id], side[nodes[2].node_id] = True, False
        policy = lambda s, d: side[s] == side[d]
        for x in nodes:
            x.set_link_policy(policy)
        nodes[1].update_incident(inc, severity=5, note="left side")
        nodes[2].update_incident(inc, severity=2, note="right side")
        for k, x in enumerate(nodes):
            x.create(E.INCIDENT_CREATED, incident_payload(x.road_graph, title=f"during split {k}"))
        await asyncio.sleep(1.0)
        assert len({x.digest() for x in nodes}) > 1                      # really partitioned
        for x in nodes:
            x.set_link_policy(None)
        await wait_until(lambda: converged(nodes), timeout=30)
        sev = nodes[0].state()["incidents"][inc]["severity"]
        assert sev["conflicted"] and sorted(sev["values"]) == [2, 5]        # never silently overwritten
        await stop(nodes)
    asyncio.run(run())


def test_interrupted_sync_resumes():
    """The link drops in the middle of a large transfer; nothing is lost after reconnecting."""
    async def run():
        _, (a, c) = await mesh(2)
        for k in range(800):
            a.create(E.INCIDENT_CREATED, incident_payload(a.road_graph, title=f"backlog {k}"))
        a.add_static_peer(c.node_id)
        await wait_until(lambda: c.store.counts().get("applied", 0) > 100, timeout=20)
        cut = c.store.counts().get("applied", 0)
        a.set_link_policy(lambda s, d: False)
        c.set_link_policy(lambda s, d: False)
        await wait_until(lambda: not a.sessions and not c.sessions)
        assert cut < a.store.counts()["applied"]                    # really interrupted
        a.set_link_policy(None)
        c.set_link_policy(None)
        await wait_until(lambda: converged([a, c]), timeout=30)
        await stop([a, c])
    asyncio.run(run())


def test_bounded_push_queue_overflow_is_repaired_by_anti_entropy():
    """A slow peer whose push queue overflows loses pushes, never events: the periodic
    inventory exchange re-sends what is missing."""
    async def run():
        _, (a, c) = await mesh(2)
        a.add_static_peer(c.node_id)
        await wait_until(lambda: c.node_id in a.sessions and converged([a, c]))
        s = a.sessions[c.node_id]
        s._push_q = asyncio.Queue(maxsize=20)        # a tiny bound to force overflow
        gate = asyncio.Event()
        real_send = s._send_events

        async def slow(envs):
            await gate.wait()                          # the peer stops reading
            await real_send(envs)
        s._send_events = slow
        for k in range(150):
            a.create(E.INCIDENT_CREATED, incident_payload(a.road_graph, title=f"burst {k}"))
        assert s._push_q.qsize() <= 20                 # bounded: excess pushes dropped, no exception
        gate.set()
        await wait_until(lambda: converged([a, c]), timeout=30)
        assert len(c.state()["incidents"]) == 150
        await stop([a, c])
    asyncio.run(run())


def test_delayed_membership_certificate_releases_pending_events():
    """A report from a newly enrolled device arrives before its certificate."""
    _, nodes = asyncio.run(_offline_nodes(3))
    admin, b, c = nodes
    from nexus.security.identity import Identity
    newcomer = Identity.generate()
    grant = admin.replica.grant_membership(newcomer.public_key_hex, "civilian_reporter", "New phone")
    from nexus.protocol.envelope import build_envelope
    ev = build_envelope(signer=newcomer, event_type=E.INCIDENT_CREATED, payload=incident_payload(b.road_graph),
                        author_seq=1, logical_clock=grant.lamport + 1)
    assert c.replica.ingest(ev.to_dict()) == "pending"
    assert c.state()["incidents"] == {}
    assert c.replica.ingest(grant.to_dict()) == "new"
    assert ev.event_id in c.state()["incidents"]


async def _offline_nodes(n):
    b = bootstrap_group(devices(n))
    return b, [make_node(b, i) for i in range(n)]
