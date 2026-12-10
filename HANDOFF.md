# NEXUS handoff

**NEXUS** (Networked Edge Intelligence for Unified Survival): *when infrastructure fails, intelligence survives.*

This is a working prototype. It is not production-ready.

## 1. Goal

NEXUS is an offline-first, local-first disaster coordination system. Phones, laptops and edge devices form a
peer-to-peer mesh without internet. They exchange signed incident reports, resource offers and assignment
decisions by store-and-forward, multi-hop relay. Every node keeps the same signed event log and turns it into a
shared incident picture. When a partition heals, nodes converge to an identical state. On top of that picture:

- explainable verification: duplicate detection and corroboration confidence
- resource-allocation recommendations (OR-Tools min-cost flow, against a greedy baseline)
- offline routing that avoids reported blocked or flooded roads
- local agents
- optional on-device person detection (MicroDet ONNX contract)

Humans stay in the loop:
- Assignments need a coordinator's approval.
- Routes are never called "safe".
- Signatures prove authorship, not truth.
- Relayed copies never count as corroboration.

The spec came from two documents, *NEXUS PRD v1.0* and the *NEXUS Complete Master Prompt*. They are not in this repo.

## 2. What is done (implemented and tested)

All of this is under `core/nexus/` (Python 3.11+, tested on 3.13).

| Area | What exists | Evidence |
| --- | --- | --- |
| Protocol | Canonical JSON (no floats), signed immutable body plus unsigned relay metadata, content-addressed `event_id`, 17 event types, strict pydantic payload schemas, size, hop and ref limits | `tests/test_protocol.py` |
| Security | Ed25519 identities (PKCS8 at 0600, optional passphrase), admin-signed group membership, revocation with `max_valid_seq`, 6-role permission matrix, replay/equivocation detection, rate limits, peer blocking, audit log | `tests/test_security.py` |
| Secure links | SIGMA-style handshake (X25519 + Ed25519 transcript signature), HKDF, ChaCha20-Poly1305 framed channel. Standard primitives only (`cryptography`) | `tests/test_security.py`, `tests/test_distributed.py` |
| Transport and discovery | Real TCP, UDP multicast beacons, mDNS (zeroconf), and an in-memory transport running the same handshake | `tests/test_distributed.py` |
| Storage | SQLite (WAL, synchronous=FULL): idempotent insert, version-vector summaries, per-peer acks, delivery states, quarantine, compaction | `tests/test_store_and_reducer.py` and the durability benchmark |
| Sync | Push gossip plus pull anti-entropy, hop limits, expiry, priority ordering, pending queue for unknown authors | `tests/test_distributed.py` (4-node chain, partition and heal) |
| Knowledge graph | Deterministic reducer, causal multi-value registers, explicit conflicts (`resource_overallocated`, `duplicate_assignment`), `state_digest` convergence check | `tests/test_store_and_reducer.py` |
| Verification | Duplicate score (space, time, category), union-find clusters, noisy-OR confidence over distinct origins, contradiction factor, labels, per-source explanations | `tests/test_intelligence.py` |
| Optimisation | Urgency model; greedy, OR-Tools min-cost flow, then SciPy Hungarian fallback; rationale, alternatives and warnings | `tests/test_intelligence.py` |
| Routing | A* and Dijkstra on a synthetic offline road grid; walk, vehicle and boat modes; blocked/flooded avoidance; "not verified safe" warnings | `tests/test_intelligence.py` |
| Edge vision | ONNX Runtime detector adapter following the MicroDet output contract (letterbox, NMS, latency stats). Only metadata is shared: evidence is a sha256 reference | `tests/test_gateway_and_vision.py` (tiny synthetic ONNX fixture) |
| Agents | 7 local agents (perception, incident, verification, resource, routing, coordination, synchronization) with typed, validated actions and a trace | `tests/test_gateway_and_vision.py` |
| Gateway and dashboard | FastAPI REST + WebSocket on loopback (Bearer token required off-loopback); vanilla-JS dashboard with 12 views | `tests/test_gateway_and_vision.py`, screenshots in `docs/screenshots/` |
| Demo | `nexus demo`: 4 real nodes over TCP in an A-B-C-D chain; `scripts/demo_scenario.py` drives the 8-step "Operation Chennai Flood" scenario through the APIs | Last run: all 8 steps passed; written to `benchmarks/results/demo_run.json` |
| Benchmarks | `benchmarks/run_all.py`: protocol, localhost sync, SIGKILL durability, allocation, verification, simulated baselines | `benchmarks/results/*.json` |
| Kotlin core | `apps/android/nexus-core-kt`: a JVM library for canonical JSON and envelope build/verify. Python verifies Kotlin-signed envelopes and the reverse | `InteropTest` (4 tests), `tests/test_interop.py` |

The test suite is **64 passed** (`pytest -q`, run on 2026-12-10).

Measured on one Linux container over localhost. These are not field results:

