# Mesh network test report (Phase 3)

## 1. Summary

**No physical mesh test has been run.** No phone, second laptop or radio was available to
this work: there was no attached device and no emulator (the build machine has no KVM). Every
result below comes from **one machine**: in-memory links, localhost TCP, or separate local
processes. These results test the protocol, sync and coordination logic. They say **nothing**
about radio range, interference, packet loss on air, Android background limits, battery, or
how real people use the app.

| Configuration (PHYSICAL_DEVICE_TEST_PLAN.md) | Status |
| --- | --- |
| A Android ↔ Python laptop | **NOT RUN** (physical). Localhost interop between the Kotlin core on the JVM and a real Python node: PASS |
| B Two Android phones | **NOT RUN** |
| C Two Android + two laptops | **NOT RUN** |
| D Four devices, no internet | **NOT RUN** |
| E Router-independent | **NOT RUN.** Not implemented beyond "one phone is the hotspot" (TRANSPORT_ARCHITECTURE.md) |
| F Multi-hop | **NOT RUN** physically. Simulated A-B-C-D: PASS (section 3) |

## 2. What was run instead, and what it shows

| Test | Kind | Shows | Result |
| --- | --- | --- | --- |
| `LiveInteropTest` (Kotlin) | Two Kotlin nodes (JVM) and a real Python node as separate processes over localhost TCP; join, approval, 10 events each way, restart | Wire compatibility, join flow, restart durability | PASS |
| `TransportTest` (Kotlin) | Handshake over non-socket pipes | Authentication is carrier-independent | PASS (3) |
| `tests/test_multihop.py` | In-process, full stack over in-memory links | Section 3 | PASS (6) |
| `tests/test_distributed*.py` | In-process and localhost TCP | 16-node hop limit, 32-node sparse topology, 8-node partition, interrupted sync, queue overflow | PASS |
| `scripts/chennai_drill.py` | In-process | Section 4 | 10/10 checks PASS |
| `run_all.py --scale-child` | 4 nodes in one process, localhost TCP | Throughput and memory at 10k and 100k | Delivered in full (MOBILE_MEMORY_REPORT.md) |

## 3. Multi-hop A-B-C-D (simulation)

Topology A–B–C–D with **no A–D link** (asserted in the test). Every node runs Ed25519
identities, the encrypted handshake, SQLite and sync sessions.

| Case | What happened | Result |
| --- | --- | --- |
| Basic relay | A's report reached D in 3 hops (`relay.hops == 3`, received from C). A's own record shows "peer_acknowledged" by B only. D never acknowledges A directly, so A cannot claim D has it | PASS |
| Relay node crash | C received the report, then crashed before forwarding (D was out of range). C restarted from its SQLite file with the same identity, still held the report, and delivered it to D | PASS |
| Disconnected groups | {A, B} and {C, D}, no path. Reports stayed on their side, and A's delivery state did not list C or D. After the groups met, both directions arrived and all digests matched | PASS |
| Loops | Ring A-B-C-D-A plus chord A-C, 20 reports. Each device stored each report once. After convergence, no event was sent again over 4 s (no circulation) | PASS |
| Hop limit | A report with `hop_limit=2` reached C and never D | PASS |
| New, unenrolled device mid-chain | Its handshake with C was refused, it could not author through the API, and an event it signed by hand was never applied at C or relayed to D | PASS |
| Interrupted transfer | Covered by `test_interrupted_sync_resumes` and `test_events_lost_in_flight_are_sent_again` (in-flight events re-offered after the timeout) | PASS |
| Delayed forwarding (data mule) | Covered by `test_store_and_forward_relay_without_direct_contact` (TCP) and drill step 3 | PASS |

A fidelity fix came out of this work: `MemoryTransport` did not unregister a stopped node,
so a "crashed" node stayed reachable in simulations. It now unregisters on stop.

## 4. Controlled Chennai drill (simulation)

`python scripts/chennai_drill.py` uses five synthetic devices: resident phone R, volunteer phone V,
coordinator laptops C1 and C2, and boat crew O. R never meets a coordinator. Result file:
`benchmarks/results/chennai_drill_sim.json` (kind `simulation`).

| Step | Observed states |
| --- | --- |
| 1 R reports alone | **saved** on R; R shows `local_only` ("not sent yet") |
| 2 V in range of R | **acknowledged** by V; not delivered |
| 3 V walks to C1 | **relayed** (2 hops) and **delivered** to C1 in 1.8 s. C1 labels it **unverified** (one source). R still shows only "acknowledged by V": it cannot know about C1 |
| 4 V reports the same roof | Duplicate **suggested**, nothing merged |
| 6 Partition, both coordinators book boat-1 | C1: `awaiting_owner` (never confirmed). C2: `confirmed` after O accepted |
| 7 V crashes and restarts | 13 events before, 13 after |
| 8 Groups reconnect | Identical state in 1.7 s; both bookings **contested** |
| 9 C1 cancels its booking (human decision) | Underpass **confirmed**, rooftop not confirmed (needs another boat). All five devices agree |

For physical devices: `python scripts/chennai_drill.py --physical` prints the same drill as
operator steps (PHYSICAL_DEVICE_TEST_PLAN.md, case P17).

## 5. Metrics requested, and their status

| Metric | Localhost / simulation figure | Physical |
| --- | --- | --- |
| Reliability (delivery ratio) | 1.0 at 10k and 100k (4-node chain); 1.0 in every multi-hop case that had a path | NOT RUN |
| Latency | Steady traffic: ~1 ms median over a 3-hop localhost chain (Phase 2.1); burst 10k: 19.6 s median (queueing) | NOT RUN |
| Connection time | Not measured on localhost (no radio). `device_harness.py connect-time` measures it on devices | NOT RUN |
| Resource use | MOBILE_MEMORY_REPORT.md, BATTERY_PERFORMANCE_REPORT.md | NOT RUN |
| Recovery after partition | 1.7 s to identical state (drill); multi-hop merge within the 20 s test bound | NOT RUN |

## 6. How to run the physical tests

ANDROID_DEVICE_TEST_GUIDE.md (APK, install, adb commands) and PHYSICAL_DEVICE_TEST_PLAN.md
(configurations A–F, cases P1–P17). `scripts/device_harness.py` writes only
`measured-physical` files, and refuses to write anything when no phone is attached. No
physical result exists in `benchmarks/results/physical/` today.
