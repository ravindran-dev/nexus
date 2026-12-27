# Sync performance report (Phase 2.1)

**Kind: measured-local.** All numbers come from one Linux machine with 4 CPUs (Python
3.13.18, SQLite 3.53.1). Four nodes run in **one Python process** and talk over
localhost TCP, with file-backed SQLite and `synchronous=FULL`. There is no radio, no
packet loss and no second machine. These numbers say nothing about phones or Wi-Fi.

Reproduce:

```bash
python benchmarks/run_all.py --scale 100,1000,10000,100000   # about 25 minutes
```

The script writes `benchmarks/results/scale.json` (environment, commit and dependency
versions included) and `SUMMARY.md`. The 10 000 events at 1 000/s and 3 000 steady runs are
always added to the requested sizes.

## 1. Targets

| Target | Result | Verdict |
| --- | --- | --- |
| 10 000 events through the 4-node chain in under 60 s | 53.7 s at the default per-peer limit of 200 events/s; 42.8 s at 1 000 events/s | **PASS** |
| Stretch: under 30 s | 42.8 s at best | **FAIL** (see section 5) |
| At least 70% fewer redundant transfers | 63 651 -> 12 redundant transfers at 10 000 events (-99.98%) | **PASS** |
| Benchmarks at 100, 1 000, 10 000 and 100 000 events | All four delivered in full | **PASS** |
| Burst and continuous traffic | Burst at every size; continuous 50 events/s from both ends for 60 s | **PASS** |
| No loss of durability | Still one fsync'd commit per event before it is offered; 0 lost writes in 10 SIGKILL trials (4 865 acknowledged) | **PASS** |
| No weaker cryptography | Every new event is still signature-checked at every node. Only a copy of an id the node already stored (and verified when storing it) is discarded without a second check; such a copy is never stored or relayed, and a forged copy reusing the id cannot replace the stored event | **PASS** |

## 2. Profiling: what was wrong

The Phase 2 baseline (Phase 2 code, same machine, saved before any Phase 2.1 change) took **294 s**
for a 10 000-event burst, received **93 651** events where 30 000 are necessary (3 links x
10 000), and used **22 513 bytes per event per link**.

Profiling the session layer showed three causes, in order of size:

1. **Anti-entropy repeated events that were still in flight.** A peer's summary, sent
   every 3 s, does not yet list events it is still processing. The sender answered that
   summary by sending the same events again, so each event crossed each link several
   times.
2. **The receiver dropped events over its rate limit.** Dropped events were requested
   again later, adding a second round of the same transfers.
3. **Every duplicate went the full ingest path** (parse, schema check, store lookup)
   before being discarded.

A second profile, run after the first fixes, found a fourth cost:

4. **`MAX(lamport)` scanned the whole events table** on every locally created event,
   because the column had no index. The cost grew with the log (3.2 s of a 39 s run at
   5 000 events).

## 3. Changes

| Change | File | Effect |
| --- | --- | --- |
| Per-session in-flight window (400 events) and set of ids the peer already holds | `core/nexus/sync/session.py` | Summaries no longer cause re-sends of events in flight. Unacknowledged events become eligible again after 10 s, so lost frames are still recovered |
| `missing_for(..., exclude=...)` scans metadata only and skips known ids | `core/nexus/storage/store.py` | Answers a summary without loading bodies it will not send |
| Receiver waits for rate-limit tokens instead of dropping | `core/nexus/sync/session.py`, `core/nexus/security/ratelimit.py` | Back-pressure goes through TCP; nothing is dropped and re-requested |
| Duplicate fast path in ingest | `core/nexus/sync/replica.py` | Known ids are discarded before parsing (19 246 -> 299 157 duplicate rejections/s) |
| Index on `events(lamport)` | `core/nexus/storage/store.py` | Constant-cost clock lookup when creating events; created by `CREATE INDEX IF NOT EXISTS` on open, so existing databases get it too |
| Configurable per-peer rate (`peer_event_rate`, `peer_event_burst`; defaults unchanged at 200/s, burst 600) | `core/nexus/node.py` | Lets the benchmark show where the limit is the bottleneck |
| Kotlin port of the window and exclude logic | `EventLog.kt`, `Session.kt` | Same behaviour on Android (compiled and interop-tested on the JVM only) |

Since 28 December 2026 the window also limits bytes and follows the speed of the link
(PROTOCOL_SPECIFICATION.md, section 7). Waiting reports, before and after: on localhost at full
speed, 8 000 crossed in 1.6 to 1.8 s and 1.4 to 1.6 s (Kotlin, three runs each) and 3 000 in
12.1 s and 12.1 s (Python, held by its rate limit, one run each); over a simulated 2 MB/s line with
20 ms delay each way, 3 000 crossed in 2.0 s and 1.9 s (Kotlin, one run each). Slow links:
`tests/test_slow_link.py`. The figures in section 4 are from before this change.

