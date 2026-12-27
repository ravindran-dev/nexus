# NEXUS Phase 2: completion report

Date: 2026-12-20. Base commit `657b16a`. **All changes are uncommitted and nothing has been
pushed.** Results: PASS, FAIL, BLOCKED or NOT RUN, each tied to evidence in the repository.

## 1. Summary

The Phase 2 goal was to validate and harden the prototype. Three issues from the Phase 1
review are fixed and tested: certificate expiry, the open local API, and revocation
semantics (reviewed and kept). Testing found and fixed two further real bugs:

- an anti-entropy livelock after interrupted transfers;
- a sequence gap left by a failed write.

The Python suite grew from 68 to **125 tests, all passing**.

Not done in this environment:

- **Kotlin/Android build: BLOCKED.** Maven Central returned 429 and `dl.google.com` is not
  allowed here.
- **Physical devices: NOT RUN.**
- **100 000-event run: NOT RUN.**

The 10 000-event burst exposed heavy duplicate traffic. NEXUS remains a prototype, not
certified for emergency use.

## 2. Research basis

- Local API attacks (DNS rebinding, CSRF to localhost):
  [GitHub Security Lab](https://github.blog/security/localhost-dangers-cors-and-dns-rebinding/),
  [NCC Group Singularity](https://github.com/nccgroup/singularity/wiki/Preventing-DNS-Rebinding-Attacks),
  [MCP transport security (Host/Origin validation)](https://py.sdk.modelcontextprotocol.io/v2/api/mcp/server/transport_security/).
  Applied as: Host allow-list, Origin check, non-simple request requirement, and WebSocket
  auth by first message.
- Certificates without a trusted clock:
  [IETF DTN PKI draft](https://datatracker.ietf.org/doc/draft-viswanathan-dtnwg-pkdn/),
  [arXiv 2408.10963](https://arxiv.org/pdf/2408.10963v5). Applied as: judge validity at the
  signed creation time, and hold events (instead of dropping them) so later renewals can
  release them.
- CRDT and convergence testing:
  [CRDT coordination lesson](https://jepemo.github.io/lessons/crdts-and-coordination-avoidance/019.html),
  [arXiv 1905.05684](https://arxiv.org/pdf/1905.05684). Applied as: seeded property tests for
  order independence, idempotency and conflict preservation.
- Dashboard colour:
  [Esri, dashboard colours](https://www.esri.com/arcgis-blog/products/ops-dashboard/decision-support/choosing-the-right-colors-for-your-dashboard),
  [NHS Scotland status palette](https://www.turasdesignsystem.nhs.scot/design/data-visualisation/status-palette/),
  [Missouri accessible data-viz palette](https://at.mo.gov/wp-content/uploads/data-viz-accessible-color-palette.pdf).
  Applied as: neutral base, one accent, at most 7 hues, status colour always paired with a
  text label, and contrast of at least 4.5:1 for text and 3:1 for UI elements.

## 3. Phase 2A: security and correctness fixes

| Requirement | Result | Evidence |
| --- | --- | --- |
| Certificate expiry enforced, Python, clock-independent | PASS | `test_membership_validity.py` (11) |
| Historical events valid after expiry; delayed delivery | PASS | same |
| Renewal (manual + admin auto), any arrival order | PASS | same |
| Backdating | PARTIAL: detected (`time_anomalies`), not preventable offline | same; THREAT_MODEL.md |
| Certificate expiry, Kotlin | NOT RUN (written, not compiled) | `Membership.kt`, `Replica.kt`, `State.kt` |
| Host / Origin / CSRF / multipart / WebSocket auth / token length / token not in URL | PASS | `test_gateway_security.py` (15) |
| Accidental publication of located observations | PASS (location required) | same |
| Revocation semantics | PASS (reviewed: refusal intended, history preserved) | `test_revocation_keeps_history_and_blocks_new_events` |

## 4. Phase 2B: distributed testing

| Requirement | Result | Evidence |
| --- | --- | --- |
| 2, 4, 8 node chains | PASS | `test_distributed_faults.py` |
| 16 node chain | FAIL by design: hop limit 8 stops relay at node 8; documented | `test_hop_limit_bounds_relay_in_a_16_node_chain` |
| 32 nodes, sparse random topology | PASS | same file |
| Partition with concurrent conflict | PASS | same file |
| Interrupted sync, push overflow, delayed certificate | PASS (after the livelock fix) | same file |
| Property-based tests | PASS (6 properties × 40 seeded examples) | `test_properties.py` |

## 5. Phase 2C: allocation safety

PASS on all 9 tests in `test_allocation_safety.py`:

- partitioned double booking becomes `contested` everywhere;
- resolution is recorded;
- only the owner can confirm;
- approval guards apply;
- wrong type, excess and unknown resource are flagged;
- stale and unavailable resources are excluded;
- infeasible routes are reported;
- mincost is never worse than greedy;
- results do not depend on order.

Benchmark: mincost 9 better, 41 equal, 0 worse over 50 cases, 0 constraint violations.
The old SUMMARY.md said "1 worse"; its JSON did not. The summary is now regenerated.

## 6. Phase 2D: persistence

| Requirement | Result |
| --- | --- |
| SIGKILL durability | PASS: 4 445 acknowledged, 0 lost, 10 trials (before: 4 505 / 0) |
| Interrupted writes, full storage (no seq gap) | PASS |
| Corruption and tamper detection | PASS (`quick_check` at open, `nexus verify`) |
| Backup / restore | PASS (`nexus backup`) |
| SOS reports preserved and sent first | PASS |
| Schema migration | NOT RUN: no versioning mechanism exists (limitation) |

## 7. Phase 2E: benchmarks

Reproduced, with commit, environment, dependencies and seeds recorded. See
BENCHMARK_REPORT.md. Before vs after: latency and recovery unchanged within noise;
create throughput down 17% (expiry check plus atomic transaction).

| Scale run | Result |
| --- | --- |
| 100 events | PASS: all delivered, 0.5 s |
| 1 000 events | PASS: all delivered, 6.5 s |
| 10 000 events | PASS for delivery, but 294 s and 63 639 duplicates: performance finding |
| 100 000 events | NOT RUN |

Held-out deduplication: mean F1 0.921 (P 0.979, R 0.870), compared with 0.943 on the
tuning seed.

## 8. Phase 2F: Android / Kotlin

BLOCKED. `:nexus-core-kt:test` failed to resolve `bcprov-jdk18on:1.79`: Maven Central
returned 429, and `dl.google.com` gave a 403 from the proxy. `:app` needs `dl.google.com`.
Actual transport status from code: TCP + UDP multicast on Wi-Fi/hotspot only. There is no
Wi-Fi Direct, Bluetooth or Nearby code.

## 9. Phase 2G: offline audit

PASS:

- the dashboard loads no CDN, font or tile;
- the map uses bundled OSM data;
- core operation needs no cloud service;
- the Android manifest's INTERNET permission is used only for LAN sockets.

Without a router or hotspot, devices cannot connect (limitation).

## 10. Phase 2H: documentation and CI

The documentation is written:

- the ten required files: IMPLEMENTATION_STATUS, THREAT_MODEL, SECURITY_AUDIT,
  PROTOCOL_SPECIFICATION, RESOURCE_ALLOCATION_RULES, TEST_MATRIX, BENCHMARK_REPORT,
  PHYSICAL_DEVICE_TEST_PLAN, KNOWN_LIMITATIONS, RELEASE_READINESS;
- an updated HANDOFF.md;
- this report.

CI (`.github/workflows/ci.yml`) is written and its YAML parses, but it has **NOT RUN** on
GitHub. It covers:

- ruff errors, plus a format check that is advisory (24 files were unformatted before
  Phase 2);
- pytest on Python 3.11 and 3.13;
- pip-audit;
- quick benchmarks;
- the Kotlin core;
- the Android app.

The license is not chosen: it is a release blocker for the owner.

## 11. Phase 2I: Chennai simulation

PASS. `scripts/simulate_chennai.py` covers 4 devices, duplicates, partition, a conflicting
reservation, resolution, owner confirmation, unauthorised events, and a restart from disk.
All 10 checks pass in 5.1 s; results are in `benchmarks/results/chennai_simulation.json`.
The physical test protocol is written and marked NOT RUN.

## 12. Dashboard (requested visual refresh)

The restyle uses a graphite neutral base with a signal-teal accent and **no purple**:

- the AI badge is now neutral steel with an "AI" tag;
- the route line is teal;
- map colours follow the light or dark theme through CSS variables.

The dashboard also gained assignment confirmation badges (Proposed, Awaiting owner,
Contested, Confirmed, Cancelled), a Bookings table, and an "Accept for my team" button for
the resource owner. It was checked with Playwright in both themes, with no console errors.

The screenshots in `docs/screenshots/` were not replaced; they show the older style.

## 13. Problems found and not fixed

| # | Problem | Status |
| --- | --- | --- |
| 1 | Burst duplicate traffic (10 000 events) | Documented; fix before field trials |
| 2 | `scripts/demo_scenario.py` fails at step 5: `--seed-scenario` was removed in `fc69c34` | Pre-existing FAIL; documented |
| 3 | Kotlin parity for confirmation states, conflicts, digest | Documented |
| 4 | No schema versioning | Documented |
| 5 | 10 unused imports, 24 unformatted files (pre-existing) | Left alone (unrelated) |

## 14. Status of changes

- Nothing is committed or pushed; every change is in the working tree for review.
- No release was published, and no remote was changed.
- No Twilio, Jira, Cognizant or LoRa work was done.
- Benchmark results in `benchmarks/results/` were regenerated, and the old ones replaced.
- `benchmarks/results/demo_run.json` is unchanged.
