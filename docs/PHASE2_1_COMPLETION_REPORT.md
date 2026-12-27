# Phase 2.1 completion report: performance, reliability and release hardening

Date: 2026-12-20. Base commit `657b16a`. **All changes are uncommitted**, together with
the uncommitted Phase 2 work, and are left for review. Nothing was committed, pushed or
published.

## Verdict

**Phase 2.1 is not complete.** The Android app now builds and passes lint, but it has
**never run**: this machine has no KVM for an emulator and no phone, so runtime validation
of the app is **BLOCKED**. Physical-device testing is **NOT RUN**. The stretch sync target
(10 000 events under 30 s) was **not met**. Everything else that could run here passed.

Classification used: **PASS** (ran and met the requirement), **FAIL** (ran and did not
meet it), **BLOCKED** (could not run here, with the reason), **NOT RUN** (not attempted,
with the reason). Nothing tested only on localhost is claimed as mesh or field
validation.

## 1. Requirement status

| # | Requirement | Status | Evidence |
| --- | --- | --- | --- |
| 1a | Profile sync before optimising | PASS | Two cProfile passes; causes in SYNC_PERFORMANCE_REPORT.md section 2 |
| 1b | 10 000 events under 60 s | PASS | 53.7 s at the default 200 events/s per link; 42.8 s at 1 000/s |
| 1c | Stretch: under 30 s | **FAIL** | Best 42.8 s. Limited by one shared CPU core in the benchmark, per-event fsync and per-hop signature checks, all kept on purpose |
| 1d | At least 70% fewer redundant transfers | PASS | 63 651 -> 12 at 10 000 events (-99.98%); bytes per event per link 22 513 -> 918 |
| 1e | 100 / 1 000 / 10 000 / 100 000 events, burst and continuous | PASS | All delivered in full; 100 000 in 914 s (2.8 GB RSS for 4 nodes: too much for phones, documented) |
| 2 | Reproducible before/after benchmarks | PASS | `benchmarks/run_all.py`; results record commit, dirty tree, dependency versions; Phase 2 baseline kept for comparison |
| 3a | Membership expiry: no wall-clock divergence | PASS | Decisions use only signed events; `test_authority.py::test_classification_is_order_independent`; `test_membership_validity.py` clock-independence tests |
| 3b | Signed checkpoints and trusted time | PASS | Admin checkpoints (capability adverts referencing members' latest events) every 10 minutes; trusted time = newest admin signature |
| 3c | Authorisation epochs | PASS, with a note | Implemented as certificate validity windows (grant or renewal = one epoch, `valid_until`) plus revocation by `max_valid_seq`. There is no separate numbered epoch counter |
| 3d | Explicit uncertainty states | PASS | `valid`, `uncertain`, `backdated` per author and event, shown in the dashboard |
| 3e | Uncertain devices cannot silently confirm privileged operations | PASS | Approvals, cancellations, resolutions, tombstones, unlinks, status changes and owner acceptances are held for review |
| 3f | Their observations preserved for review | PASS | Kept, marked uncertain, not counted as corroboration |
| 3g | Python and Kotlin tests | PASS | Python `test_authority.py` (10); Kotlin `AuthorityTest` (7, JVM) |
| 3h | Limits documented | PASS | MEMBERSHIP_SECURITY_MODEL.md section on limits |
| 4 | API security re-test | PASS | `test_gateway_security.py` (15) and `test_api_security_retest.py` (18). One defect found and fixed (section 3) |
| 5 | Demo: one command, synthetic, 4 processes, duplicates, conflicts, invalid signatures, partition/recovery, restart/persistence, cleanup, regression test | PASS | `python scripts/demo_scenario.py`: 12/12 checks in about 6 s; `tests/test_demo.py` |
| 6a | Kotlin core compiles and passes tests | PASS | 13/13 on the JVM, including a live run against a Python node |
| 6b | Android app builds | PASS | `:app:assembleDebug` after `dl.google.com` was allowed for this repository's environment (user-approved); SDK from Google, checksum verified |
| 6c | Android lint | PASS | `:app:lintDebug`: 0 errors, 15 warnings; one pre-existing error fixed in `MainActivity.kt` |
| 6d | Android app runs | **BLOCKED** | No KVM (no emulator) and no device; the app has no tests of its own |
| 6e | No insecure mirrors, TLS not disabled | PASS | Only official Google hosts (Maven Central mirror via a local, uncommitted init script; `dl.google.com`); TLS verification on |
| 7a | False positive and negative analysis, hard cases | PASS | `benchmarks/dedup_eval.py`; section 4 |
| 7b | Train / validation / test, no tuning on test | PASS | Seeds 11-15 / 21-25 / 101-505; changes chosen on validation, test scored once |
| 7c | Avoid false merges first | PASS | Test-split precision 0.892 -> 0.995 with 10% poor GPS |
| 7d | Calibration checked; "evidence score" if uncalibrated | PASS | ECE 0.083, Brier 0.031: not calibrated, renamed "evidence score" in the UI and docs |
| 7e | Tamil/English text | PASS (by design) | The detector reads no free text, so language cannot change a score (`dedup_eval.json`, `text`) |
| 8 | Allocation lifecycle and listed edge cases | PASS | `test_allocation_lifecycle.py` (13); RESOURCE_ALLOCATION_RULES.md |
| 9a | Dashboard refinements (section 5) | PASS | Screenshots in `docs/screenshots/` taken from the running dashboard |
| 9b | Distance/ETA mismatch fixed | PASS | `test_allocation_lifecycle.py::test_recommendation_badge_and_rationale_quote_the_same_numbers` |
| 9c | Assistive-technology test | NOT RUN | No screen reader available here; keyboard and labels done |
| 10 | Physical-device test package | PASS (package written) | PHYSICAL_DEVICE_TEST_PLAN.md and `docs/templates/physical_test_record.csv` |
| 10b | Physical-device tests themselves | NOT RUN | No hardware; every case marked NOT RUN |
| 11 | Engineering rules | PASS | No new integrations, no fake networking or AI, no fabricated numbers, crypto and durability unchanged, no automatic conflict resolution, no cloud dependency, no license chosen, nothing committed |
| 12 | Full regression suite | PASS | Python 170/170; Kotlin 13/13; ruff lint clean; Android lint 0 errors |

## 2. Before and after

### Sync (4-node chain, localhost, one process; SYNC_PERFORMANCE_REPORT.md)

| Measure | Phase 2 | Phase 2.1 |
| --- | --- | --- |
| 10 000-event burst, converged | 294.3 s | 53.7 s (200/s), 42.8 s (1 000/s) |
| Transfers received for 30 000 necessary | 93 651 | 30 012 |
| Bytes per event per link | 22 513 | 918 |
| 100 000-event burst | not run | delivered, 913.6 s |
| Duplicate rejections per second | 19 246 | 299 157 |
| Steady 50 events/s, latency to far end (median) | not measured | 1.1 ms |
| Acknowledged writes lost after SIGKILL (10 trials) | 0 | 0 (4 865 writes) |

### Duplicate detection (synthetic data, test split, scored once)

| Data | Precision | Recall | F1 |
| --- | --- | --- | --- |
| Clean GPS, after (F1 unchanged from before) | 0.993 | 0.894 | 0.941 |
| 10% poor GPS, before | 0.892 | 0.834 | 0.862 |
| 10% poor GPS, after | **0.995** | 0.742 | 0.849 |

The change trades recall for precision on purpose: a missed duplicate costs a coordinator
one extra look; a false merge can hide a second emergency.

## 3. Security fixes and re-test

| Finding | Severity | Fix | Test |
| --- | --- | --- | --- |
| An observer could call vision detect with `publish=true`; the role error escaped as HTTP 500 instead of a clean refusal | Medium (error handling; nothing was published) | Role checked before running the detector; 403 | `test_observer_cannot_publish_detections` (with a real ONNX test model, so the path really runs) |
| A device whose certificate expired while offline could backdate privileged actions | High (design gap documented in Phase 2) | Authority classification; held for review | `test_authority.py`, `AuthorityTest.kt` |
| A cancellation racing an owner acceptance looked settled | Medium (safety) | `cancel_after_owner_accept` conflict | `test_allocation_lifecycle.py` |

Re-tested without finding new problems: cross-origin requests and CSRF (form, plain,
multipart), DNS rebinding and `Host` checks, WebSocket authentication, tokens in URLs,
malformed tokens, tokens in logs, responses and the audit log, membership administration
from non-admin devices, fault injection outside demo mode, and legitimate clients (the
dashboard and the API with a valid token).

## 4. Incident intelligence

Hard cases (validation seeds, `benchmarks/results/dedup_eval.json`):

| Case | Result | Meaning |
| --- | --- | --- |
| Same place, different incident, same time | 161 suggested as possible duplicates | Inherent: location and time cannot separate them. Suggestions only; a person decides; never merged automatically |
| Same place, same category, 15 minutes to 6 hours later | 1 suggested | Time decay works |
| Neighbouring incidents, poor or no GPS | 0 false suggestions (329 before the change) | The uncertainty cap and vague-location penalty work |
| Same incident, one poor GPS fix | 51 of 200 found | The cost of the change; documented |
| Same phone sends a report twice | 200 of 200 found, marked "same device: not independent" | Copies never count as corroboration |
| Contradictory reports | Not a duplicate question | A contradicting report lowers the evidence score and flags the incident (`test_intelligence.py::test_contradiction_lowers_confidence_and_flags`); contradictory road reports raise a conflict |

Calibration (validation): scores of 0.9-1.0 were all true duplicates, but 0.6-0.7 only
65%. ECE 0.083, so the number is an **evidence score**, not a probability.

All data is synthetic. Real-world accuracy is unknown until there is labelled drill data.

## 5. Dashboard

Changes (`core/nexus/gateway/static/`, API fields in `core/nexus/gateway/app.py`):

- **Status tiles** instead of text: Critical, No resource, Decide, Awaiting owner,
  Resources free, Network. Each opens the relevant view.
- **Alert hierarchy:** "N need a decision" pill, critical ring on the map, "Act now"
  group in the list, severity number badges.
- **Delivery state** for this device's reports, kept separate from verification and
  booking: *Saved here*, *Relayed*, *Received by responder*, *Acknowledged*. A locally
  saved SOS never reads as received.
- **Verification and booking labels:** Unverified, Corroborated, Confirmed, Contested.
- **Freshness:** "data as of" time, last change per incident, stale resources outlined.
- **Ownership and authority:** owner shown on resources; reports from devices with
  uncertain authority drawn dashed and labelled; held actions listed in Coordination.
- **Map:** distinct shapes for critical, contested and stale items; layer toggles
  (road reports, flood-prone areas, routes, GPS accuracy) remembered locally.
- **Keyboard:** 1-9 switch views, N new report, R resource, Esc, +/-/0 map zoom, ? help;
  markers and rows are focusable with labels.
- **Responsive:** tiles reflow 6 -> 3 -> 2 columns; top bar wraps on phones; no
  horizontal scrolling at 390 px.
- **Lightweight:** no new libraries, fonts or animations; the graphite and teal palette
  is kept, with muted text lightened in the dark theme for contrast.

Screenshots (from the running dashboard with synthetic data): `map.png`,
`report-detail.png`, `incidents.png`, `coordination.png`, `map-light.png`,
`coordination-light.png`, `mobile-map.png`, `keyboard-help.png`,
`map-partitioned-node.png`. The devices, resources, security, sync and join screenshots
still show the Phase 2 layout.

## 6. Tests

| Suite | Result |
| --- | --- |
| Python (`pytest`) | **170 passed**, 0 failed (125 before Phase 2.1) |
| New in 2.1 | `test_sync_flow_control.py` 3, `test_authority.py` 10, `test_allocation_lifecycle.py` 13, `test_api_security_retest.py` 18, `test_demo.py` 1 |
| Kotlin `:nexus-core-kt:test` | **13 passed** (AuthorityTest 7, InteropTest 4, LiveInteropTest 2) |
| Android `:app:assembleDebug` | **PASS** (debug APK, SHA-256 `cf2767d2...fba42`) |
| Android `:app:lintDebug` | **PASS** (0 errors, 15 warnings) |
| Android app on emulator or device | **BLOCKED** (no KVM, no device) |
| `ruff check --select E9,F63,F7,F82` | clean |
| `ruff format --check` | not clean (the code base was never formatted; the CI step is report-only) |

## 7. Files changed in Phase 2.1

Python: `core/nexus/sync/session.py`, `core/nexus/sync/replica.py`,
`core/nexus/storage/store.py`, `core/nexus/security/ratelimit.py`,
`core/nexus/security/authority.py` (new), `core/nexus/graph/reducer.py`,
`core/nexus/intelligence/verification.py`, `core/nexus/optimization/allocator.py`,
`core/nexus/node.py`, `core/nexus/gateway/app.py`.

Dashboard: `core/nexus/gateway/static/app.js`, `app.css`, `index.html`.

Kotlin: `EventLog.kt`, `Session.kt`, `State.kt`, `Authority.kt` (new),
`AuthorityTest.kt` (new); Android app: `MainActivity.kt` (one-line lint fix).

Scripts and benchmarks: `scripts/demo_scenario.py` (rewritten), `benchmarks/run_all.py`,
`benchmarks/dedup_eval.py` (new), `benchmarks/results/*`.

Tests: the five files listed in section 6.

Docs: this report, SYNC_PERFORMANCE_REPORT.md, MEMBERSHIP_SECURITY_MODEL.md,
DEMO_GUIDE.md, ANDROID_BUILD_GUIDE.md (new); RESOURCE_ALLOCATION_RULES.md,
PHYSICAL_DEVICE_TEST_PLAN.md, KNOWN_LIMITATIONS.md, IMPLEMENTATION_STATUS.md,
RELEASE_READINESS.md, TEST_MATRIX.md, BENCHMARK_REPORT.md (updated);
`docs/templates/physical_test_record.csv`; `docs/screenshots/`.

## 8. Risks

- **Honest devices offline past expiry** have their privileged actions held until a
  coordinator reviews them. This is deliberate, but it adds work during an operation.
- **Collusion:** two members, or a compromised administrator, can still anchor backdated
  events (MEMBERSHIP_SECURITY_MODEL.md).
- **Memory at large logs:** 0.7 GB per node at 100 000 events.
- **Duplicate recall dropped** for reports with one poor GPS fix (more duplicates left
  for people to link).
- **Benchmarks are localhost only.** Real Wi-Fi will be slower and lossy.

## 9. Blocked items and how to clear them

| Item | Blocker | How to clear |
| --- | --- | --- |
| Android app at runtime | No KVM, no device | Run on a phone or a KVM-capable machine with an emulator; then PHYSICAL_DEVICE_TEST_PLAN.md |
| Physical devices | No hardware | Run PHYSICAL_DEVICE_TEST_PLAN.md |
| CI on GitHub | Nothing pushed (by instruction) | Owner pushes when ready |
| License | Owner decision | Owner chooses; not chosen here |
