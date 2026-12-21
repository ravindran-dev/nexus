# Benchmark report (Phase 2E)

Run: 2026-12-20, `python benchmarks/run_all.py` (full mode, scale 100,1000,10000).
Raw results: `benchmarks/results/*.json` and `SUMMARY.md`. Each JSON file records the
commit, working-tree state, Python, SQLite and library versions, and seeds.

| Item | Value |
| --- | --- |
| Commit | `657b16a` plus uncommitted Phase 2 changes ("working_tree: modified") |
| Machine | Linux x86_64 cloud container, 4 vCPU, Python 3.13.18, SQLite 3.53.1 |
| Libraries | cryptography 51.0.1, ortools 9.15, scipy 1.18.1, numpy 2.5.5, fastapi 0.168.3 |

**Scope.** Every number is measured on one machine over localhost TCP or in-process links.
None of it says anything about radio range, packet loss, phones, batteries or real
networks. Synthetic data throughout.

## 1. Before vs after Phase 2

"Before" is the committed `benchmarks/results` at `657b16a`; "after" is this run.

| Metric | Before | After | Note |
| --- | --- | --- | --- |
| Delivery, 10 × 50 events, 3-hop chain | 500/500 | 500/500 | |
| 1-hop latency, median / p95 | 0.91 / 1.09 ms | 0.88 / 1.07 ms | noise |
| 3-hop latency, median / p95 | 1.82 / 2.76 ms | 2.18 / 2.95 ms | small rise, within run-to-run spread |
| Partition recovery, median (20+20 events) | 0.669 s | 0.623 s | |
| Bytes sent by origin per event (incl. heartbeats) | 905 | 906 | summary `ranges` add little when there are no gaps |
| Durability: SIGKILL during writes, 10 trials | 4 505 acked, 0 lost | 4 445 acked, 0 lost | reproduced |
| Create + sign + persist | 4 318 /s | 3 572 /s | −17%: expiry check and transaction around seq + insert |
| Ingest + verify + persist | 3 928 /s | 3 779 /s | −4% |
| Ed25519 verify | 8 162 /s | 8 782 /s | library speed, unchanged code |
| Envelope size (incident) | 774 B | 774 B | |
| Full state rebuild, 1 000 events | 24.3 ms | 26.4 ms | reducer does more checks |
| Allocation: mincost better / equal / worse (50 cases) | 9 / 41 / 0 | 9 / 41 / 0 | identical |
| Hard-constraint violations | 0 | 0 | |
| Dedup F1 (tuning seed 11) | 0.943 | 0.943 | P 0.965, R 0.923 |

The old `SUMMARY.md` said "40 equal, 1 worse" for allocation, but its own
`allocation.json` said 41 / 0. The regenerated summary matches the JSON.

## 2. Held-out duplicate detection

> Phase 2.1 replaced this single-seed tuning with fixed train (11-15), validation (21-25) and
> test (101-505) splits, added hard cases and poor-GPS reports, and measured calibration:
> `python benchmarks/dedup_eval.py`, results in `benchmarks/results/dedup_eval.json`, summary
> in PHASE2_1_COMPLETION_REPORT.md. The scores are **evidence scores**, not probabilities.

The default thresholds were chosen on seed 11. Five unseen seeds (101–505) at the default
configuration give:

| Seed | Reports | True pairs | Precision | Recall | F1 |
| --- | --- | --- | --- | --- | --- |
| 101 | 252 | 210 | 0.984 | 0.900 | 0.940 |
| 202 | 256 | 207 | 0.970 | 0.923 | 0.946 |
| 303 | 252 | 207 | 0.973 | 0.860 | 0.913 |
| 404 | 281 | 264 | 1.000 | 0.860 | 0.925 |
| 505 | 269 | 244 | 0.970 | 0.807 | 0.881 |
| **Mean** | | | **0.979** | **0.870** | **0.921** |

Held-out recall is lower than on the tuning seed (0.87 vs 0.92). The 0.943 figure was
optimistic. Both datasets come from the same synthetic generator, so real-world accuracy
is unknown until there is labelled drill data.

