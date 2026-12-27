"""Phase 2.1 retest of the local dashboard API: cases not covered by test_gateway_security.py,
plus checks that legitimate browser and command-line clients still work."""
import io
import logging
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from nexus.agents.registry import attach
from nexus.gateway.app import create_app
from nexus.intelligence.perception import OnnxDetector
from nexus.node import NexusNode, NodeConfig
from nexus.scenario import bootstrap_group, load_test_grid
from nexus.storage.store import EventStore

LOCAL = "http://127.0.0.1:8080"
TOKEN = "t0ken-for-tests-0123456789"
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64


def client(node, **kw):
    attach(node)
    return TestClient(create_app(node, **kw), base_url=LOCAL)


def test_cross_site_multipart_upload_refused(nodes):
    """A cross-site <form enctype=multipart/form-data> is a 'simple' request: no preflight.
    Without the client header it must be refused before the handler runs."""
    c = client(nodes[0])
    before = nodes[0].store.counts().get("applied", 0)
    r = c.post("/api/vision/detect", files={"file": ("x.png", io.BytesIO(PNG), "image/png")},
               data={"publish": "true", "lat": "12.98", "lon": "80.22"})
    assert r.status_code == 403
    r = c.post("/api/vision/detect", files={"file": ("x.png", io.BytesIO(PNG), "image/png")},
               data={"publish": "true", "lat": "12.98", "lon": "80.22"},
               headers={"X-Nexus-Client": "x", "Origin": "http://evil.example"})
    assert r.status_code == 403
    assert nodes[0].store.counts().get("applied", 0) == before


@pytest.mark.parametrize("method,path,body", [
    ("post", "/api/join/abc/approve", {"role": "rescue_volunteer", "display_name": "x"}),
    ("post", "/api/join/abc/reject", None),
    ("post", "/api/join/accepting?accept=true", None),
    ("post", "/api/members/abc/revoke", {"reason": "x"}),
])
def test_membership_admin_refused_on_non_admin_device(nodes, method, path, body):
    c = client(nodes[1])                                   # a rescue volunteer's device
    r = c.post(path, json=body if body is not None else {})
    assert r.status_code == 403


def test_renewal_refused_on_non_admin_device(nodes):
    c = client(nodes[1])
    r = c.post(f"/api/members/{nodes[2].node_id}/renew", json={})
    assert r.status_code == 403


def test_observer_cannot_publish_detections(tmp_path):
    """An observer device may not create observations, so a published detection is refused
    with 403 (it was an unhandled 500 before Phase 2.1). A working detector is installed so
    the refusal is about the role, not a missing model."""
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "models" / "inference"))
    from make_test_model import build
    b = bootstrap_group([("Admin", "administrator"), ("Watcher", "observer")])
    obs = NexusNode(b.identities[1], b.group, EventStore(":memory:"), NodeConfig(display_name="Watcher"), load_test_grid())
    for ev in b.membership_events:
        obs.replica.ingest(ev, "enrollment")
    obs.detector = OnnxDetector(build(str(tmp_path / "det.onnx")), threshold=0.55)
    c = client(obs)
    before = obs.store.counts().get("applied", 0)
    r = c.post("/api/vision/detect", files={"file": ("x.png", io.BytesIO(PNG), "image/png")},
               data={"publish": "true", "lat": "12.98", "lon": "80.22"}, headers={"X-Nexus-Client": "test"})
    assert r.status_code == 403, r.text
    assert obs.store.counts().get("applied", 0) == before
    assert c.post("/api/reports", json={"category": "flooding", "title": "x", "lat": 12.98, "lon": 80.22,
                                        "severity": 2}).status_code == 403


def test_token_is_never_accepted_from_the_url(nodes):
    c = client(nodes[0], token=TOKEN)
    assert c.get(f"/api/status?token={TOKEN}").status_code == 401
    assert c.get(f"/api/status?access_token={TOKEN}").status_code == 401
    assert c.get("/api/status", headers={"Authorization": f"Bearer {TOKEN}"}).status_code == 200


@pytest.mark.parametrize("value", ["", "Bearer", "Bearer ", f"bearer {TOKEN}", f"Basic {TOKEN}", f"Bearer {TOKEN} ",
                                   f"Bearer {TOKEN}x"])
def test_malformed_tokens_rejected(nodes, value):
    c = client(nodes[0], token=TOKEN)
    assert c.get("/api/state", headers={"Authorization": value}).status_code == 401


def test_token_does_not_reach_logs_or_responses(nodes, caplog):
    c = client(nodes[0], token=TOKEN)
    h = {"Authorization": f"Bearer {TOKEN}"}
    with caplog.at_level(logging.DEBUG):
        c.get("/api/status", headers=h)
        c.post("/api/reports", json={"category": "flooding", "title": "x", "lat": 12.98, "lon": 80.22, "severity": 2}, headers=h)
        c.get("/api/status", headers={"Authorization": "Bearer wrong-token-0123456789"})
        bodies = [c.get(p, headers=h).text for p in ("/api/status", "/api/security", "/api/sync", "/api/export")]
    assert TOKEN not in caplog.text
    assert all(TOKEN not in b for b in bodies)
    assert TOKEN not in str(nodes[0].store.audit_log(500))


def test_fault_injection_refused_outside_demo_mode(nodes):
    nodes[0].config.demo_mode = False
    try:
        r = client(nodes[0]).post("/api/demo/partition", json={"isolate": [nodes[1].node_id]})
        assert r.status_code == 403 and nodes[0].link_policy is None
    finally:
        nodes[0].config.demo_mode = True


def test_legitimate_clients_unaffected(nodes):
    """Dashboard (same origin, JSON, client header), CLI/curl (JSON, no Origin) and a remote
    client with a token over an allowed host all keep working."""
    c = client(nodes[0])
    report = {"category": "flooding", "title": "Water rising", "lat": 12.98, "lon": 80.22, "severity": 3}
    assert c.post("/api/reports", json=report, headers={"Origin": LOCAL, "X-Nexus-Client": "dashboard"}).status_code == 200
    assert c.post("/api/reports", json=report).status_code == 200
    assert c.post("/api/vision/detect", files={"file": ("x.png", io.BytesIO(PNG), "image/png")},
                  headers={"X-Nexus-Client": "dashboard", "Origin": LOCAL}).status_code in (200, 422, 503)
    remote = TestClient(create_app(nodes[0], token=TOKEN, allowed_hosts={"nexus-laptop.local"}),
                        base_url="http://nexus-laptop.local:8080")
    assert remote.get("/api/status", headers={"Authorization": f"Bearer {TOKEN}"}).status_code == 200
