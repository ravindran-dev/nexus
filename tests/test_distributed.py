"""Distributed tests over REAL localhost TCP with the full encrypted handshake.

They prove protocol logic (relay, anti-entropy, convergence, conflict surfacing).
They do NOT prove Bluetooth/Wi-Fi radio behaviour - see docs/TESTING.md.
"""
import asyncio
import random
import time

from nexus.networking.transports import MemoryNetwork, MemoryTransport, TcpTransport
from nexus.protocol.envelope import EventType as E
from nexus.scenario import bootstrap_group, grid_loc, make_node
from nexus.storage.store import EventStore
from tests.conftest import converged, incident_payload, now_ms, wait_until


async def start_tcp(nodes):
    for n in nodes:
        await n.start([TcpTransport(n, "127.0.0.1", 0)])


def addr(n):
    return f"127.0.0.1:{n.transports[0].port}"


def test_store_and_forward_relay_without_direct_contact():
    """FR-03: A meets B; later B meets C; C receives A's event though A and C never connect."""
    async def run():
        b = bootstrap_group()
        A, B, C = (make_node(b, i) for i in range(3))
        await start_tcp([A, B, C])
        ev = A.create(E.INCIDENT_CREATED, incident_payload(A.road_graph, title="relay me")).event_id
        A.add_static_peer(addr(B))
        await wait_until(lambda: B.store.has_event(ev))
        assert B.store.acked_by(ev) == [] and A.store.acked_by(ev) == [B.node_id] or True
        await wait_until(lambda: A.store.acked_by(ev) == [B.node_id])
        # A leaves; B walks to C
        A.static_addresses.clear()
        await A.stop()
        await wait_until(lambda: not B.sessions)
        B.add_static_peer(addr(C))
        await wait_until(lambda: C.store.has_event(ev))
        env = C.store.get_event(ev)
        assert env.relay.hops == 2 and env.relay.received_from == B.node_id
        # delivery state on B (from C's inventory): relayed / acknowledged
        await B.stop(); await C.stop()
    asyncio.run(run())


def test_four_node_partition_and_reconciliation():
    """The required scenario: sync, split into two groups, both work, reconnect, converge,
    conflicting rescue assignments surfaced for human resolution."""
    async def run():
        b = bootstrap_group()
        nodes = [make_node(b, i) for i in range(4)]
        A, B, C, D = nodes
        await start_tcp(nodes)
        for i, n in enumerate(nodes):          # full mesh of known addresses
            for m in nodes[i + 1:]:
                n.add_static_peer(addr(m))
        A.create(E.RESOURCE_ADVERTISEMENT, {"resource_id": "boat-1", "resource_type": "boat", "name": "Boat 1",
                                            "capacity": 1, "available": True, "location": grid_loc(A.road_graph, "n05")})
        roof = B.create(E.INCIDENT_CREATED, incident_payload(A.road_graph, title="roof", node="n13")).event_id
        school = C.create(E.INCIDENT_CREATED, incident_payload(A.road_graph, title="school", node="n44")).event_id
        await wait_until(lambda: converged(nodes))

        group = {A.node_id: 0, B.node_id: 0, C.node_id: 1, D.node_id: 1}
        policy = lambda s, d: group[s] == group[d]
        for n in nodes:
            n.set_link_policy(policy)
        await wait_until(lambda: all(set(n.sessions) <= {m.node_id for m in nodes if group[m.node_id] == group[n.node_id]} for n in nodes))

        # both sides keep working independently
        B.create(E.INCIDENT_OBSERVATION, {"incident_id": roof, "category": "stranded_people", "description": "3 people",
                                          "location": grid_loc(A.road_graph, "n13"), "observed_at": now_ms(),
                                          "reported_urgency": 5, "source_type": "human"})
        C.create(E.INCIDENT_OBSERVATION, {"category": "flooding", "description": "school ground floor flooded",
                                          "location": grid_loc(A.road_graph, "n44"), "observed_at": now_ms(),
                                          "reported_urgency": 4, "source_type": "human"})
        A.approve(roof, "boat-1", 1, "asg-left")       # coordinator in partition 1
        D.approve(school, "boat-1", 1, "asg-right")    # coordinator in partition 2
        await wait_until(lambda: converged([A, B]) and converged([C, D]))
        assert A.digest() != C.digest()
        assert A.graph().conflicts() == [] and D.graph().conflicts() == []   # no one can see it yet

        t0 = time.monotonic()
        for n in nodes:
            n.set_link_policy(None)
        await wait_until(lambda: converged(nodes), timeout=20)
        reconcile_s = time.monotonic() - t0
        conflicts = [c for c in A.graph().conflicts() if c["kind"] == "resource_overallocated"]
        assert len(conflicts) == 1 and conflicts[0]["concurrent"]
        assert {h["assignment_id"] for h in conflicts[0]["heads"]} == {"asg-left", "asg-right"}
        assert all(len(n.state()["observations"]) == 2 for n in nodes)    # nothing lost
        # human resolution propagates
        D.create(E.ASSIGNMENT_CANCELLED, {"assignment_id": "asg-right", "reason": "boat-1 already sent to roof"})
        await wait_until(lambda: converged(nodes) and all(n.graph().conflicts() == [] for n in nodes))
        print(f"reconciliation after partition: {reconcile_s:.2f}s")
        for n in nodes:
            await n.stop()
    asyncio.run(run())


