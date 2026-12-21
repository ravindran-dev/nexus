# Phase 3 completion report: physical mesh networking and mobile reliability

## Verdict

**Phase 3 is not complete.** Its central requirement is physical validation: the app running on
phones, and phones meshing with each other and with laptops without a router. **None of that
has been done.** No phone, second laptop or emulator was available (no attached device, and no
KVM for an emulator). Every result below comes from one machine and is labelled with its kind.

What Phase 3 did deliver:

- an Android build that is ready for testing, with app-level tests;
- a measuring harness that refuses to invent results;
- device instructions;
- a transport abstraction on both nodes;
- the memory root cause found and fixed (one Python node at 100k events: 1,141 → 424 MB; the phone core about 125 MB instead of not fitting);
- a durability bug in the phone's journal, fixed;
- multi-hop and drill simulations with honest delivery states;
- a security recheck with two new tests.

Result kinds: **PASS** (verified here) · **FAIL** · **BLOCKED** (cannot be done with what
exists, reason given) · **NOT RUN** (possible, but needs hardware that was not available).

## Final checklist

| Item | Status | Evidence |
| --- | --- | --- |
| App launches on a device | **NOT RUN** | No device or emulator. Robolectric workflow tests PASS (5/5), which is not a launch |
| Android ↔ Python | **NOT RUN** (physical) | JVM Kotlin node ↔ real Python node over localhost: `LiveInteropTest` PASS |
| Android ↔ Android | **NOT RUN** (physical) | Two JVM Kotlin nodes linked to each other and to a Python node over localhost: `LiveInteropTest` PASS |
| 4 devices without internet | **NOT RUN** | Harness and steps ready (configuration D) |
| Router-independent | **BLOCKED** | Wi-Fi Direct, Bluetooth, Wi-Fi Aware and Nearby are not implemented. The transport abstraction is ready for an adapter (TRANSPORT_ARCHITECTURE.md) |
| Multi-hop | **NOT RUN** (physical) | A-B-C-D simulation PASS (6 tests) |
| Physical partition recovery | **NOT RUN** | `device_harness.py partition` ready. Simulated recovery PASS |
| Per-node memory | **PASS** (laptop and JVM) / **NOT RUN** (phone) | MOBILE_MEMORY_REPORT.md |
| Battery | **NOT RUN** | BATTERY_PERFORMANCE_REPORT.md. Discovery is now adaptive (tested) |
| Security tests pass | **PASS** | Python 191/191 (incl. 12 authority, 11 membership), Kotlin 23/23 |
| Chennai demo | **PASS** (simulation) / **NOT RUN** (physical) | `scripts/chennai_drill.py` 10/10 checks |

## 1. Android readiness

| Requirement | Status | Notes |
| --- | --- | --- |
| Startup and onboarding | PASS (Robolectric) | `firstLaunchShowsOnboardingAndKeepsOneIdentity` |
| Permissions | Implemented; NOT RUN on device | Notification permission requested at start on Android 13+ (refusing it does not block the app); location only when the user asks for it, with a tap-the-map fallback if denied; camera through the QR scanner; FGS type permissions declared |
| Identity | PASS (Robolectric) | One identity across restarts. **Security fix:** `node.json` (the identity seed) is now excluded from cloud backup and device-to-device transfer (`data_extraction_rules.xml`, `backup_rules.xml`) |
| Join and approval | PASS (Robolectric + live interop) | `validCodeWaitsForApprovalThenOpensTheApp`; damaged codes give a clear message |
| Discovery | Implemented; NOT RUN | Adaptive beacons |
| Incident creation and persistence | PASS | `reportIsSavedLocallyMarkedUnsentAndSurvivesRestart` |
| Sync | PASS (JVM) | `LiveInteropTest` |
| Disconnect / reconnect | NOT RUN (physical) | `device_harness.py partition`; simulated PASS |
| Backgrounding | Implemented; NOT RUN | Foreground service; a refused start (Android 12+) is caught, shown and retried |
| Process kill and restart | PASS (JVM / Robolectric); NOT RUN on device | Restart keeps reports and role |
| Rotation | PASS (Robolectric) | Onboarding, report and resource forms, map panel and picked location all survive (`rememberSaveable`) |
| Battery saver | NOT RUN | Checklist L12 |
| Clear errors | PASS | Join-code messages; service-start warning in the top bar; honest "saved here / not sent yet" wording |
| 15 lint warnings investigated | PASS | 15 → 8. Fixed the reliability, security and accessibility items: backup rules, monochrome icon, unused resources, redundant orientation, `StaticFieldLeak` (justified suppression on the application context). The remaining 8 are version bumps (7) and the scanner's deliberate orientation (1). No blanket suppression |
| App-level tests | PASS | 5 shared tests (Robolectric, and instrumented on a device) |
| Test APK, checksum, instructions, ADB commands | PASS | ANDROID_DEVICE_TEST_GUIDE.md; APK SHA-256 `8a4443d6…1203` |

