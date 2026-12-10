# NEXUS

**Offline-first disaster coordination.** Phones and laptops form a peer-to-peer mesh with no internet and no server. They share signed incident reports, corroborate them, recommend resources, and converge on the same picture after the network splits and heals.

![Live demo](docs/screenshots/live-demo.png)

## Run the demo (2 minutes)

```bash
uv venv --python 3.13 .venv && uv pip install --python .venv/bin/python -e ".[all,dev]"
.venv/bin/nexus demo --seed-scenario --reset
```

Open **http://127.0.0.1:8081** and click **▶ Run full story**. Four real nodes (A–B–C–D, chained over TCP) play out a flood scenario live. Each step is verified against the nodes' APIs:

1. B reports a rooftop rescue → it hops to D (2 hops)
2. C reports independently → the engine flags a duplicate
3. A links them → confidence rises on every node
4. A runs min-cost-flow allocation → approves a boat
5. Network splits {A,B} | {C,D} → both sides book the same boat
6. Heal → all 4 nodes converge; the double booking surfaces as a conflict
7. D cancels → the conflict clears everywhere

Nodes B, C and D have their own dashboards on ports 8082–8084. Restart with `--reset` for a clean re-run. Tests: `.venv/bin/pytest`.

## Where things are implemented

| Feature | Code |
| --- | --- |
| Signed event envelope, canonical JSON | `core/nexus/protocol/envelope.py`, `canonical.py`, `schemas.py` |
| Device identity, membership, roles | `core/nexus/security/` |
| Encrypted peer links (X25519 + ChaCha20-Poly1305) | `core/nexus/networking/secure_channel.py` |
| TCP / UDP discovery / mDNS transports | `core/nexus/networking/transports.py` |
| Store-and-forward gossip and anti-entropy sync | `core/nexus/sync/replica.py`, `session.py` |
| Durable event log (SQLite) | `core/nexus/storage/store.py` |
| Shared state and conflict detection | `core/nexus/graph/reducer.py` |
| Duplicate detection and confidence | `core/nexus/intelligence/verification.py` |
| Resource allocation (OR-Tools min-cost flow vs greedy) | `core/nexus/optimization/allocator.py` |
| Offline routing around flooded roads | `core/nexus/geo/routing.py` |
| On-device vision (ONNX) | `core/nexus/intelligence/perception.py` |
| Local agents | `core/nexus/agents/registry.py` |
| Node runtime (ties it all together) | `core/nexus/node.py` |
| REST + WebSocket API | `core/nexus/gateway/app.py` |
| Dashboard and live demo UI | `core/nexus/gateway/static/` (`app.js` → `VIEWS.demo`) |
| CLI (`nexus demo`, `nexus node`) | `core/nexus/cli.py` |
| Kotlin protocol core (Android) | `apps/android/nexus-core-kt/` |
| Tests | `tests/` |
| Benchmarks | `benchmarks/run_all.py`, `benchmarks/results/` |

Status, known gaps and measured numbers are in [HANDOFF.md](HANDOFF.md).

All demo data is synthetic. Assignments are simulated and are not real dispatch.
