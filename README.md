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

<!-- about-the-author:start -->

<br />

<div align="center">

<img src="https://capsule-render.vercel.app/api?type=waving&color=gradient&customColorList=6,11,20&height=120&section=header&text=About%20the%20Author&fontSize=30&fontColor=ffffff&fontAlignY=65&animation=fadeIn" width="100%" alt="About the Author" />

<a href="https://github.com/ravindran-dev">
  <img src="https://avatars.githubusercontent.com/ravindran-dev?size=220" width="110" alt="Ravindran S" />
</a>

<h3>Ravindran S</h3>

<a href="https://github.com/ravindran-dev">
  <img src="https://readme-typing-svg.demolab.com?font=Fira+Code&weight=500&size=16&duration=2800&pause=900&color=7F3FF2&center=true&vCenter=true&width=520&height=32&lines=AI+%26+ML+Engineer;Linux+%26+Systems+Builder;Full-Stack+Developer;Edge+AI+%C2%B7+Wayland+%C2%B7+Rust" alt="AI & ML Engineer · Linux & Systems Builder · Full-Stack Developer" />
</a>

<p>
  <img src="https://img.shields.io/badge/B.E.%20CSE%20(AI%20%26%20ML)-Chennai%20Institute%20of%20Technology-7F3FF2?style=flat-square" alt="B.E. CSE (AI & ML), Chennai Institute of Technology" />
  <img src="https://img.shields.io/badge/Based%20in-Chennai%2C%20India-1f2937?style=flat-square" alt="Chennai, India" />
</p>

<sub>I build keyboard-first Linux desktops, small and fast edge-AI models, and full-stack products that run where people need them.</sub>

<br /><br />

<table>
  <tr>
    <td align="center" width="25%"><img src="https://raw.githubusercontent.com/Tarikul-Islam-Anik/Animated-Fluent-Emojis/master/Emojis/Animals/Penguin.png" width="36" alt="" /><br /><b>Linux &amp; Systems</b><br /><sub>Wayland desktops, Arch tooling, kernel-level security</sub></td>
    <td align="center" width="25%"><img src="https://raw.githubusercontent.com/Tarikul-Islam-Anik/Animated-Fluent-Emojis/master/Emojis/Hand%20gestures/Brain.png" width="36" alt="" /><br /><b>Edge AI &amp; ML</b><br /><sub>Sub-1 GFLOP vision models, local LLM agents</sub></td>
    <td align="center" width="25%"><img src="https://raw.githubusercontent.com/Tarikul-Islam-Anik/Animated-Fluent-Emojis/master/Emojis/Objects/Laptop.png" width="36" alt="" /><br /><b>Full-Stack</b><br /><sub>FastAPI, TypeScript and Next.js, native Kotlin</sub></td>
    <td align="center" width="25%"><img src="https://raw.githubusercontent.com/Tarikul-Islam-Anik/Animated-Fluent-Emojis/master/Emojis/Objects/Keyboard.png" width="36" alt="" /><br /><b>R NVIM</b><br /><sub>A fast, keyboard-first Neovim setup</sub></td>
  </tr>
</table>

<br />

<img src="https://skillicons.dev/icons?i=py,cpp,rust,go,ts,react,fastapi,pytorch,linux,arch,docker,aws&theme=dark" alt="Python, C++, Rust, Go, TypeScript, React, FastAPI, PyTorch, Linux, Arch, Docker, AWS" />

<br /><br />

<a href="https://ravindran-dev.github.io"><img src="https://img.shields.io/badge/Portfolio-ravindran--dev.github.io-7F3FF2?style=for-the-badge&logo=googlechrome&logoColor=white" alt="Portfolio" /></a>
<a href="https://github.com/ravindran-dev"><img src="https://img.shields.io/badge/GitHub-ravindran--dev-181717?style=for-the-badge&logo=github&logoColor=white" alt="GitHub" /></a>
<a href="https://www.linkedin.com/in/ravindran-s-982702327"><img src="https://img.shields.io/badge/LinkedIn-Ravindran%20S-0A66C2?style=for-the-badge&logo=linkedin&logoColor=white" alt="LinkedIn" /></a>
<br />
<a href="https://leetcode.com/u/ravindrans_dev/"><img src="https://img.shields.io/badge/LeetCode-ravindrans__dev-FFA116?style=for-the-badge&logo=leetcode&logoColor=111111" alt="LeetCode" /></a>
<a href="https://stackoverflow.com/users/32134462/ravindran-s"><img src="https://img.shields.io/badge/Stack%20Overflow-Ravindran%20S-F58025?style=for-the-badge&logo=stackoverflow&logoColor=white" alt="Stack Overflow" /></a>
<a href="mailto:ravindrans.dev@gmail.com"><img src="https://img.shields.io/badge/Email-ravindrans.dev%40gmail.com-EA4335?style=for-the-badge&logo=gmail&logoColor=white" alt="Email" /></a>

<br /><br />

<a href="https://github.com/ravindran-dev"><img src="https://img.shields.io/github/followers/ravindran-dev?label=Follow%20%40ravindran-dev&style=social" alt="Follow @ravindran-dev" /></a>

<sub>If this project helped you, a star on the repo means a lot.</sub>

<img src="https://capsule-render.vercel.app/api?type=waving&color=gradient&customColorList=6,11,20&height=90&section=footer" width="100%" alt="" />

</div>

<!-- about-the-author:end -->
