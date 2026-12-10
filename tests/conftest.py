import asyncio
import time

import pytest

from nexus.scenario import bootstrap_group, make_node


@pytest.fixture
def boot():
    return bootstrap_group()


@pytest.fixture
def nodes(boot):
    return [make_node(boot, i) for i in range(4)]


def now_ms():
    return int(time.time() * 1000)


async def wait_until(pred, timeout=10.0, step=0.05):
    t0 = time.monotonic()
    while time.monotonic() - t0 < timeout:
        if pred():
            return time.monotonic() - t0
        await asyncio.sleep(step)
    raise AssertionError("condition not reached within %.1fs" % timeout)


def converged(nodes):
    counts = {n.store.counts().get("applied", 0) for n in nodes}
    return len(counts) == 1 and len({n.digest() for n in nodes}) == 1


def incident_payload(graph, node="n13", **kw):
    from nexus.scenario import grid_loc
    p = {"category": "flooding", "title": "Test flood", "description": "test (SYNTHETIC)",
         "location": grid_loc(graph, node), "severity": 4, "people_affected": 3,
         "needs": [{"resource_type": "boat", "units": 1}], "observed_at": now_ms(), "evidence_refs": [], "synthetic": True}
    p.update(kw)
    return p
