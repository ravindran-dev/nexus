"""How one session behaves with a peer that is silent, never reads, or gets many reports at once (as SessionTest.kt)."""
import asyncio
import json

from conftest import incident_payload, wait_until

from nexus.networking import transports as T
from nexus.networking.transports import MemoryNetwork, MemoryTransport
from nexus.protocol.envelope import EventType as E
from nexus.protocol.envelope import build_envelope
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


class SlowPipe(T._Pipe):
    """A link of 5 KB/s in each direction: a write takes as long as its bytes need."""
    waiting = b""

    def write(self, data):
        self.waiting += data

    async def drain(self):
        data, self.waiting = self.waiting, b""
        for k in range(0, len(data), 1024):
            await asyncio.sleep(len(data[k:k + 1024]) / 5_000)
            super().write(data[k:k + 1024])


def test_reports_cross_a_slow_link_with_long_summaries_on_both_sides(monkeypatch):
    """A summary of 19 KB takes longer than the time between two heartbeats. Reports must still get their turn."""
    monkeypatch.setattr(T, "_Pipe", SlowPipe)

    async def run():
        b, net = bootstrap_group([("Laptop", "administrator"), ("Phone", "rescue_volunteer"), ("Third", "rescue_volunteer")]), MemoryNetwork()
        nodes = laptop, phone = [make_node(b, i) for i in (0, 1)]
        for k in range(1, 521):      # every second number is missing, so each one is listed
            env = build_envelope(signer=b.identities[2], event_type=E.INCIDENT_CREATED, author_seq=10**12 + 2 * k, logical_clock=1000 + k,
                                 payload=incident_payload(laptop.road_graph, title=f"Third {k} (SYNTHETIC)"))
            assert [n.replica.ingest(env.to_dict()) for n in nodes] == ["new", "new"]
        assert len(json.dumps(laptop.store.summary(), separators=(",", ":"))) > 19_000
        own = [n.create(E.INCIDENT_CREATED, incident_payload(n.road_graph, title=f"Own {k} (SYNTHETIC)")).event_id for n in nodes for k in range(10)]
        for n in nodes:
            await n.start([MemoryTransport(n, net)])
        laptop.add_static_peer(phone.node_id)
        await wait_until(lambda: all(n.store.has_event(e) for n in nodes for e in own), timeout=90)
        await wait_until(lambda: all(n.store.acked_by(e) for n in nodes for e in own if n.store.get_event(e).origin == n.node_id), timeout=90)
        await asyncio.gather(laptop.stop(), phone.stop())
    asyncio.run(run())
