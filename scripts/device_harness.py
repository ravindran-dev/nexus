#!/usr/bin/env python3
"""Physical-device test harness for NEXUS (Phase 3).

Drives real Android phones over ``adb`` and a laptop node over its dashboard API, and records
what actually happened. It measures; it never simulates. With no device attached it refuses to
write a physical result.

Typical session (see docs/ANDROID_DEVICE_TEST_GUIDE.md):

    python scripts/device_harness.py devices
    python scripts/device_harness.py install --apk apps/android/app/build/outputs/apk/debug/app-debug.apk
    python scripts/device_harness.py snapshot --config A
    python scripts/device_harness.py deliver  --config A --laptop http://127.0.0.1:8080 --count 20
    python scripts/device_harness.py partition --config A --laptop http://127.0.0.1:8080 --device SERIAL --count 10
    python scripts/device_harness.py connect-time --config A --laptop http://127.0.0.1:8080 --device SERIAL --name "Phone 1"

Results go to benchmarks/results/physical/<UTC time>-<config>-<command>.json, kind
"measured-physical", with the device inventory, the laptop node id and every raw sample.

Requirements: adb on PATH (or NEXUS_ADB), a DEBUG build of the app (``run-as`` reads its log),
USB debugging enabled, and NEXUS_API_TOKEN when the laptop API is not on loopback.
All reports it creates are titled "(SYNTHETIC)" and flagged synthetic.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shlex
import subprocess
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = "org.nexus.app"
LOG_PATH = "files/data/events.jsonl"          # inside the app sandbox (Node: File(filesDir, "data"))
RESULTS = ROOT / "benchmarks" / "results" / "physical"
# Velachery, Chennai: inside the bundled offline map. Synthetic only.
DRILL_LAT, DRILL_LON = 12.9790, 80.2210


# --------------------------------------------------------------------------- adb
class AdbError(RuntimeError):
    pass


@dataclass
class Adb:
    exe: str = field(default_factory=lambda: os.environ.get("NEXUS_ADB", "adb"))

    def run(self, *args: str, serial: str | None = None, timeout: float = 30) -> str:
        cmd = [self.exe] + (["-s", serial] if serial else []) + list(args)
        try:
            p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        except FileNotFoundError as exc:
            raise AdbError(f"adb not found ({self.exe}). Install Android platform-tools or set NEXUS_ADB.") from exc
        except subprocess.TimeoutExpired as exc:
            raise AdbError(f"adb timed out: {' '.join(map(shlex.quote, cmd))}") from exc
        if p.returncode != 0:
            raise AdbError(f"adb failed ({p.returncode}): {' '.join(map(shlex.quote, cmd))}: {p.stderr.strip()[:300]}")
        return p.stdout

    def shell(self, serial: str, command: str, timeout: float = 30) -> str:
        return self.run("shell", command, serial=serial, timeout=timeout)


def parse_devices(out: str) -> list[dict]:
    """``adb devices -l`` -> [{serial, state, model, ...}]. Only state "device" is usable."""
    devs = []
    for line in out.splitlines()[1:]:
        line = line.strip()
        if not line or line.startswith("*"):
            continue
        parts = line.split()
        d = {"serial": parts[0], "state": parts[1] if len(parts) > 1 else "unknown"}
        for kv in parts[2:]:
            if ":" in kv:
                k, v = kv.split(":", 1)
                d[k] = v
        devs.append(d)
    return devs


def parse_battery(out: str) -> dict:
    """``dumpsys battery`` -> level %, temperature °C, plugged, voltage mV."""
    vals = dict(re.findall(r"^\s*([A-Za-z ]+):\s*(\S+)\s*$", out, re.M))
    def num(k):
        try:
            return int(vals[k])
        except (KeyError, ValueError):
            return None
    temp = num("temperature")
    plugged = any(vals.get(k) == "true" for k in ("AC powered", "USB powered", "Wireless powered"))
    return {"level_pct": num("level"), "temperature_c": temp / 10 if temp is not None else None,
            "plugged": plugged, "voltage_mv": num("voltage")}


def parse_meminfo_total_pss_kb(out: str) -> int | None:
    """``dumpsys meminfo <pkg>`` -> TOTAL PSS in kB (first number on the TOTAL line)."""
    m = re.search(r"^\s*TOTAL(?: PSS)?:?\s+(\d+)", out, re.M)
    return int(m.group(1)) if m else None


def parse_log_ids(text: str) -> dict[str, str]:
    """The app's events.jsonl -> {event_id: status} for every stored event (put + status ops)."""
    ids: dict[str, str] = {}
    for line in text.splitlines():
        try:
            op = json.loads(line)
        except ValueError:
            continue                    # a torn last line after a crash is expected and ignored
        if op.get("op") == "put":
            try:
                ids[op["e"]["body"]["event_id"]] = op.get("s", "applied")
            except (KeyError, TypeError):
                continue
        elif op.get("op") == "status" and op.get("id") in ids:
            ids[op["id"]] = op.get("s", ids[op["id"]])
        elif op.get("op") == "del":
            ids.pop(op.get("id"), None)
    return ids