## 2. Physical configurations A–F

All **NOT RUN**, except E, which is **BLOCKED** (not implemented). The harness
(`scripts/device_harness.py`, 7 tests) measures delivery, partition recovery, connection time,
battery, temperature, memory and clock offset. It writes only `measured-physical` results and
refuses when no phone is attached (verified against the real `adb`: "No devices"). Plan:
PHYSICAL_DEVICE_TEST_PLAN.md (A–F, cases P1–P19). Report: MESH_NETWORK_TEST_REPORT.md.

## 3. Transport architecture — PASS

Implemented: TCP over any IP network, UDP multicast discovery, mDNS (Python), static peers.
Not implemented: Wi-Fi Direct, Wi-Fi Aware, Bluetooth, Nearby. The Kotlin core now has a
`Transport`/`Duplex` abstraction matching Python's, so the handshake runs over any carrier
(tested over pipes). Found and fixed: `TcpTransport.handles` would have claimed a Bluetooth-style
address. The evaluation, and the recommendation to add Bluetooth RFCOMM first, are in
TRANSPORT_ARCHITECTURE.md. Wi-Fi Direct is described as a single-hop star, not a mesh.

## 4. Multi-hop A-B-C-D — PASS (simulation) / NOT RUN (physical)

`tests/test_multihop.py` (6 tests): relay with no A–D link; relay node crash with
restart-from-disk delivery; disconnected groups that never claim delivery, then merge; ring plus
chord loops (stored once, no circulation); hop limit; unenrolled device refused and unable to
inject. Interrupted transfers and data mules are covered by existing tests. Simulation fix:
`MemoryTransport` now unregisters a stopped node. No guaranteed delivery is claimed without a
path. A's own delivery state shows only direct acknowledgements.

## 5. Mobile memory — PASS (laptop/JVM) / NOT RUN (phone)

Root cause of the 2.8 GB: four nodes in one process, each rebuilding its derived state from a
full in-memory list of signed Envelopes. Each also kept a per-write register history that was never read, and built a
whole-state JSON string to compute every digest. The fixes: streamed paged rebuild, removing the unread
history, streamed byte-identical digest with caching, a disk-backed Kotlin log, and compact Kotlin
registers. Results per node at 1k / 10k / 100k are in MOBILE_MEMORY_REPORT.md. The rerun aggregate
benchmark: 2,767 → 1,539 MB, 914 → 653 s at 100k. The signed history, durability and audit are
preserved. Nothing is deleted.

## 6. Energy — PASS (changes) / NOT RUN (measurement)

Discovery is adaptive (2 s → 15 s foreground, 30 s background once stable). The redial loop is
halved, the UI refreshes only while visible, and clock reservation and the unsent count are O(1).
The heartbeat is deliberately unchanged (12 s peer timeout on both sides). Android background
limits are documented. Battery drain was not measured (BATTERY_PERFORMANCE_REPORT.md).

## 7. Security — PASS

