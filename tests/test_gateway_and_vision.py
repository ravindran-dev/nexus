import base64
import io
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "models" / "inference"))
from make_test_model import build  # noqa: E402

from nexus.agents.registry import attach
from nexus.gateway.app import create_app
from nexus.intelligence.perception import OnnxDetector, detection_to_observation
from nexus.scenario import ScenarioRunner, grid_loc
from tests.conftest import now_ms


def png(brightness: int) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (128, 96), (brightness,) * 3).save(buf, "PNG")
    return buf.getvalue()


@pytest.fixture
def detector(tmp_path):
    return OnnxDetector(build(str(tmp_path / "det.onnx")), threshold=0.55)


def test_detector_unavailable_falls_back(tmp_path):
    d = OnnxDetector(None)
    assert not d.available and "NEXUS_MODEL" in d.reason
    d2 = OnnxDetector(tmp_path / "missing.onnx")
    assert not d2.available and "not found" in d2.reason
    with pytest.raises(RuntimeError):
        d.detect(png(10))


def test_detector_pipeline_nms_scaling_and_metadata(detector):
    assert detector.available and detector.classes == ["person"] and detector.model_version == "0.0.1-test"
    bright = detector.detect(png(250))
    dark = detector.detect(png(5))
    assert dark.detections == []
    # boxes 0 and 1 overlap heavily -> NMS keeps one; box 2 has low weight
    assert len(bright.detections) == 1
    d = bright.detections[0]
    assert d.cls == "person" and 0.55 < d.confidence < 1
    assert d.box[2] <= 128 and d.box[3] <= 96   # rescaled to original image size
    obs = detection_to_observation(bright, grid_loc(__import__("nexus.scenario", fromlist=["x"]).load_test_grid(), "n13"))
    assert obs["source_type"] == "model" and obs["detection"]["confidence_permille"] == round(d.confidence * 1000)
    assert obs["evidence_ref"].startswith("sha256:") and "image" not in obs   # metadata only
    assert detector.info()["p50_ms"] is not None


@pytest.fixture
def client(nodes, detector):
    n = nodes[0]
    n.detector = detector
    attach(n)
    ScenarioRunner(nodes, n.road_graph, now_ms()).resources()
    for m in nodes[1:]:
        for e in m.store.events():
            n.replica.ingest(e.to_dict())
    return TestClient(create_app(n), base_url="http://127.0.0.1:8080"), n


def test_api_report_flow(client):
    c, n = client
    r = c.post("/api/reports", json={"category": "stranded_people", "title": "Family on roof", "lat": 12.9776, "lon": 80.2226,
                                     "severity": 5, "needs": [{"resource_type": "boat", "units": 1}]})
    assert r.status_code == 200, r.text
    iid = r.json()["event_id"]
    inc = c.get(f"/api/incidents/{iid}").json()
    assert inc["incident"]["title"] == "Family on roof" and inc["assessment"]["label"] == "unverified"
    rec = c.get("/api/recommendations").json()
    top = next(x for x in rec["recommendations"] if x["incident_id"] == iid)
    assert top["resource_type"] == "boat" and top["rationale"]
    ok = c.post("/api/assignments/approve", json={"incident_id": iid, "resource_id": top["resource_id"], "units": 1})
    assert ok.status_code == 200
    assert c.get("/api/overview").json()["unassigned"] == 0
    assert c.get("/api/map").json()["graph"]["segments"]
    assert c.get("/api/export").json()["events"][0]["payload"].get("title") in (None, "[redacted]")


def test_api_validation_and_permissions(client, nodes):
    c, n = client
    assert c.post("/api/reports", json={"category": "nope", "title": "x", "lat": 1, "lon": 1, "severity": 3}).status_code == 422
    assert c.post("/api/reports", json={"category": "flooding", "title": "x", "lat": 100, "lon": 1, "severity": 3}).status_code == 422
    # a volunteer node's API cannot approve
    vol = nodes[1]
    attach(vol)
    cv = TestClient(create_app(vol), base_url="http://127.0.0.1:8080")
    r = cv.post("/api/assignments/approve", json={"incident_id": "a" * 32, "resource_id": "boat-1"})
    assert r.status_code == 403


def test_api_token(nodes):
    attach(nodes[0])
    c = TestClient(create_app(nodes[0], token="s3cret-token-0123456789"), base_url="http://127.0.0.1:8080")
    assert c.get("/api/status").status_code == 401
    assert c.get("/api/status", headers={"Authorization": "Bearer s3cret-token-0123456789"}).status_code == 200


def test_api_vision_publishes_observation(client):
    c, n = client
    r = c.post("/api/vision/detect", files={"file": ("x.png", png(250), "image/png")},
               data={"lat": "12.98", "lon": "80.22", "publish": "true"}, headers={"X-Nexus-Client": "test"})
    assert r.status_code == 200, r.text
    eid = r.json()["published_event_id"]
    assert eid and n.state()["observations"][eid]["source_type"] == "model"


def test_agents_describe_contracts(client):
    c, n = client
    agents = c.get("/api/agents").json()["agents"]
    names = {a["name"] for a in agents}
    assert names == {"perception", "incident", "verification", "resource", "routing", "coordination", "synchronization"}
    for a in agents:
        assert a["version"] and a["actions"] and all("input_schema" in x for x in a["actions"])
    r = c.post("/api/agents/routing/route", json={"from_lat": 12.975, "from_lon": 80.215, "to_lat": 12.9875, "to_lon": 80.2325})
    assert r.status_code == 200 and r.json()["found"]
