# Implementation status

As of 2026-12-20 (Phase 2.1). Statuses:
- **Done:** implemented and tested.
- **Partial:** works, with stated gaps.
- **Untested:** code exists, never run.
- **Not started**
- **Out of scope**

| Area | Python core | Kotlin core / Android | Notes |
| --- | --- | --- | --- |
| Envelope, canonical JSON, signatures | Done | Done (Phase 1 tests) | Shared interop vectors |
| Membership, roles, revocation | Done | Done (Phase 1) | |
| Certificate expiry + renewal | Done | Done (compiled, interop-tested) | Judged on signed `created_at`, cross-checked by authority evidence |
| Authority classification (valid / uncertain / backdated) | Done | Done (7 JVM tests) | MEMBERSHIP_SECURITY_MODEL.md; Kotlin does not hold owner acceptances |
| Admin checkpoints (trusted-time anchors) | Done | Not started | Sent by the admin's renewal loop every 10 minutes |
| Admin auto-renewal | Done | Not started | Renews 7 days before expiry |
| Secure link (SIGMA-style) | Done, not formally analysed | Done (Phase 1) | Replace with Noise XX before deployment |
| Sync: push + anti-entropy | Done | Done | Phase 2.1 flow control: in-flight window, no redundant re-sends (SYNC_PERFORMANCE_REPORT.md); messages sized to the speed of the link |
| Summary `ranges` (gap-exact anti-entropy) | Done | Done (compiled, interop-tested) | Fixes a livelock found in Phase 2 |
| Storage: atomic seq + insert, integrity check, backup | Done | Not started | `nexus backup`, `nexus verify` |
| Schema versioning / migration | Not started | Not started | |
| Reducer, conflicts | Done | Partial | Kotlin lacks the new conflict kinds and `state_digest` |
| Assignment lifecycle (owner acceptance, completed, cancel race) | Done | Not started | Android app shows raw state; RESOURCE_ALLOCATION_RULES.md |
| Timestamp anomaly detection | Done | Not started | |
| Duplicate detection, evidence score | Done | Not started | Phase 2.1: GPS-uncertainty cap; train/validation/test evaluation (`benchmarks/dedup_eval.py`). AI detections never count as verification |
| Allocation (greedy, min-cost flow) | Done | Not started | Recommendations only |
| Routing (OSM Velachery roads, offline) | Done | Not started | Boats may cross "blocked" segments |
| Dashboard API security (`RequestGuard`) | Done | n/a | |
| Dashboard UI | Done | n/a | Phase 2.1: status tiles, delivery states, contested and authority warnings, layer toggles, keyboard navigation, mobile layout |
| Android app (TCP + UDP multicast) | n/a | Partial: debug APK builds, lint clean of errors; never run on a device | No Wi-Fi Direct; ANDROID_BUILD_GUIDE.md |
| Bluetooth between paired phones (RFCOMM) | Not started | Untested: built, not yet tested between real phones | Logic tested on the JVM over in-memory pipes (`RfcommTest`, 16 tests); TRANSPORT_ARCHITECTURE.md section 6 |
| Edge vision adapter (ONNX) | Done, synthetic model only | Not started | No bundled weights |
| Chennai simulation | Done | n/a | `scripts/simulate_chennai.py` |
| Demo `scripts/demo_scenario.py` | Done (rewritten in Phase 2.1) | n/a | 4 separate processes, 12 checks; DEMO_GUIDE.md; regression test `test_demo.py` |
| CI workflow | Written, not yet run on GitHub | Written | `.github/workflows/ci.yml` |
| Physical device testing | Not started | Not started | Plan, recording sheet and a 30-minute first test (PHONE-TEST-30-MIN.md) written; all NOT RUN |
| Twilio, Jira, Cognizant, LoRa integrations | Out of scope | | |
| License | Done | | MIT; map data ODbL 1.0 |

Details: TEST_MATRIX.md, BENCHMARK_REPORT.md, KNOWN_LIMITATIONS.md.