## 3. Scale: one burst of N reports through a 4-node chain

> **Superseded in Phase 2.1.** The table below is the Phase 2 baseline. After the flow-control
> changes, the same 10 000-event burst converges in 53.7 s (was 294 s) with 30 012 transfers
> for 30 000 necessary (was 93 651), and 100 000 events were delivered in full in 914 s.
> Current numbers, method and limits: SYNC_PERFORMANCE_REPORT.md.


A → B → C → D over localhost TCP with file-backed SQLite, one subprocess per size. Every
event is created at A in one burst and must cross 3 links.

| Events | Delivered to D | Converged | Latency A→D median / p95 | Bytes per event per link | Duplicates received | DB per node | Peak RSS (4 nodes, 1 process) | CPU |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 100 | 100/100 | 0.51 s | 0.36 / 0.37 s | 935 | 3 | 0.23 MB | 105.6 MB | 0.53 core |
| 1 000 | 1 000/1 000 | 6.5 s | 1.8 / 5.3 s | 2 147 | 329 | 1.4 MB | 105.6 MB | 0.37 core |
| 10 000 | 10 000/10 000 | 294 s | 64 / 237 s | 22 513 | 63 639 | 13.7 MB | 326 MB | 0.95 core |

Nothing was lost at any size. But a single 10 000-event burst **does not scale well**:

- Push is paced by the per-peer rate limit (200 events/s, burst 600) and the 5 000-entry
  push queue (3 825 rate-limited batches).
- While events are still in flight, every heartbeat summary looks behind, so anti-entropy
  sends the same events again. 63 639 duplicates were received, and link traffic was
  24 times the 100-event rate.
- The process sat at about one CPU core (Python, single event loop).

Real use is a trickle of reports, not a 10 000-event burst. Still, this is the main
performance finding of Phase 2. It should be fixed before field trials: for example,
suppress anti-entropy for ids sent in the last few seconds, or use acknowledged-pull
instead of a push+pull overlap. Recorded in KNOWN_LIMITATIONS.md. Not fixed in Phase 2,
because changing sync behaviour late needs its own test cycle.

Peak RSS includes the benchmark harness and imported solver libraries (OR-Tools, SciPy).

> **Phase 3 update:** the 100 000-event run now peaks at 1,539 MB (was 2,767 MB) and converges in 653 s (was 914 s); one node alone peaks at 424 MB. Root cause and fixes: MOBILE_MEMORY_REPORT.md.
It is an upper bound for one device, not a phone measurement.

**100 000 events:** not run in Phase 2. Run in Phase 2.1 after the fix: delivered in full in
914 s (SYNC_PERFORMANCE_REPORT.md, section 6).

## 4. Chennai flood simulation (Phase 2I)

`python scripts/simulate_chennai.py` (seed 2015) runs 4 devices on the in-process
transport with file-backed SQLite. Result in `benchmarks/results/chennai_simulation.json`:
10/10 checks PASS in 5.1 s.

| Step | Measured |
| --- | --- |
| Initial reports reach the far end of the chain | 5 incidents, 8 resources, 4 road reports |
| Duplicate suggestions | 5, all matching ground truth; nothing merged automatically |
| Partition {A,B} / {C,D}; both reserve boat-3 | each side: `awaiting_owner` |
| Heal | converged in 0.66 s; both `contested`, one `resource_overallocated` conflict |
| Cancel + owner acceptance | `confirmed` / `cancelled`; acceptance in the timeline |
| Outsider event | held `pending`, never applied |
| Volunteer-signed approval | `rejected:unauthorized`; local approval refused |
| Restart C | 54 events before and after reopening; caught up in 1.1 s |
| Final | 84 events on each device, 0 missing, one state digest |

Keys and timestamps are fresh on each run, so digests differ between runs; the checks do
not.

## 5. Not measured

Radio range, loss and latency on Wi-Fi hotspots; Android CPU, RAM and battery; the
Kotlin node at scale; 100 000 events; more than 32 nodes. See
PHYSICAL_DEVICE_TEST_PLAN.md.
