"""Phase 2.1: flow control keeps a burst close to the minimum number of transfers, and
lost or unacknowledged events are still recovered."""
import asyncio

from nexus.networking.transports import MemoryNetwork, MemoryTransport
from nexus.protocol.envelope import EventType as E
from nexus.scenario import bootstrap_group, make_node
from nexus.security.ratelimit import TokenBucket
from nexus.sync import session as S
from tests.conftest import converged, incident_payload, wait_until


async def chain(n):
    b = bootstrap_group([(f"N{i}", "administrator" if i == 0 else "rescue_volunteer") for i in range(n)])
    net = MemoryNetwork()
    nodes = [make_node(b, i) for i in range(n)]
    for x in nodes:
        await x.start([MemoryTransport(x, net)])
    for x, y in zip(nodes, nodes[1:]):
        x.add_static_peer(y.node_id)
    await wait_until(lambda: all(len(x.sessions) >= (1 if k in (0, n - 1) else 2) for k, x in enumerate(nodes)), 10)
    return nodes


def test_burst_is_sent_almost_exactly_once_per_link():
    """1 200 events through 4 nodes: 3 600 transfers are necessary. Before flow control the
    same burst produced several times that; allow at most 5% redundancy now."""
    async def run():
        nodes = await chain(4)
        base = sum(x.metrics["events_received"] for x in nodes)
        g = nodes[0].road_graph
        for k in range(1200):
            nodes[0].create(E.INCIDENT_CREATED, incident_payload(g, title=f"b{k}"))
            if k % 200 == 0:
                await asyncio.sleep(0)
        await wait_until(lambda: converged(nodes), timeout=60)
        received = sum(x.metrics["events_received"] for x in nodes) - base
        assert received <= 3600 * 1.05, received
        assert all(len(s._inflight) <= S.WINDOW for x in nodes for s in x.sessions.values())
        for x in nodes:
            await x.stop()
    asyncio.run(run())


def test_events_lost_in_flight_are_sent_again(monkeypatch):
    """Frames dropped on the wire are never acknowledged: after the in-flight timeout
    they become eligible again, and anti-entropy delivers them."""
    monkeypatch.setattr(S, "INFLIGHT_TTL_S", 0.5)
    async def run():
        nodes = await chain(2)
        a, b = nodes
        drop = {"on": True}
        real = a.link_policy

        def lossy(src, dst):
            return not (drop["on"] and src == a.node_id and dst == b.node_id)
        a.link_policy = lossy          # A's frames to B vanish; the link stays up
        g = a.road_graph
        for k in range(50):
            a.create(E.INCIDENT_CREATED, incident_payload(g, title=f"lost{k}"))
        await asyncio.sleep(1.0)
        assert b.store.counts().get("applied", 0) < a.store.counts().get("applied", 0)
        drop["on"] = False
        a.link_policy = real
        await wait_until(lambda: converged(nodes), timeout=20)
        for x in nodes:
            await x.stop()
    asyncio.run(run())


def test_rate_limit_delays_instead_of_dropping():
    t = [0.0]
    tb = TokenBucket(rate_per_s=10, burst=2, clock=lambda: t[0])
    assert tb.allow() and tb.allow() and not tb.allow()
    assert abs(tb.wait_s() - 0.1) < 1e-9
    t[0] += 0.1
    assert tb.wait_s() == 0.0 and tb.allow()
