"""Phase 2A regression tests: the local API refuses DNS rebinding, cross-site requests,
cross-origin and unauthenticated WebSockets, and accidental publication."""
import io

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from nexus.agents.registry import attach
from nexus.gateway.app import create_app

LOCAL = "http://127.0.0.1:8080"
WS_HOST = {"Host": "127.0.0.1:8080"}  # the test client's WebSocket ignores base_url
TOKEN = "t0ken-for-tests-0123456789"
REPORT = {"category": "flooding", "title": "Water rising", "lat": 12.98, "lon": 80.22, "severity": 3}


@pytest.fixture
def api(nodes):
    attach(nodes[0])
    return TestClient(create_app(nodes[0]), base_url=LOCAL), nodes[0]


def test_same_origin_dashboard_and_cli_still_work(api):
    c, n = api
    assert c.get("/api/status").status_code == 200
    assert c.post("/api/reports", json=REPORT, headers={"Origin": LOCAL}).status_code == 200   # dashboard
    assert c.post("/api/reports", json=REPORT).status_code == 200                              # curl / scripts
    assert c.get("/api/status", headers={"Host": "localhost:8080"}).status_code == 200
    assert c.get("/api/status", headers={"Host": "[::1]:8080"}).status_code == 200


@pytest.mark.parametrize("host", ["evil.example", "evil.example:8080", "127.0.0.1.evil.example", "", "192.0.2.10:8080"])
def test_dns_rebinding_host_refused(api, host):
    c, _ = api
    r = c.get("/api/state", headers={"Host": host})
    assert r.status_code == 403 and r.json()["detail"] == "host not allowed"


@pytest.mark.parametrize("origin", ["http://evil.example", "null", "http://127.0.0.1:9999", "https://localhost"])
def test_cross_origin_write_refused(api, origin):
    c, n = api
    before = n.store.counts().get("applied", 0)
    r = c.post("/api/reports", json=REPORT, headers={"Origin": origin})
    assert r.status_code == 403
    assert n.store.counts().get("applied", 0) == before


def test_cross_site_form_post_refused_without_origin(api):
    """Some browsers omit Origin. A plain HTML form can only send simple content types."""
    c, n = api
    before = n.store.counts().get("applied", 0)
    for kw in ({"content": b"category=flooding", "headers": {"Content-Type": "application/x-www-form-urlencoded"}},
               {"content": b"{}", "headers": {"Content-Type": "text/plain"}},
               {"files": {"file": ("x.png", io.BytesIO(b"x"), "image/png")}, "data": {"publish": "true", "lat": "1", "lon": "1"}}):
        path = "/api/vision/detect" if "files" in kw else "/api/reports"
        assert c.post(path, **kw).status_code == 403
    for path in ("/api/members/" + "a" * 32 + "/revoke", "/api/join/" + "a" * 32 + "/reject", "/api/participation"):
        assert c.post(path).status_code == 403  # bodyless admin actions need the client header
    assert n.store.counts().get("applied", 0) == before


def test_cross_origin_websocket_refused(api):
    c, _ = api
    with pytest.raises(WebSocketDisconnect) as exc:
        with c.websocket_connect("/ws", headers={**WS_HOST, "Origin": "http://evil.example"}) as ws:
            ws.receive_json()
    assert exc.value.code == 4403
    with pytest.raises(WebSocketDisconnect) as exc:  # DNS rebinding onto the socket
        with c.websocket_connect("/ws", headers={"Host": "evil.example:8080"}) as ws:
            ws.receive_json()
    assert exc.value.code == 4403
    with c.websocket_connect("/ws", headers={**WS_HOST, "Origin": LOCAL}) as ws:
        assert ws.receive_json()["kind"] == "hello"


def test_token_mode_rest_and_websocket(nodes):
    attach(nodes[0])
    c = TestClient(create_app(nodes[0], token=TOKEN), base_url=LOCAL)
    assert c.get("/api/status").status_code == 401
    assert c.get("/api/status", headers={"Authorization": "Bearer wrong-token-0123456789"}).status_code == 401
    assert c.get("/api/status", headers={"Authorization": f"Bearer {TOKEN}"}).status_code == 200
    # WebSocket: the token goes in the first message, never in the URL
    with pytest.raises(WebSocketDisconnect) as exc:
        with c.websocket_connect(f"/ws?token={TOKEN}", headers=WS_HOST) as ws:
            ws.send_json({"t": "hello"})
            ws.receive_json()
    assert exc.value.code == 4401
    with pytest.raises(WebSocketDisconnect):
        with c.websocket_connect("/ws", headers=WS_HOST) as ws:
            ws.send_json({"t": "auth", "token": "wrong-token-0123456789"})
            ws.receive_json()
    with c.websocket_connect("/ws", headers=WS_HOST) as ws:
        ws.send_json({"t": "auth", "token": TOKEN})
        assert ws.receive_json()["kind"] == "hello"


def test_weak_token_refused(nodes):
    with pytest.raises(ValueError):
        create_app(nodes[0], token="short")


def test_detection_never_published_without_location(api):
    c, n = api
    before = n.store.counts().get("applied", 0)
    r = c.post("/api/vision/detect", files={"file": ("x.png", io.BytesIO(b"x"), "image/png")},
               data={"publish": "true"}, headers={"X-Nexus-Client": "test"})
    assert r.status_code == 422
    assert n.store.counts().get("applied", 0) == before