- Protocol: create about 4.3k events/s, ingest about 3.9k/s, verify about 8.2k/s, envelope about 774 B.
- Sync: 500/500 events delivered. 1-hop median 0.91 ms, 3-hop median 1.82 ms. Partition recovery median 0.67 s.
- Durability: 4,505 acknowledged writes, 0 lost across 10 SIGKILLs.
- Allocation: min-cost vs greedy over 50 cases was 9 better, 41 equal, 0 worse. 150 incidents × 50 resources in 210 ms.
- Verification on the synthetic set: P 0.965, R 0.923, F1 0.943.
- Baselines are **simulated**, and their files are labelled so.

## 3. What is left

**Blocked by this build environment:**
- **Native Android app.** The Android SDK host (`dl.google.com`) is blocked here, so no APK was built and no app code
  was written. The Kotlin protocol core builds and passes its tests. Interim path: run the Python node on phones
  under Termux over a hotspot LAN. To continue, allow `dl.google.com` and build `:app` with `-PwithAndroidApp`.
- **MicroDet weights.** None are bundled. Exporting the checkpoint to ONNX needs torch (`download.pytorch.org` is
  blocked here), and the weights' license is unconfirmed (the repo is GPL-3.0). The adapter works with any ONNX
  model that meets the contract: set `NEXUS_MODEL=/path/model.onnx`.
- **Physical-device tests.** Wi-Fi/hotspot runs across real phones, range, battery and LoRa were **not run**.

**Not finished:**
- **Cognizant agentic-web integration.** In progress in `integrations/cognizant-agentic-web/`. `build.py` generates
  the data-only network and manifest (MVP profile 0.3). `site/site-actions.js` registers 6 read actions and 2
  confirmed writes, and has no approve action. Still to do:
  - the companion page (`index.html`, `site.js`)
  - a script to copy the Apache-2.0 browser runtime in
  - validation against the runtime's `kernel.js`
  - a gateway mount at `/agentic/`
  - an end-to-end run with a BYOK key
- Twilio voice gateway (TwiML Gather, signature validation, simulated webhooks): not started.
- Jira/Atlassian mapper with a dry-run client: not started. A Forge app cannot be built here.
- LoRa adapter: interface notes only, not written.
- `docs/` set (PRD, ARCHITECTURE, PROTOCOL, SECURITY, THREAT_MODEL, API_REFERENCE, ANDROID_SETUP, …): not written.
  Only screenshots exist so far.
- README, LICENSE, CONTRIBUTING, CHANGELOG, IMPLEMENTATION_STATUS.md, Dockerfile/compose, CI workflow: not written.
- Hackathon materials (HackZ, Goa Buildathon, Innerve, Cognizant, Makeathon, Twilio, Codegeist) and the master
  deck: not written. Check each event's official rules for eligibility.
- `benchmarks/results/SUMMARY.md` predates the allocation re-run. Regenerate it with `python benchmarks/run_all.py`.

**Known limitations to keep in mind:**
- The road map is a synthetic 6×8 grid near Velachery (CC0), not real geometry.
- Key rotation is designed but not implemented beyond revocation.
- The dashboard has no login of its own. It relies on loopback binding or the API token.

## 4. How to run

```bash
# install (Python 3.11+)
pip install -e ".[all,dev]"

# tests
pytest -q

# 4-node demo: real TCP nodes in a chain, dashboards on 8081-8084
nexus demo --base ./demo-data --seed-scenario --reset
#   open http://127.0.0.1:8081  (A, Control Room)  …  http://127.0.0.1:8084 (D, Zone Coordinator)

# in a second terminal: drive the scripted Operation Chennai Flood scenario
python scripts/demo_scenario.py --fast

# benchmarks (writes benchmarks/results/*.json and SUMMARY.md)
python benchmarks/run_all.py            # or --quick

# a single node on your own network
nexus group init --out group.json                # creates the admin identity and group
nexus enroll ...                                 # admin grants a member role; see `nexus enroll -h`
NEXUS_API_TOKEN=change-me nexus node --help      # a non-loopback API requires a token

# export JSON schemas for the event payloads
nexus schemas --out docs/schemas

# Kotlin protocol core (JDK 17+)
cd apps/android && gradle :nexus-core-kt:test   # Gradle 8.x; no wrapper is committed yet
```

Optional detector: `NEXUS_MODEL=/path/to/model.onnx nexus demo ...`. The model must follow the contract in
`models/inference/make_test_model.py`: input `images` [1,3,H,W], outputs `boxes` [1,N,4] xyxy and `scores` [1,N,C].

## 5. Layout

```
core/nexus/        protocol, security, storage, sync, networking, graph, intelligence, optimization, geo, agents, gateway, cli
tests/             pytest suite (unit + real-TCP distributed tests)
benchmarks/        run_all.py and results/
scripts/           demo_scenario.py
simulation/        synthetic road generator
models/inference/  ONNX test fixture generator (MicroDet contract)
apps/android/      Kotlin protocol core (nexus-core-kt); native app not yet built
integrations/      optional connected-mode adapters (agentic web in progress)
docs/screenshots/  dashboard screenshots from a real demo run (synthetic data)
```

All demo data is **synthetic**. Simulated assignments are not real dispatch. In an emergency, use official channels.
