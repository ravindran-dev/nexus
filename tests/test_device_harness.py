"""Phase 3: the physical-device harness parses real adb output formats, reads the app's log
format, and refuses to record a physical result when no device took part."""

import importlib.util
import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location(
    "device_harness",
    Path(__file__).resolve().parents[1] / "scripts" / "device_harness.py",
)
H = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = H  # dataclasses look the module up while the class is created
spec.loader.exec_module(H)

ADB_DEVICES = """List of devices attached
R58M12ABCDE            device usb:1-1 product:a52qnsxx model:SM_A525F device:a52q transport_id:3
emulator-5554          offline transport_id:1
0123456789             unauthorized usb:1-2 transport_id:4

"""

BATTERY = """Current Battery Service state:
  AC powered: false
  USB powered: true
  Wireless powered: false
  status: 2
  health: 2
  present: true
  level: 87
  scale: 100
  voltage: 4213
  temperature: 312
  technology: Li-ion
"""

MEMINFO = """Applications Memory Usage (in Kilobytes):
** MEMINFO in pid 12345 [org.nexus.app] **
                   Pss  Private  Private  SwapPss      Rss     Heap     Heap     Heap
                 Total    Dirty    Clean    Dirty    Total     Size    Alloc     Free
           TOTAL    84213    61020    12044        0   152000
"""


def test_parse_devices_keeps_state_and_model():
    d = H.parse_devices(ADB_DEVICES)
    assert [x["serial"] for x in d] == ["R58M12ABCDE", "emulator-5554", "0123456789"]
    assert d[0]["state"] == "device" and d[0]["model"] == "SM_A525F"
    assert d[1]["state"] == "offline" and d[2]["state"] == "unauthorized"


def test_parse_battery_and_memory():
    b = H.parse_battery(BATTERY)
    assert b == {
        "level_pct": 87,
        "temperature_c": 31.2,
        "plugged": True,
        "voltage_mv": 4213,
    }
    assert H.parse_meminfo_total_pss_kb(MEMINFO) == 84213
    assert H.parse_meminfo_total_pss_kb("no app running") is None


def test_parse_log_ids_matches_the_kotlin_event_log_format():
    # EventLog.kt writes {"op":"put","e":<wire>,"s":status,"at":ms}, {"op":"status"...}, {"op":"del"...}
    lines = [
        {"op": "ctr", "seq": 1, "lamport": 1},
        {
            "op": "put",
            "e": {"body": {"event_id": "a" * 64}, "signature": "x"},
            "s": "applied",
            "at": 1,
        },
        {
            "op": "put",
            "e": {"body": {"event_id": "b" * 64}, "signature": "x"},
            "s": "pending",
            "at": 2,
        },
        {"op": "status", "id": "b" * 64, "s": "applied"},
        {
            "op": "put",
            "e": {"body": {"event_id": "c" * 64}, "signature": "x"},
            "s": "applied",
            "at": 3,
        },
        {"op": "del", "id": "c" * 64},
        {"op": "ack", "id": "a" * 64, "peer": "p"},
    ]
    text = (
        "\n".join(json.dumps(x) for x in lines) + '\n{"op":"put","e":{"bo'
    )  # torn last line after a crash
    assert H.parse_log_ids(text) == {"a" * 64: "applied", "b" * 64: "applied"}


def test_no_device_means_no_physical_result():
    with pytest.raises(SystemExit, match="No Android device attached"):
        H.result_doc("A", "deliver", [], None, {}, "")


class FakePhone:
    def __init__(self, serial, schedule):
        self.serial, self.schedule, self.calls = serial, schedule, 0

    def log_ids(self):
        ids = self.schedule[min(self.calls, len(self.schedule) - 1)]
        self.calls += 1
        return {i: "applied" for i in ids}


def test_wait_for_ids_reports_partial_delivery_honestly():
    want = {"e1", "e2", "e3"}
    fast = FakePhone("fast", [set(), {"e1", "e2", "e3"}])
    stuck = FakePhone("stuck", [{"e1"}])
    r = H.wait_for_ids([fast, stuck], want, timeout_s=0.5, poll_s=0.05)
    assert r["fast"]["received"] == 3 and r["fast"]["all_received_s"] is not None
    assert r["stuck"]["received"] == 1 and r["stuck"]["all_received_s"] is None


def test_laptop_client_sends_synthetic_reports_with_the_token():
    seen = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            seen.append((self.path, self.headers.get("Authorization"), body))
            out = json.dumps({"event_id": "e" * 64}).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(out)))
            self.end_headers()
            self.wfile.write(out)

        def log_message(self, *a):
            pass

    srv = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        lap = H.Laptop(f"http://127.0.0.1:{srv.server_port}", token="t" * 32)
        assert lap.report(3, "run1") == "e" * 64
    finally:
        srv.shutdown()
    path, auth, body = seen[0]
    assert path == "/api/reports" and auth == "Bearer " + "t" * 32
    assert body["synthetic"] is True and "(SYNTHETIC)" in body["title"]


def test_missing_adb_gives_an_actionable_error(tmp_path):
    adb = H.Adb(exe=str(tmp_path / "no-such-adb"))
    with pytest.raises(H.AdbError, match="Install Android platform-tools"):
        adb.run("devices")