- Backdating rechecked, and the final model is documented (MEMBERSHIP_SECURITY_MODEL.md section 6).
- New tests: an uncertain owner's acceptance does **not** confirm a booking (held for review),
  and a backdated acceptance is rejected.
- Authentication runs inside the handshake on every carrier; tested over a non-socket carrier.
- Identity seed excluded from Android backups and device transfer.
- No cryptography changed or weakened.

## 8. Controlled Chennai drill — PASS (simulation) / NOT RUN (physical)

`scripts/chennai_drill.py` (5 synthetic devices) shows each report's states separately:
saved → acknowledged → relayed → delivered → unverified → confirmed. The author's own
view never claims delivery. A booking made during a partition is never shown as confirmed
before its crew accepts, both are flagged as contested after the merge, and a human settles
it. The volunteer crash loses nothing. `--physical` prints the same drill for real devices.

## Durability fix found during this work

The phone's journal: a crash mid-write left a torn last line, and the next appended line was
glued onto the fragment and lost at the next replay. That could include an own event that had
been fsync'd and acknowledged to the user as "saved". The log now ends a torn tail with a newline
before appending. Regression test: `tornLastLineDoesNotSwallowTheNextOwnEvent`.

## Test results (this machine)

| Suite | Result |
| --- | --- |
| Python (`pytest tests`) | **191 passed** |
| Kotlin core (`:nexus-core-kt:test`) | **23 passed**, including live interop |
| Android app unit tests (`:app:testDebugUnitTest`) | **5 passed** |
| Android lint | 0 errors, 8 warnings |
| Ruff (CI rule set E9, F63, F7, F82) | clean |
| Chennai drill (simulation) | 10/10 checks |

## Files added or changed in Phase 3

- Python: `core/nexus/graph/reducer.py`, `storage/store.py`, `node.py`, `security/authority.py`,
  `protocol/envelope.py`, `networking/transports.py`
- Kotlin core: `Envelope.kt`, `EventLog.kt`, `State.kt`, `SecureLink.kt`, `Node.kt`, `Identity.kt`, new `Transport.kt`
- App: `MainActivity.kt`, `Engine.kt`, `AndroidManifest.xml`, `build.gradle.kts`, `res/xml/*`,
  `res/mipmap-anydpi/ic_launcher.xml`, `themes.xml`, `src/sharedTest`, `src/test/resources`
- Tests: `tests/test_multihop.py`, `test_memory_paths.py`, `test_chennai_drill.py`,
  `test_device_harness.py`, additions to `test_authority.py`; Kotlin `MobileEfficiencyTest`,
  `RegisterTest`, `TransportTest`, `MemoryProfileTest`, `AppWorkflowTest`; a race fixed in `LiveInteropTest`
- Scripts: `scripts/device_harness.py`, `scripts/chennai_drill.py`, `benchmarks/memory_profile.py`
- Results: `benchmarks/results/memory_profile.json`, `memory_profile_kotlin.json`,
  `scale_phase3.json`, `chennai_drill_sim.json`
- Docs: this report, ANDROID_DEVICE_TEST_GUIDE, TRANSPORT_ARCHITECTURE, MESH_NETWORK_TEST_REPORT,
  MOBILE_MEMORY_REPORT, BATTERY_PERFORMANCE_REPORT; updated PHYSICAL_DEVICE_TEST_PLAN,
  RELEASE_READINESS, KNOWN_LIMITATIONS, MEMBERSHIP_SECURITY_MODEL, ANDROID_BUILD_GUIDE

Nothing was committed, pushed or published. No licence was chosen. No real data was used.

## What is needed to finish Phase 3

1. Two to four Android phones (ideally different vendors, at least one low-RAM) and a second laptop.
2. ANDROID_DEVICE_TEST_GUIDE.md: install, and run launch checklist L1–L13.
3. PHYSICAL_DEVICE_TEST_PLAN.md configurations A, B, C, D, F with the harness, then P14 (battery) and P17 (drill).
4. A decision on router-independent transport (recommended: Bluetooth RFCOMM adapter).