class Phone:
    def __init__(self, adb: Adb, serial: str):
        self.adb, self.serial = adb, serial

    def info(self) -> dict:
        g = lambda p: self.adb.shell(self.serial, f"getprop {p}").strip()
        mem = self.adb.shell(self.serial, "cat /proc/meminfo")
        m = re.search(r"MemTotal:\s+(\d+)", mem)
        return {"serial": self.serial, "manufacturer": g("ro.product.manufacturer"), "model": g("ro.product.model"),
                "android": g("ro.build.version.release"), "sdk": g("ro.build.version.sdk"),
                "security_patch": g("ro.build.version.security_patch"), "ram_mb": int(m.group(1)) // 1024 if m else None,
                "app_version": self._app_version()}

    def _app_version(self) -> str | None:
        out = self.adb.shell(self.serial, f"dumpsys package {PACKAGE}")
        m = re.search(r"versionName=(\S+)", out)
        return m.group(1) if m else None

    def clock_offset_ms(self) -> int:
        """Phone clock minus laptop clock, from the midpoint of the adb round trip (± half of it)."""
        t0 = time.time() * 1000
        phone = int(self.adb.shell(self.serial, "date +%s%3N").strip() or 0)
        t1 = time.time() * 1000
        return int(phone - (t0 + t1) / 2)

    def battery(self) -> dict:
        return parse_battery(self.adb.shell(self.serial, "dumpsys battery"))

    def pss_kb(self) -> int | None:
        return parse_meminfo_total_pss_kb(self.adb.shell(self.serial, f"dumpsys meminfo {PACKAGE}"))

    def log_ids(self) -> dict[str, str]:
        """Event ids in the app's durable log. Needs a debuggable build (run-as)."""
        return parse_log_ids(self.adb.shell(self.serial, f"run-as {PACKAGE} cat {LOG_PATH}", timeout=60))

    def wifi(self, enabled: bool) -> None:
        self.adb.shell(self.serial, f"svc wifi {'enable' if enabled else 'disable'}")

    def start_app(self) -> None:
        self.adb.shell(self.serial, f"am start -n {PACKAGE}/.MainActivity")

    def stop_app(self) -> None:
        self.adb.shell(self.serial, f"am force-stop {PACKAGE}")

    def snapshot(self) -> dict:
        return {"t_ms": int(time.time() * 1000), "battery": self.battery(), "pss_kb": self.pss_kb(),
                "events": len(self.log_ids())}


def connected_phones(adb: Adb, only: list[str] | None = None) -> list[Phone]:
    devs = [d for d in parse_devices(adb.run("devices", "-l")) if d["state"] == "device"]
    if only:
        devs = [d for d in devs if d["serial"] in only]
    return [Phone(adb, d["serial"]) for d in devs]


# --------------------------------------------------------------------------- laptop node
class Laptop:
    def __init__(self, url: str, token: str | None = None):
        self.url, self.token = url.rstrip("/"), token or os.environ.get("NEXUS_API_TOKEN") or None

    def _req(self, method: str, path: str, body: dict | None = None):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.url + path, data=data, method=method, headers={"Content-Type": "application/json"})
        if self.token:
            req.add_header("Authorization", f"Bearer {self.token}")
        with urllib.request.urlopen(req, timeout=10) as r:
            return json.loads(r.read() or b"null")

    def status(self) -> dict:
        return self._req("GET", "/api/status")

    def peers(self) -> dict:
        return self._req("GET", "/api/peers")

    def report(self, k: int, run: str) -> str:
        r = self._req("POST", "/api/reports", {
            "category": "stranded_people", "title": f"Harness report {run}-{k} (SYNTHETIC)", "description": "device harness",
            "lat": DRILL_LAT + k * 1e-5, "lon": DRILL_LON, "accuracy_m": 15, "location_source": "manual",
            "severity": 3, "synthetic": True})
        return r["event_id"]