Regression tests: `tests/test_sync_flow_control.py` (a 1 200-event burst must stay within
5% of the minimum transfers; frames lost on the wire are sent again; a rate-limited
receiver loses nothing). The fault and property suites (`test_distributed_faults.py`,
`test_properties.py`) pass unchanged.

## 4. Results

### 4.1 Before and after, burst from A through A-B-C-D at 200 events/s per link

| Events | Converged, before | Converged, after | Transfers received (necessary) before | after | Bytes/event/link before | after |
| --- | --- | --- | --- | --- | --- | --- |
| 100 | 0.51 s | 0.51 s | 315 (300) | 312 (300) | 935 | 928 |
| 1 000 | 6.49 s | 3.89 s | 3 341 (3 000) | 3 012 (3 000) | 2 147 | 905 |
| 10 000 | 294.27 s | **53.67 s** | 93 651 (30 000) | **30 012** (30 000) | 22 513 | **918** |
| 100 000 | NOT RUN | **913.58 s** | - | 300 015 (300 000) | - | 906 |

`necessary` counts only the benchmark's own reports (3 x events). The 12-15 extra
transfers at each size are most likely the events each node exchanges at startup
(membership and status); they were not broken down further.

### 4.2 All runs (after)

| Run | Delivered to D | Converged | Latency A->D median / p95 | Create rate at A | Peak RSS (4 nodes, 1 process) | CPU |
| --- | --- | --- | --- | --- | --- | --- |
| 100 burst, 200/s | 100/100 | 0.51 s | 0.33 / 0.35 s | 784/s | 107 MB | 0.69 core |
| 1 000 burst, 200/s | 1 000/1 000 | 3.89 s | 1.9 / 2.3 s | 942/s | 107 MB | 0.65 core |
| 10 000 burst, 200/s | 10 000/10 000 | 53.67 s | 15.7 / 28.7 s | 504/s | 325 MB | 0.68 core |
| 100 000 burst, 200/s | 100 000/100 000 | 913.58 s | 225 / 513 s | 336/s | 2 767 MB | 0.88 core |
| 10 000 burst, 1 000/s | 10 000/10 000 | 42.79 s | 13.6 / 19.0 s | 521/s | 326 MB | 0.76 core |
| 3 000 steady (25/s from A and 25/s from D, 60 s) | 3 000/3 000 | 60.86 s | 1.1 / 5.9 ms | 50/s | 137 MB | 0.25 core |

> **Phase 3 update:** the 100 000-event run now peaks at 1,539 MB (was 2,767 MB) and converges in 653 s (was 914 s); one node alone peaks at 424 MB. Root cause and fixes: MOBILE_MEMORY_REPORT.md.

No run dropped an event to rate limiting (`dropped_by_rate_limit` = 0 everywhere).

Steady traffic is the realistic case: reports reached the far end of the chain in about
1 ms (median), and the system was idle three quarters of the time.

### 4.3 Run-to-run variation

The 10 000-event, 200/s burst ran three times after the flow-control change:

| Run | Converged | Note |
| --- | --- | --- |
| 1 | 61.89 s | Before the `lamport` index; other work ran on the same machine |
| 2 (profile) | - | 5 000 events under cProfile, used to find the index problem |
| 3 | 53.67 s | With the index; this report's numbers |

Expect a few seconds of variation between runs on a shared machine.

## 5. Why the stretch target was not met

At 200 events/s per link, draining 10 000 events through one link takes at least 50 s,
so the default limit alone rules out 30 s. Even at 1 000/s, the run took 42.8 s because:

- **All four nodes share one Python process and one CPU core** in the benchmark, so
  creating, signing, verifying and storing at four nodes compete for the same core. On
  real devices each node has its own CPU.
- **Each event is committed with an fsync** before it is offered to peers. This is the
  durability guarantee (FR-02) and was kept on purpose.
- **Every hop verifies the Ed25519 signature again** (about 8 900 verifications/s on
  this machine), which is also kept on purpose.

Raising the default rate limit would make the number look better, but the limit protects
devices from a flooding peer. It stays at 200/s until it can be tuned on real phones.

## 6. 100 000 events

The 100 000-event burst was delivered in full and every node ended with identical state
digests, but:

- it took 15 minutes;
- the benchmark process (4 nodes) peaked at **2.8 GB** RSS, about 0.7 GB per node, which
  is too much for many phones. The memory was not profiled; likely contributors are the
  in-memory reduced state, the reducer's full rebuilds and the per-session sets of known
  ids (capped at 200 000 per session);
- 100 000 is far beyond a realistic burst for one area.

This is a measurement, not a target: NEXUS is not ready for 100 000-event logs on phones.
Pruning or compaction does not exist yet (KNOWN_LIMITATIONS.md).

## 7. What these numbers do not show

- Real Wi-Fi: loss, latency, contention and range are absent on localhost.
- Phones: the Android app has not been built in this environment, and no device was
  measured (PHYSICAL_DEVICE_TEST_PLAN.md, status NOT RUN).
- Separate machines: four processes or four devices would not share one CPU.
