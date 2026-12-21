# Release readiness

**Verdict: not ready for release, and not suitable for real emergency use.** NEXUS 0.1.0
is a research prototype. It may be shown as a demo with synthetic data, clearly labelled as
such. Phase 3 prepared the app, harness and documents for device testing. No device test has
been run.

## Blockers

| # | Blocker | Owner | How to clear |
| --- | --- | --- | --- |
| B1 | No license file | Repository owner | Choose a license (an owner decision, not made here). Check dependency licences (OR-Tools Apache-2.0, OSM data ODbL attribution). MicroDet weights are GPL-3.0 and are not bundled. |
| B2 | The Android app has **never run on a device or emulator**. Since Phase 3 it has 5 workflow tests (Robolectric, and the same tests as instrumented tests) and a test-ready debug APK | Engineering | ANDROID_DEVICE_TEST_GUIDE.md: launch checklist L1–L13 on at least two Android versions |
| B3 | No physical mesh test: configurations A–F all NOT RUN | Engineering + field team | PHYSICAL_DEVICE_TEST_PLAN.md with `scripts/device_harness.py` |
| ~~B4~~ | Cleared in Phase 2.1: 10 000-event burst 294 s -> 53.7 s | | |
| B5 | Handshake not formally analysed | Security | Adopt a reviewed Noise XX implementation, or have it reviewed independently |
| ~~B6~~ | Cleared in Phase 2.1: demo rewritten, regression-tested | | |
| B7 | Battery drain, Doze and vendor battery-manager behaviour unmeasured | Engineering | Case P14; BATTERY_PERFORMANCE_REPORT.md section 4 |

## Should fix before field trials

- Router-independent transport (Bluetooth RFCOMM first; TRANSPORT_ARCHITECTURE.md).
- Incremental state fold (the full rebuild is ~4 s at 100k events on a laptop).
- Negotiated heartbeat interval, so phones can slow down in the background.
- Schema versioning and migration (`PRAGMA user_version`).
- Kotlin parity: assignment confirmation, owner acceptance, new conflict kinds, `state_digest`, admin checkpoints.
- Hardware-backed key storage on Android.
- Multi-admin or recovery plan for losing the admin device.
- Accessibility test with assistive technology.

## Ready (verified on this machine)

- Python core: **191/191** tests pass, including the Phase 3 multi-hop, memory-path, drill
  and owner-authority tests.
- Kotlin core: **23/23** JVM tests pass, including live Python↔Kotlin interop, the transport
  abstraction, disk-backed log, torn-journal recovery and compact registers.
- Android app: 5/5 workflow tests (Robolectric); lint 0 errors, 8 warnings (dependency
  versions and one documented orientation override); debug APK and test APK build.
- Memory: 100 000 events peak 424 MB per Python node (was 1,141 MB); Kotlin core ~125 MB of
  JVM heap (MOBILE_MEMORY_REPORT.md).
- Offline operation: no cloud service, CDN, remote font or map tile needed (audited in Phase 2).
- Dependency audit: `pip-audit` clean on 2026-12-20 (not re-run in Phase 3).

## Release checklist (when blockers are cleared)

1. All CI jobs green on the release commit (`ruff format --check core tests` currently fails: 34 files already unformatted at the base commit plus 12 added in Phases 2–2.1; Phase 3 files are formatted).
2. Benchmarks re-run on that commit; `BENCHMARK_REPORT.md` updated.
3. Physical test plan executed; harness result files attached.
4. License added; third-party notices listed.
5. Version bumped; CHANGELOG written.
6. Release notes state: prototype, not certified, use official emergency channels.
