# Test matrix

Python suite: **170 tests, 170 passed** (`pytest`, Python 3.13.18, 2026-12-20, Phase 2.1).
68 existed before Phase 2, 57 were added in Phase 2 and 45 in Phase 2.1. Kotlin core:
**13/13 passed** on the JVM (section 3). Android app: **builds and passes lint**; not run
on any device or emulator. Lint
(`ruff check --select E9,F63,F7,F82`): clean.

## 1. Python tests by area

| File | Tests | Covers | Phase |
| --- | --- | --- | --- |
| `test_protocol.py` | 19 | Canonical JSON, envelope validation, ids, size/hop/ref limits, schemas | 1 |
| `test_security.py` | 13 | Signatures, handshake (outsider, wrong group), roles, equivocation, revocation, rate limits | 1 |
| `test_store_and_reducer.py` | 9 | Idempotent storage, summaries, reducer determinism, conflicts | 1 |
| `test_distributed.py` | 4 | Real TCP 4-node chain, partition and heal | 1 |
| `test_intelligence.py` | 11 | Duplicates, confidence, allocation, routing | 1 |
| `test_gateway_and_vision.py` | 7 | REST/WebSocket API, vision adapter | 1 (updated) |
| `test_join.py` | 4 | Join-code enrolment flow | 1 |
| `test_interop.py` | 1 | Python verifies Kotlin vectors | 1 |
| `test_membership_validity.py` | 11 | Certificate expiry, renewal, revocation history, backdating detection, clock independence | **2A** |
| `test_gateway_security.py` | 15 | Host allow-list, Origin, CSRF (form/plain/multipart), WebSocket auth, rebinding, weak tokens, accidental publication | **2A** |
| `test_distributed_faults.py` | 9 | 2/4/8-node chains, 16-node hop bound, 32 nodes sparse, 8-node partition with conflict, interrupted sync, push overflow, delayed certificate | **2B** |
| `test_properties.py` | 6 | Hypothesis (seeded, 40 examples each): order/duplicate independence, idempotency, equivocation never replaces, register heads, summary gaps | **2B** |
| `test_allocation_safety.py` | 9 | Partitioned double booking, resolution and owner confirmation, owner-only confirmation, approval guards, wrong type/excess/unknown, stale or unavailable, infeasible, mincost ≤ greedy, order independence | **2C** |
| `test_persistence.py` | 7 | Disk full without a seq gap, SOS survives restart and is sent first, corruption detection, tampered body, backup/restore, interrupted schema creation | **2D** |
| `test_sync_flow_control.py` | 3 | 1 200-event burst through 4 nodes within 5% of the minimum transfers, lost frames recovered after the in-flight timeout, rate-limited receiver loses nothing | **2.1** |
| `test_authority.py` | 10 | Valid/uncertain/backdated classification, peer and admin-checkpoint anchors, late references do not anchor, privileged actions held, order independence | **2.1** |
| `test_allocation_lifecycle.py` | 13 | Full lifecycle to completed, duplicate and non-owner acceptance, owner changes, forged approvals, stale availability, cancel/confirm race, restart, reassign, badge = rationale | **2.1** |
| `test_api_security_retest.py` | 18 | Cross-site multipart, non-admin membership actions, observer vision publishing, token in query/logs/responses/audit, malformed tokens, fault injection outside demo mode, legitimate clients | **2.1** |
| `test_demo.py` | 1 | Runs `scripts/demo_scenario.py --fast` (4 processes) end to end; all checks pass; temp data removed | **2.1** |

## 2. Requirement → evidence

| Requirement | Evidence | Result |
| --- | --- | --- |
| Certificate expiry, clock-independent, Python | `test_membership_validity.py` | PASS |
| Certificate expiry, Kotlin | compiled; `InteropTest`, `LiveInteropTest` | PASS (JVM only) |
| Uncertain authority, Python | `test_authority.py` | PASS |
| Uncertain authority, Kotlin | `AuthorityTest` (7) | PASS (JVM only) |
| Dashboard Host/Origin/CSRF/WebSocket/token | `test_gateway_security.py` | PASS |
| Delivery at 2, 4, 8, 32 nodes | `test_distributed_faults.py` | PASS |
| 16-node chain full delivery | hop limit 8 prevents it (by design) | FAIL (documented bound) |
| Partition, interruption, overflow recovery | `test_distributed_faults.py` | PASS |
| Convergence properties | `test_properties.py` | PASS |
| No double booking shown as settled | `test_allocation_safety.py`, Chennai simulation | PASS |
| 0 lost writes across SIGKILLs | durability benchmark: 4 445 acked, 0 lost | PASS |
| Disk full, corruption, backup | `test_persistence.py` | PASS |
| Schema migration | no migration mechanism exists | NOT RUN (limitation) |
| Scale 100 / 1 000 / 10 000 | `benchmarks/results/scale.json`; 10 000 in 53.7 s, 30 012 transfers for 30 000 necessary | PASS |
| Scale 100 000 | `benchmarks/results/scale.json`: delivered in full in 914 s, 2.8 GB RSS for 4 nodes | PASS (delivery); memory too high for phones |
| 10 000 events under 30 s (stretch) | best 42.8 s | FAIL |
| Chennai 4-device simulation | `scripts/simulate_chennai.py`: 10/10 checks | PASS |
| `scripts/demo_scenario.py` (rewritten in 2.1) | `test_demo.py`; `benchmarks/results/demo_run.json`: 12/12 checks | PASS |
| Physical devices | PHYSICAL_DEVICE_TEST_PLAN.md | NOT RUN |
| Android app build | `:app:assembleDebug`, `:app:lintDebug` (0 errors) | PASS |
| Android app on emulator or device | no KVM, no device | NOT RUN |

## 3. Kotlin and Android

| Item | Status |
| --- | --- |
| `:nexus-core-kt:test` | **PASS, 13/13** (AuthorityTest 7, InteropTest 4, LiveInteropTest 2; the live test ran against a real Python node, no SKIP). Dependencies resolved through Google's official Maven Central mirror with a local init script (ANDROID_BUILD_GUIDE.md). 2026-12-20. |
| `:app:assembleDebug` | PASS after `dl.google.com` was allowed (ANDROID_BUILD_GUIDE.md) |
| `:app:lintDebug` | PASS: 0 errors, 15 warnings (one pre-existing error fixed) |
| App on emulator or device | NOT RUN: no KVM, no device; the app module has no tests of its own |
| Kotlin edits (`Membership.kt`, `Replica.kt`, `State.kt`, `EventLog.kt`, `Session.kt`, `Authority.kt`) | compiled and tested on the JVM, not on Android |

CI (`.github/workflows/ci.yml`) runs both Gradle jobs on GitHub runners, where these hosts
are reachable. It has not run yet, because nothing was pushed.

## 4. How to run

```bash
pytest                                     # whole Python suite
pytest tests/test_properties.py            # property tests (seeded, derandomised)
python scripts/simulate_chennai.py         # Chennai simulation, writes benchmarks/results/chennai_simulation.json
python benchmarks/run_all.py --quick --scale 100
python benchmarks/dedup_eval.py           # duplicate detection: train/validation/test, calibration
python scripts/demo_scenario.py --fast     # 4-process demo, 12 checks
cd apps/android && ./gradlew -PcoreOnly :nexus-core-kt:test
```
