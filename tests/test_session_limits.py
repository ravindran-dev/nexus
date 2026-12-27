"""How one session behaves with a peer that is silent, never reads, or gets many reports at once (as SessionTest.kt)."""
import asyncio

from conftest import incident_payload, wait_until

from nexus.networking.transports import MemoryNetwork, MemoryTransport
from nexus.protocol.envelope import EventType as E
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


def test_acknowledgements_for_a_peer_that_never_reads_stay_few():
    async def run():
        laptop, phone, mine, theirs = await linked_pair()
        own = [laptop.create(E.INCIDENT_CREATED, incident_payload(laptop.road_graph, title=f"Own {k} (SYNTHETIC)")).to_dict()
               for k in range(5_600)]
        mine.link._writer.drain = never
        for _ in range(30):
            await theirs.link.send({"t": "SYNC_RESPONSE", "events": own[:1] * 200})
        await wait_until(lambda: mine.events_in >= 6_000, timeout=20)
        assert len(mine._acks) <= 1 and not mine.closed.is_set()
        for k in range(0, len(own), 200):
            await theirs.link.send({"t": "SYNC_RESPONSE", "events": own[k:k + 200]})
        await wait_until(mine.closed.is_set, timeout=20)
        assert len(mine._acks) <= S.ACKS_MAX + 2 * S.BATCH_EVENTS
        await asyncio.gather(laptop.stop(), phone.stop())
    asyncio.run(run())


def test_new_reports_go_most_urgent_first_and_oldest_first():
    async def run():
        laptop, phone, mine, _ = await linked_pair()
        sent, real = [], mine._send_events

        async def note(envs):
            sent.extend(envs)
            await real(envs)
        mine._send_events = note
        made = [laptop.create(E.INCIDENT_CREATED, incident_payload(laptop.road_graph, title=f"{k} (SYNTHETIC)"), priority=p)
                for k, p in enumerate([1, 2, 1, 3, 2, 1, 3])]
        await wait_until(lambda: len(phone.state()["incidents"]) == len(made))
        assert [made.index(e) for e in sent if e in made] == [3, 6, 1, 4, 0, 2, 5]
        await asyncio.gather(laptop.stop(), phone.stop())
    asyncio.run(run())