# --------------------------------------------------------------------------- measurements
def wait_for_ids(phones: list[Phone], ids: set[str], timeout_s: float, poll_s: float = 0.5) -> dict:
    """Poll each phone's log until it holds every id, or the timeout. Times are upper bounds (poll interval)."""
    t0 = time.monotonic()
    done: dict[str, float | None] = {p.serial: None for p in phones}
    have: dict[str, int] = {p.serial: 0 for p in phones}
    errors: dict[str, str] = {}
    while time.monotonic() - t0 < timeout_s and any(v is None for v in done.values()):
        for p in phones:
            if done[p.serial] is not None:
                continue
            try:
                held = ids & set(p.log_ids())
            except AdbError as exc:
                errors[p.serial] = str(exc)
                continue
            have[p.serial] = len(held)
            if len(held) == len(ids):
                done[p.serial] = round(time.monotonic() - t0, 2)
        time.sleep(poll_s)
    return {s: {"received": have[s], "expected": len(ids), "all_received_s": done[s], "error": errors.get(s)} for s in done}


def result_doc(config: str, command: str, phones: list[Phone], laptop: Laptop | None, data: dict, notes: str) -> dict:
    if not phones:
        raise SystemExit("No Android device attached: nothing physical was measured, so no result is written.")
    doc = {"name": f"physical-{command}", "kind": "measured-physical", "config": config, "command": command,
           "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
           "devices": [p.info() for p in phones], "notes": notes, "results": data}
    if laptop is not None:
        try:
            doc["laptop_node"] = laptop.status().get("node_id")
        except (urllib.error.URLError, OSError, ValueError):
            doc["laptop_node"] = None
    return doc


def save(doc: dict) -> Path:
    RESULTS.mkdir(parents=True, exist_ok=True)
    path = RESULTS / f"{doc['generated_at'].replace(':', '')}-{doc['config']}-{doc['command']}.json"
    path.write_text(json.dumps(doc, indent=1))
    return path


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


# --------------------------------------------------------------------------- commands
def cmd_devices(a, adb: Adb) -> None:
    devs = parse_devices(adb.run("devices", "-l"))
    if not devs:
        print("No devices. Enable USB debugging, connect, accept the RSA prompt, then run again.")
        return
    for d in devs:
        line = f"{d['serial']:<20} {d['state']:<12} {d.get('model', '')}"
        if d["state"] == "device":
            i = Phone(adb, d["serial"]).info()
            line += f"  Android {i['android']} (SDK {i['sdk']}), {i['ram_mb']} MB RAM, app {i['app_version'] or 'not installed'}"
        print(line)


def cmd_install(a, adb: Adb) -> None:
    apk = Path(a.apk)
    print(f"APK {apk} sha256 {sha256(apk)}")
    for p in connected_phones(adb, a.device):
        print(p.serial, adb.run("install", "-r", str(apk), serial=p.serial, timeout=300).strip().splitlines()[-1])


def cmd_snapshot(a, adb: Adb) -> None:
    phones = connected_phones(adb, a.device)
    data = {p.serial: {**p.snapshot(), "clock_offset_ms": p.clock_offset_ms()} for p in phones}
    print(save(result_doc(a.config, "snapshot", phones, None, data, a.notes)))


def cmd_deliver(a, adb: Adb) -> None:
    """Laptop -> phones: create N synthetic reports on the laptop, time until each phone stores all of them."""
    phones = connected_phones(adb, a.device)
    lap = Laptop(a.laptop, a.token)
    before = {p.serial: p.snapshot() for p in phones}
    run = time.strftime("%H%M%S")
    t0 = time.monotonic()
    ids = {lap.report(k, run) for k in range(a.count)}
    create_s = round(time.monotonic() - t0, 2)
    res = wait_for_ids(phones, ids, a.timeout)
    after = {p.serial: p.snapshot() for p in phones}
    data = {"count": a.count, "create_s": create_s, "per_device": res, "before": before, "after": after,
            "delivery_ratio": {s: r["received"] / r["expected"] for s, r in res.items()}}
    print(json.dumps(res, indent=1))
    print(save(result_doc(a.config, "deliver", phones, lap, data, a.notes)))


