"""Phase 3: multi-hop A-B-C-D where A and D never have a direct link.

SIMULATION. Every node runs the full stack (Ed25519 identities, authenticated encrypted
links, SQLite, sync sessions) in one process over the in-memory transport. It checks the
protocol's forwarding logic, not radios: range, loss, interference, battery and Android
background limits are NOT exercised here (docs/MESH_NETWORK_TEST_REPORT.md).

What A can honestly know: an acknowledgement comes only from a direct neighbour, so A learns
"B holds it" (peer_acknowledged) and, from inventories it later hears, "known to be held by".
Nothing here lets A claim that D received a report unless D's own inventory says so.
"""

import asyncio

from nexus.networking.transports import MemoryNetwork, MemoryTransport
from nexus.protocol.envelope import EventType as E
from nexus.scenario import bootstrap_group, make_node
from nexus.security.identity import Identity
from nexus.storage.store import EventStore
from tests.conftest import converged, incident_payload, wait_until

DEVICES = [
    ("A", "administrator"),
    ("B", "rescue_volunteer"),
    ("C", "rescue_volunteer"),
    ("D", "incident_coordinator"),
]


async def abcd(stores=None, edges=(("A", "B"), ("B", "C"), ("C", "D"))):
    b = bootstrap_group(DEVICES)
    net = MemoryNetwork()
    nodes = {
        name: make_node(b, i, (stores or {}).get(name))
        for i, (name, _) in enumerate(DEVICES)
    }
    for n in nodes.values():
        await n.start([MemoryTransport(n, net)])
    for x, y in edges:
        nodes[x].add_static_peer(nodes[y].node_id)
    return b, net, nodes


def neighbours(nodes, name):
    return {p for p in nodes[name].sessions}


async def stop_all(nodes):
    for n in nodes.values():
        await n.stop()


def report(node, title):
    return node.create(
        E.INCIDENT_CREATED, incident_payload(node.road_graph, title=title)
    ).event_id


def test_report_crosses_three_hops_without_a_direct_link():
    async def run():
        _, _, N = await abcd()
        A, B, C, D = (N[k] for k in "ABCD")
        ev = report(A, "rooftop (SYNTHETIC)")
        await wait_until(lambda: D.store.has_event(ev), timeout=15)
        assert D.node_id not in neighbours(N, "A") and A.node_id not in neighbours(
            N, "D"
        )
        env = D.store.get_event(ev)
        assert env.relay.hops == 3 and env.relay.received_from == C.node_id
        # A's own view: only its neighbour acknowledges; D never acks A directly.
        await wait_until(lambda: B.node_id in A.store.acked_by(ev))
        assert D.node_id not in A.store.acked_by(ev)
        assert A.store.delivery_states(A.node_id)[ev]["state"] == "peer_acknowledged"
        await stop_all(N)

    asyncio.run(run())


def test_relay_crash_keeps_the_report_and_forwards_it_after_restart(tmp_path):
    """C receives the report, crashes before it can forward, restarts from disk and then
    delivers to D: store-and-forward survives a relay crash."""

    async def run():
        b, net, N = await abcd(stores={"C": EventStore(tmp_path / "c.db")})
        A, C, D = N["A"], N["C"], N["D"]
        D.set_link_policy(lambda src, dst: False)  # D out of range of everyone
        C.set_link_policy(lambda src, dst: dst != D.node_id)
        ev = report(A, "injured person (SYNTHETIC)")
        await wait_until(lambda: C.store.has_event(ev), timeout=15)
        await C.stop()  # crash before forwarding
        C.store.close()
        await asyncio.sleep(1.0)
        assert not D.store.has_event(ev)
        C2 = make_node(b, 2, EventStore(tmp_path / "c.db"))  # same identity, same disk
        assert C2.store.has_event(ev)
        await C2.start([MemoryTransport(C2, net)])
        D.set_link_policy(None)
        C2.add_static_peer(D.node_id)
        await wait_until(lambda: D.store.has_event(ev), timeout=15)
        assert D.store.get_event(ev).relay.received_from == C2.node_id
        await C2.stop()
        N["C"] = C2
        await stop_all({k: v for k, v in N.items() if k != "C"})

    asyncio.run(run())


