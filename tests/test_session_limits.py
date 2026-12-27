"""How one session behaves with a peer that is silent, never reads, or gets many reports at once (as SessionTest.kt)."""
import asyncio

from conftest import wait_until

from nexus.networking.transports import MemoryNetwork, MemoryTransport
from nexus.scenario import bootstrap_group, make_node
from nexus.sync import session as S


async def linked_pair():
    b, net = bootstrap_group([("Laptop", "administrator"), ("Phone", "rescue_volunteer")]), MemoryNetwork()
    nodes = [make_node(b, i) for i in (0, 1)]
    for n in nodes:
        n.config.peer_event_rate = n.config.peer_event_burst = 1e9
        await n.start([MemoryTransport(n, net)])
    laptop, phone = nodes
    laptop.add_static_peer(phone.node_id)
    await wait_until(lambda: phone.node_id in laptop.sessions and laptop.node_id in phone.sessions)
    return laptop, phone, laptop.sessions[phone.node_id], phone.sessions[laptop.node_id]


async def never(*_):
    await asyncio.Event().wait()


def test_a_silent_peer_is_dropped_while_writing_to_it_waits(monkeypatch):
    monkeypatch.setattr(S, "HEARTBEAT_S", 0.1)
    monkeypatch.setattr(S, "PEER_TIMEOUT_S", 1.0)

    async def run():
        laptop, phone, mine, theirs = await linked_pair()
        mine.link._writer.drain = never                 # full buffers: from now on every write waits
        theirs.link.send = never
        await wait_until(mine.closed.is_set, timeout=6)
        await asyncio.gather(laptop.stop(), phone.stop())
    asyncio.run(run())
