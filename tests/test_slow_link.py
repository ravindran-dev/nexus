"""A device with many waiting reports catches up over a slow link that is cut now and then,
with this version and with the version before the byte limit (phase 3)."""
import asyncio
import os
import subprocess
import sys
from pathlib import Path

import pytest
from conftest import incident_payload, wait_until

from nexus.networking.transports import TcpTransport
from nexus.protocol.envelope import EventType as E
from nexus.scenario import bootstrap_group, make_node, save_bootstrap
from nexus.sync import window as W

ROOT = Path(__file__).resolve().parents[1]
BEFORE = "52bf198"      # phase 3 as merged: 200 events or 256 KiB per message, whatever the link
PEOPLE = [("Laptop", "administrator"), ("Phone", "rescue_volunteer")]


# --------------------------------------------------------------------------- the window (as SendWindowTest.kt)
class Clock:
    now = 0.0

    def __call__(self):
        return self.now


def fill(w, ids=iter(range(10**9))):
    out = [f"e{next(ids)}" for _ in range(min(w.room(), w.message_bytes // 1024))]
    for i in out:
        w.sending(i, 1024)
    return out


def test_window_follows_the_speed_of_the_link():
    clock = Clock()
    w = W.SendWindow(clock)
    assert len(fill(w)) == 16 and len(fill(w)) == 16 and w.room() == 0   # two short messages, then wait
    w.acked(list(w.flights))
    for _ in range(12):                       # quick answers: up to the old batch size
        ids = fill(w)
        clock.now += 0.02
        w.acked(ids)
    assert w.message_bytes == 256 * 1024 and w.room() == W.WINDOW
    for _ in range(12):                       # slow answers: down, but never to nothing
        ids = fill(w)
        clock.now += 7
        w.acked(ids)
    assert w.message_bytes == W.MIN_BYTES // 2 and len(fill(w)) == 8


def test_window_offers_events_again_when_no_answer_comes():
    clock = Clock()
    w = W.SendWindow(clock)
    ids = fill(w) + fill(w)
    clock.now = 9
    w.written(ids)                            # writing alone took nine seconds
    clock.now = 18
    assert w.room() == 0
    clock.now = 20
    assert w.room() == W.WINDOW and not w.flights


# --------------------------------------------------------------------------- slow links
class SlowLine:
    """A TCP line of ``rate`` bytes/s in each direction."""

    def __init__(self, rate, target):
        self.rate, self.target, self.writers = rate, target, set()

    async def start(self):
        self.server = await asyncio.start_server(self._accept, "127.0.0.1", 0, limit=4096)
        return f"127.0.0.1:{self.server.sockets[0].getsockname()[1]}"

    async def _accept(self, r, w):
        r2, w2 = await asyncio.open_connection("127.0.0.1", self.target, limit=4096)
        for x in (w, w2):
            x.transport.set_write_buffer_limits(2048)
        self.writers |= {w, w2}
        await asyncio.gather(self._pump(r, w2), self._pump(r2, w))

    async def _pump(self, r, w):
        try:
            while data := await r.read(1024):
                await asyncio.sleep(len(data) / self.rate)
                w.write(data)
                await w.drain()
        except OSError:
            pass
        self.cut()

    def cut(self):
        for w in self.writers:
            w.transport.abort()
        self.writers.clear()


async def catch_up(rate, reports, cuts, count, target, dial):
    """``dial(address)`` connects through the line, ``count()`` is what the receiver holds."""
    line = SlowLine(rate, target)
    dial(await line.start())
    for _ in range(cuts):
        before = count()
        await wait_until(lambda: count() > before + 40, timeout=60)      # what came before is kept
        line.cut()
    await wait_until(lambda: count() >= reports, timeout=200)
    line.server.close()
    line.cut()


def fill_with_reports(node, reports):
    for k in range(reports):
        node.create(E.INCIDENT_CREATED, incident_payload(node.road_graph, title=f"Family {k} on the terrace (SYNTHETIC)"))


def test_waiting_reports_catch_up_over_a_slow_link_that_is_cut_several_times():
    async def one(rate, reports, cuts):
        b = bootstrap_group(PEOPLE)
        laptop, phone = make_node(b, 0), make_node(b, 1)
        fill_with_reports(phone, reports)
        await laptop.start([t := TcpTransport(laptop, host="127.0.0.1", port=0)])
        await phone.start([TcpTransport(phone, host="127.0.0.1", port=0)])
        await catch_up(rate, reports, cuts, lambda: len(laptop.state()["incidents"]), t.port, phone.add_static_peer)
        await asyncio.gather(laptop.stop(), phone.stop())

    async def both():
        await asyncio.gather(one(10_000, 400, 4), one(5_000, 220, 3))
    asyncio.run(both())


# The same device with the unchanged code of phase 3, in its own process: prints its port, takes
# an address to dial on stdin, then prints how many reports it holds.
OLD_NODE = """
import asyncio, json, sys
from pathlib import Path
sys.path.append(sys.argv[1])
import nexus.sync.session as S
from conftest import incident_payload
from nexus.networking.transports import TcpTransport
from nexus.scenario import Bootstrap, make_node
from nexus.security.identity import Identity
from nexus.security.membership import GroupConfig
assert not hasattr(S, "SendWindow"), "this is not the old version"

async def main():
    d, reports = Path(sys.argv[2]), int(sys.argv[3])
    card = json.loads((d / "enrollment.json").read_text())
    group = GroupConfig.from_dict(json.loads((d / "group.json").read_text()))
    n = make_node(Bootstrap(group, [Identity.load(d / "identity.pem")], [card["role"]], ["old"], card["membership_events"]), 0)
    for k in range(reports):
        n.create("INCIDENT_CREATED", incident_payload(n.road_graph, title=f"Family {k} on the terrace (SYNTHETIC)"))
    t = TcpTransport(n, host="127.0.0.1", port=0)
    await n.start([t])
    print(t.port, flush=True)
    async def dial():
        n.add_static_peer((await asyncio.to_thread(sys.stdin.readline)).strip())
    dialling = asyncio.create_task(dial())
    while True:
        await asyncio.sleep(0.2)
        print(len(n.state()["incidents"]), flush=True)
asyncio.run(main())
"""


@pytest.fixture(scope="module")
def phase3(tmp_path_factory):
    d = tmp_path_factory.mktemp("phase3")
    a = subprocess.run(["git", "-C", str(ROOT), "archive", BEFORE, "core"], capture_output=True)
    if a.returncode:
        pytest.skip("the history with phase 3 is not here (shallow clone)")
    subprocess.run(["tar", "-x", "-C", str(d)], input=a.stdout, check=True)
    return d


def test_catches_up_with_the_version_before(phase3, tmp_path):
    """New phone and old laptop, and the other way round, at 10 KB/s."""
    async def pair(name, old_sends, cuts):
        b = bootstrap_group(PEOPLE)
        dirs = save_bootstrap(b, tmp_path / name)
        old_i = 1 if old_sends else 0
        new = make_node(b, 1 - old_i)
        env = {**os.environ, "PYTHONPATH": str(phase3 / "core"), "PYTHONDONTWRITEBYTECODE": "1"}
        old = await asyncio.create_subprocess_exec(
            sys.executable, "-c", OLD_NODE, str(ROOT / "tests"), str(dirs[old_i]), "250" if old_sends else "0",
            env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        held = [0]
        try:
            old_port = int(await asyncio.wait_for(old.stdout.readline(), 30))

            async def watch():
                while row := await old.stdout.readline():
                    held[0] = int(row)
            watching = asyncio.create_task(watch())
            await new.start([t := TcpTransport(new, host="127.0.0.1", port=0)])
            if old_sends:
                await catch_up(10_000, 250, cuts, lambda: len(new.state()["incidents"]), t.port,
                               lambda a: old.stdin.write(a.encode() + b"\n"))
            else:
                fill_with_reports(new, 250)
                await catch_up(10_000, 250, cuts, lambda: held[0], old_port, new.add_static_peer)
            watching.cancel()
        finally:
            old.kill()
            await old.wait()
            await new.stop()

    async def both():
        await asyncio.gather(pair("new-sends", False, 2), pair("old-sends", True, 0))
    asyncio.run(both())