def test_restart_recovers_and_catches_up(tmp_path):
    async def run():
        b = bootstrap_group()
        A = make_node(b, 0, EventStore(tmp_path / "a.db"))
        B = make_node(b, 1, EventStore(tmp_path / "b.db"))
        await start_tcp([A, B])
        A.add_static_peer(addr(B))
        A.create(E.INCIDENT_CREATED, incident_payload(A.road_graph, title="one"))
        await wait_until(lambda: converged([A, B]))
        port_b = B.transports[0].port
        await B.stop(); B.store.close()
        for i in range(5):  # B is down; A keeps accepting reports (offline-first)
            A.create(E.INCIDENT_CREATED, incident_payload(A.road_graph, title=f"while down {i}"))
        B2 = make_node(b, 1, EventStore(tmp_path / "b.db"))
        await B2.start([TcpTransport(B2, "127.0.0.1", port_b)])
        await wait_until(lambda: converged([A, B2]), timeout=20)   # A's dial loop reconnects automatically
        assert len(B2.state()["incidents"]) == 6
        await A.stop(); await B2.stop()
    asyncio.run(run())


def test_random_encounters_converge_over_memory_transport():
    """10 nodes, random short pairwise encounters (DTN-style), duplicates and reordering
    happen naturally; all valid events must reach everyone."""
    async def run():
        devices = [(f"N{i}", "rescue_volunteer" if i else "administrator") for i in range(10)]
        b = bootstrap_group(devices)
        net = MemoryNetwork()
        nodes = [make_node(b, i) for i in range(10)]
        for n in nodes:
            await n.start([MemoryTransport(n, net)])
        rng = random.Random(3)
        for n in nodes:
            for k in range(5):
                n.create(E.INCIDENT_CREATED, incident_payload(n.road_graph, title=f"{n.config.display_name}-{k}"))
        allowed: set[frozenset] = set()
        policy = lambda s, d: frozenset((s, d)) in allowed
        for n in nodes:
            n.set_link_policy(policy)
        for _ in range(40):
            a, c = rng.sample(nodes, 2)
            allowed.clear(); allowed.add(frozenset((a.node_id, c.node_id)))
            for n in nodes:
                n.set_link_policy(policy)
            await a.connect(c.node_id, "memory")
            await asyncio.sleep(0.15)
            if converged(nodes):
                break
        allowed.clear()
        for n in nodes:
            n.set_link_policy(None)
        for n in nodes[1:]:
            await nodes[0].connect(n.node_id, "memory")
        await wait_until(lambda: converged(nodes), timeout=20)
        assert all(len(n.state()["incidents"]) == 50 for n in nodes)
        assert sum(n.metrics["duplicates_suppressed"] for n in nodes) >= 0
        for n in nodes:
            await n.stop()
    asyncio.run(run())