def test_disconnected_groups_do_not_claim_delivery_then_merge():
    async def run():
        _, _, N = await abcd()
        A, B, C, D = (N[k] for k in "ABCD")
        left = {A.node_id, B.node_id}
        for n in N.values():
            n.set_link_policy(lambda s, d: (s in left) == (d in left))
        ev = report(A, "school shelter needs water (SYNTHETIC)")
        ev_d = report(D, "road blocked (SYNTHETIC)")
        await wait_until(lambda: B.store.has_event(ev) and C.store.has_event(ev_d))
        await asyncio.sleep(1.5)
        assert not C.store.has_event(ev) and not D.store.has_event(
            ev
        )  # no path: not delivered
        st = A.store.delivery_states(A.node_id)[ev]
        assert (
            st["state"] == "peer_acknowledged"
            and C.node_id not in st["known_held_by"]
            and D.node_id not in st["known_held_by"]
        )
        for n in N.values():
            n.set_link_policy(None)  # the groups meet
        await wait_until(
            lambda: D.store.has_event(ev) and A.store.has_event(ev_d), timeout=20
        )
        await wait_until(lambda: converged(list(N.values())), timeout=20)
        await stop_all(N)

    asyncio.run(run())


def test_loops_store_each_report_once_and_traffic_stops():
    """Ring A-B-C-D-A plus the chord A-C: every report is stored once per device, extra
    copies are suppressed, and nothing keeps circulating after convergence."""

    async def run():
        ring = (("A", "B"), ("B", "C"), ("C", "D"), ("D", "A"), ("A", "C"))
        _, _, N = await abcd(edges=ring)
        nodes = list(N.values())
        await wait_until(lambda: all(len(n.sessions) >= 2 for n in nodes), timeout=15)
        ids = [report(nodes[i % 4], f"loop {i} (SYNTHETIC)") for i in range(20)]
        await wait_until(
            lambda: all(n.store.has_event(e) for n in nodes for e in ids), timeout=20
        )
        await wait_until(lambda: converged(nodes), timeout=20)
        for n in nodes:  # one row per event
            assert (
                n.store._db.execute(
                    "SELECT COUNT(*) FROM events WHERE event_id IN (%s)"
                    % ",".join("?" * 20),
                    ids,
                ).fetchone()[0]
                == 20
            )
        sent = lambda: sum(
            n.metrics["events_sent_push"] + n.metrics["events_sent_pull"] for n in nodes
        )  # noqa: E731
        await asyncio.sleep(1.0)
        before = sent()
        await asyncio.sleep(4.0)  # > a heartbeat round
        assert sent() == before, "events keep circulating in the loop"
        received = sum(n.metrics["events_received"] for n in nodes)
        assert (
            received - sum(n.metrics["duplicates_suppressed"] for n in nodes)
            <= 20 * 3 + 40
        )
        await stop_all(N)

    asyncio.run(run())


def test_hop_limit_stops_a_report_inside_abcd():
    async def run():
        _, _, N = await abcd()
        A, B, C, D = (N[k] for k in "ABCD")
        ev = A.replica.create(
            E.INCIDENT_CREATED,
            incident_payload(A.road_graph, title="short reach (SYNTHETIC)"),
            hop_limit=2,
        ).event_id
        await wait_until(lambda: C.store.has_event(ev), timeout=15)
        await asyncio.sleep(3.0)
        assert not D.store.has_event(ev)  # 2 hops: A->B->C, never C->D
        await stop_all(N)

    asyncio.run(run())


def test_unenrolled_device_cannot_join_mid_chain_or_inject():
    async def run():
        b, net, N = await abcd()
        A, C, D = N["A"], N["C"], N["D"]
        outsider = Identity.generate()
        from nexus.node import NexusNode, NodeConfig

        E_ = NexusNode(
            outsider,
            b.group,
            EventStore(":memory:"),
            NodeConfig(display_name="outsider"),
            None,
        )
        await E_.start([MemoryTransport(E_, net)])
        E_.add_static_peer(C.node_id)
        await asyncio.sleep(2.0)
        assert E_.node_id not in C.sessions and not E_.sessions  # handshake refused
        # The outsider cannot even author through its own replica...
        try:
            E_.replica.create(
                E.INCIDENT_CREATED,
                incident_payload(A.road_graph, title="fake (SYNTHETIC)"),
            )
            raise AssertionError("unenrolled device created an event")
        except PermissionError:
            pass
        # ...and an event it signs by hand, handed to C some other way, is never applied or relayed.
        from nexus.protocol.envelope import build_envelope

        forged = build_envelope(
            signer=outsider,
            event_type=E.INCIDENT_CREATED.value,
            payload=incident_payload(A.road_graph, title="fake (SYNTHETIC)"),
            author_seq=1,
            logical_clock=1,
        )
        res = C.replica.ingest(forged.to_dict(), "unknown")
        assert res.startswith("rejected") or res == "pending", res
        await asyncio.sleep(1.5)
        assert forged.event_id not in C.graph().incidents
        assert not D.store.has_event(forged.event_id)
        await E_.stop()
        await stop_all(N)

    asyncio.run(run())
