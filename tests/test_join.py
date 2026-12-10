"""In-app join flow over real TCP: unenrolled device -> JOIN_REQUEST -> admin approves -> member."""
import asyncio
import uuid

import pytest

from nexus.joincode import JoinCodeError, parse
from nexus.networking.transports import TcpTransport
from nexus.node import NexusNode, NodeConfig
from nexus.protocol.envelope import EventType as E
from nexus.security.identity import Identity
from nexus.security.membership import GroupConfig
from nexus.storage.store import EventStore
from tests.conftest import now_ms, wait_until


def make_pair():
    admin_id = Identity.generate()
    group = GroupConfig(uuid.uuid4().hex[:16], "Test group", admin_id.public_key_hex)
    admin = NexusNode(admin_id, group, EventStore(":memory:"), NodeConfig(display_name="Control room", demo_mode=False))
    phone = NexusNode(Identity.generate(), group, EventStore(":memory:"),
                      NodeConfig(display_name="Pixel phone", platform="android", requested_role="rescue_volunteer"))
    return admin, phone


def report(title="Water entering homes"):
    return {"category": "flooding", "title": title, "description": "", "severity": 4, "people_affected": None, "needs": [],
            "location": {"lat_e7": 129800000, "lon_e7": 802200000, "accuracy_m": 20, "source": "gps", "label": None},
            "observed_at": now_ms(), "evidence_refs": [], "synthetic": False}


def test_join_request_approval_and_first_report():
    async def run():
        admin, phone = make_pair()
        await admin.start([TcpTransport(admin, "127.0.0.1", 0)])
        await phone.start([TcpTransport(phone, "127.0.0.1", 0)])
        admin.create(E.INCIDENT_CREATED, report("existing incident"))
        assert phone.replica.role is None
        with pytest.raises(PermissionError):
            phone.create(E.INCIDENT_CREATED, report())

        phone.add_static_peer(f"127.0.0.1:{admin.transports[0].port}")
        await wait_until(lambda: phone.node_id in admin.join_requests and admin.join_requests[phone.node_id]["display_name"])
        req = admin.join_requests[phone.node_id]
        assert req["requested_role"] == "rescue_volunteer" and req["platform"] == "android"
        assert req["fingerprint"] == phone.identity.fingerprint
        await wait_until(lambda: phone.join_state == "pending")
        await asyncio.sleep(0.5)
        assert phone.store.counts().get("applied", 0) == 0, "nothing may be shared before approval"

        await admin.approve_join(phone.node_id, "rescue_volunteer", "Volunteer Ravi")
        await wait_until(lambda: phone.replica.role == "rescue_volunteer")
        await wait_until(lambda: any(i["title"] == "existing incident" for i in phone.state()["incidents"].values()))

        eid = phone.create(E.INCIDENT_CREATED, report()).event_id
        await wait_until(lambda: eid in admin.state()["incidents"])
        await wait_until(lambda: admin.digest() == phone.digest())
        assert {m["display_name"] for m in admin.state()["members"]} >= {"Volunteer Ravi"}
        await phone.stop(); await admin.stop()
    asyncio.run(run())


def test_rejected_device_is_blocked_and_gets_nothing():
    async def run():
        admin, phone = make_pair()
        await admin.start([TcpTransport(admin, "127.0.0.1", 0)])
        await phone.start([TcpTransport(phone, "127.0.0.1", 0)])
        admin.create(E.INCIDENT_CREATED, report("private"))
        phone.add_static_peer(f"127.0.0.1:{admin.transports[0].port}")
        await wait_until(lambda: phone.node_id in admin.join_requests)
        await admin.reject_join(phone.node_id)
        await wait_until(lambda: phone.join_state == "rejected")
        await asyncio.sleep(1.0)
        assert phone.node_id not in admin.sessions and phone.replica.role is None
        assert phone.store.counts().get("applied", 0) == 0
        await phone.stop(); await admin.stop()
    asyncio.run(run())


def test_non_admin_refuses_unenrolled_devices():
    async def run():
        admin, phone = make_pair()
        other = NexusNode(Identity.generate(), admin.group, EventStore(":memory:"), NodeConfig(display_name="Laptop 2"))
        await other.start([TcpTransport(other, "127.0.0.1", 0)])
        await phone.start([TcpTransport(phone, "127.0.0.1", 0)])
        assert not await phone.connect(f"127.0.0.1:{other.transports[0].port}") or not other.sessions
        await asyncio.sleep(0.3)
        assert not other.sessions and not other.join_requests
        await phone.stop(); await other.stop()
    asyncio.run(run())


def test_join_code_roundtrip():
    admin, _ = make_pair()
    group, addrs = parse(admin.join_code())
    assert group == admin.group
    with pytest.raises(JoinCodeError):
        parse("NEXUS1:not-base64!!")
    with pytest.raises(JoinCodeError):
        parse("hello")
