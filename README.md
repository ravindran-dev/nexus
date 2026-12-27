# NEXUS

**Offline-first disaster coordination.** Phones and laptops form a peer-to-peer mesh with no internet and no server. They share signed incident reports, corroborate them, recommend resources, and converge on the same picture after the network splits and heals.

![Map](docs/screenshots/map.png)

## Run it

```bash
uv venv --python 3.13 .venv && uv pip install --python .venv/bin/python -e ".[all,dev]"
.venv/bin/nexus up --name "Control Room" --group "Velachery Flood Response"
```

Open **http://127.0.0.1:8080**. The first device creates the group and is its administrator.

**Add another device** (same Wi-Fi or hotspot):

1. On the admin dashboard open **Devices** and copy the join code (phones scan the QR).
2. On the other laptop: `nexus up --name "Boat Team" --join 'NEXUS1:...'`
3. Its dashboard shows *Waiting for approval* and a fingerprint. The admin checks that the fingerprint matches, picks a role, and clicks **Approve**. A device gets no group data until it is approved.

Then report from the **Map** (open **Report** and click where it happens), mark roads blocked, flooded or passable, add boats and teams, and approve recommendations under **Coordination**. Everything is signed, saved locally first, and synced to every device in range.

Data lives in `~/.local/share/nexus` (`--data DIR` to change). Ports: mesh `--port 47800`, dashboard `--api-port 8080`. Tests: `.venv/bin/pytest`.

The map is real OpenStreetMap data for Velachery, Chennai (3,309 road segments). Roads within 120 m of water are marked flood-prone. Rebuild it with `tools/build_osm_roads.py`. No data in the app is seeded or synthetic.

## Android app

A full NEXUS node in Kotlin. Each phone keeps its own signed log, meshes directly with laptops and other phones on the same Wi-Fi or hotspot, and keeps working when the laptop is gone.

```bash
cd apps/android && ./gradlew :app:assembleDebug        # JDK 17-21, Android SDK
adb install app/build/outputs/apk/debug/app-debug.apk
```

Name the phone, scan the join QR from the admin's **Devices** page (or share the join code into the app from any chat app), and wait for approval. Then report from the map, set road status, and follow incidents.

<p><img src="docs/screenshots/android/map.png" width="200"> <img src="docs/screenshots/android/report-sent.png" width="200"> <img src="docs/screenshots/android/road-status.png" width="200"> <img src="docs/screenshots/android/waiting-approval.png" width="200"></p>

`apps/android/nexus-core-kt/src/test/.../LiveInteropTest.kt` starts a real Python node, joins two Kotlin phones, syncs reports both ways, kills the laptop, and checks that the phones still sync with each other.

## Where things are implemented

| Feature | Code |
| --- | --- |
| Signed event envelope, canonical JSON | `core/nexus/protocol/envelope.py`, `canonical.py`, `schemas.py` |
| Device identity, membership, roles | `core/nexus/security/` |
| Join codes, QR, admin approval | `core/nexus/joincode.py`, `node.py` (`approve_join`), `sync/session.py` (JOIN_REQUEST) |
| Encrypted peer links (X25519 + ChaCha20-Poly1305) | `core/nexus/networking/secure_channel.py` |
| TCP / UDP discovery / mDNS transports | `core/nexus/networking/transports.py` |
| Store-and-forward gossip and anti-entropy sync | `core/nexus/sync/replica.py`, `session.py` |
| Durable event log (SQLite) | `core/nexus/storage/store.py` |
| Shared state and conflict detection | `core/nexus/graph/reducer.py` |
| Duplicate detection and confidence | `core/nexus/intelligence/verification.py` |
| Resource allocation (OR-Tools min-cost flow vs greedy) | `core/nexus/optimization/allocator.py` |
| Offline routing on OSM roads, avoiding flooded ones | `core/nexus/geo/routing.py`, `core/nexus/data/velachery_roads.json` |
| On-device vision (ONNX) | `core/nexus/intelligence/perception.py` |
| Node runtime (ties it all together) | `core/nexus/node.py` |
| REST + WebSocket API | `core/nexus/gateway/app.py` |
| Dashboard | `core/nexus/gateway/static/` (`app.js`) |
| CLI (`nexus up`, `nexus node`, `nexus demo`) | `core/nexus/cli.py` |
| Kotlin node: protocol, secure link, sync, log (Android) | `apps/android/nexus-core-kt/src/main/kotlin/org/nexus/core/` |
| Android app: onboarding, map, reports, roads, devices | `apps/android/app/src/main/kotlin/org/nexus/app/` (`MainActivity.kt`, `MapView.kt`, `Engine.kt`) |
| Tests | `tests/` (join flow: `tests/test_join.py`) |
| Benchmarks | `benchmarks/run_all.py`, `benchmarks/results/` |

NEXUS supports human-supervised coordination. It does not replace emergency services, and routes are never guaranteed safe.

## License

The code is under the [MIT License](LICENSE). The map data is from [OpenStreetMap contributors](https://www.openstreetmap.org/copyright) under the ODbL 1.0.