def cmd_partition(a, adb: Adb) -> None:
    """Cut one phone's Wi-Fi, create reports on the laptop, restore Wi-Fi, time the catch-up."""
    phones = connected_phones(adb, [a.device])
    if not phones:
        raise SystemExit(f"device {a.device} not attached")
    p, lap = phones[0], Laptop(a.laptop, a.token)
    p.wifi(False)
    time.sleep(a.offline_s)
    run = time.strftime("%H%M%S")
    ids = {lap.report(k, run) for k in range(a.count)}
    held_offline = len(ids & set(p.log_ids()))
    p.wifi(True)
    res = wait_for_ids([p], ids, a.timeout)[p.serial]
    data = {"count": a.count, "offline_s": a.offline_s, "held_while_offline": held_offline,
            "recovery": res, "recovery_s_after_wifi_on": res["all_received_s"],
            "note": "includes Wi-Fi re-association and DHCP; measured from the enable command"}
    print(json.dumps(data, indent=1))
    print(save(result_doc(a.config, "partition", phones, lap, data, a.notes)))


def cmd_connect_time(a, adb: Adb) -> None:
    """Force-stop the app, start it, time until the laptop has a session with it (by display name)."""
    phones = connected_phones(adb, [a.device])
    if not phones:
        raise SystemExit(f"device {a.device} not attached")
    p, lap = phones[0], Laptop(a.laptop, a.token)
    samples = []
    for _ in range(a.repeat):
        p.stop_app()
        time.sleep(2)
        t0 = time.monotonic()
        p.start_app()
        got = None
        while time.monotonic() - t0 < a.timeout:
            sess = lap.peers().get("sessions") or []
            if any(a.name in json.dumps(s) for s in sess):
                got = round(time.monotonic() - t0, 2)
                break
            time.sleep(0.25)
        samples.append(got)
        print("connected after", got, "s")
    data = {"samples_s": samples, "note": "app cold start + discovery + handshake; upper bound by 0.25 s polling"}
    print(save(result_doc(a.config, "connect-time", phones, lap, data, a.notes)))


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    def common(sp, laptop=False):
        sp.add_argument("--config", default="A", help="test configuration A-F (PHYSICAL_DEVICE_TEST_PLAN.md)")
        sp.add_argument("--notes", default="", help="free text: topology, distances, Wi-Fi model, anything unusual")
        if laptop:
            sp.add_argument("--laptop", required=True, help="laptop node API, e.g. http://127.0.0.1:8080")
            sp.add_argument("--token", default=None, help="API token (default: NEXUS_API_TOKEN)")
            sp.add_argument("--timeout", type=float, default=120)
    sub.add_parser("devices")
    i = sub.add_parser("install"); i.add_argument("--apk", required=True); i.add_argument("--device", action="append")
    s = sub.add_parser("snapshot"); common(s); s.add_argument("--device", action="append")
    d = sub.add_parser("deliver"); common(d, True); d.add_argument("--count", type=int, default=20); d.add_argument("--device", action="append")
    pt = sub.add_parser("partition"); common(pt, True); pt.add_argument("--device", required=True)
    pt.add_argument("--count", type=int, default=10); pt.add_argument("--offline-s", type=float, default=10)
    c = sub.add_parser("connect-time"); common(c, True); c.add_argument("--device", required=True)
    c.add_argument("--name", required=True, help="the phone's display name, as the laptop sees it"); c.add_argument("--repeat", type=int, default=3)
    a = ap.parse_args(argv)
    adb = Adb()
    fn = {"devices": cmd_devices, "install": cmd_install, "snapshot": cmd_snapshot, "deliver": cmd_deliver,
          "partition": cmd_partition, "connect-time": cmd_connect_time}[a.cmd]
    try:
        fn(a, adb)
    except AdbError as exc:
        sys.exit(f"error: {exc}")


if __name__ == "__main__":
    main()
