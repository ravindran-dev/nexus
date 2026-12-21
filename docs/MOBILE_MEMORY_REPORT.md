# Mobile memory report (Phase 3)

**Scope.** These numbers are measured on one Linux machine (Python 3.13, OpenJDK 21). The
Kotlin numbers come from the JVM, not from Android's ART runtime or a phone. **No phone memory has been
measured**: that needs a device (`device_harness.py snapshot` records PSS from
`dumpsys meminfo`). Workload: N synthetic incident reports, signed by one author.

## 1. Where the 2.8 GB came from

Phase 2.1 reported 2,767 MB peak RSS for 100,000 events. That figure was **one process
running four nodes plus the benchmark** (`run_all.py --scale-child`), not one node. To find
the per-node cost, `benchmarks/memory_profile.py` runs one file-backed node per process and
measures each step separately (VmRSS/VmHWM from `/proc/self/status`; `--trace` adds
tracemalloc allocation sites):

| Step, one Python node, before | 1,000 | 10,000 | 100,000 |
| --- | --- | --- | --- |
| After ingest (verify + store, streamed) | 45.8 MB | 46.7 MB | 46.8 MB |
| After building derived state (`graph()`) | 54.7 MB | 134.0 MB | 918.8 MB |
| Peak while computing the convergence digest | 56.5 MB | 158.1 MB | **1,141.4 MB** |

Ingest is flat: SQLite holds the signed history on disk. The cost is the **derived state**,
which is rebuilt in memory from the whole log:

1. `graph()` loaded **every signed event as a full Envelope list** (`store.events()`) before
   folding. That is about 33 MB per 10k events, held only during the rebuild.
2. Every register write kept a **per-write history dict** (`Register.history`). Nothing ever
   read it. tracemalloc ranked it the top retained allocation site (18.3 MB per 10k incidents,
   `reducer.py:41`). The history is already in the signed log and in each entity's
   `timeline`.
3. `state_digest` built the **whole export** (`to_dict`) and then **one JSON string of all of
   it** in order to hash it. That roughly doubled the peak, and the benchmarks call it on every poll.
4. In the benchmark, four such nodes share one process, and the convergence loop asks all
   four for a digest every 0.1 s.

## 2. Fixes (Python)

None of these fixes deletes or rewrites a record. The signed log, durability (fsync, WAL) and the
audit trail are unchanged.

| Change | Where | Effect |
| --- | --- | --- |
| Removed the unread per-write register history | `graph/reducer.py` `Register` | Largest retained item gone. The history stays in the event store and `timeline` |
| Streaming state build: a light metadata pass (`EventStore.event_meta`) for the whole-set authority and timestamp checks, then Envelopes **2,000 rows at a time** (`iter_events`, keyset pagination) bounded by a rowid snapshot | `storage/store.py`, `graph/reducer.py` `reduce_stream`, `node.py` `graph()` | The full Envelope list is never held |
| Streamed digest: hashes the export one entity at a time and produces **exactly the same bytes** as the old dump | `graph/reducer.py` `state_digest`, `_LazyMap` | No whole-state copy and no giant string |
| Digest cached per derived state | `node.py` `digest()` | Polling no longer re-hashes 100k entities |

Equivalence is tested, not assumed: `tests/test_memory_paths.py` checks the streamed
digest against the old implementation on the full scenario and on conflicting bookings, and checks
paged replay against the whole-list fold (including pages of 4 rows and an insert during the
replay). The authority classification on light rows must match the classification on Envelopes.

## 3. Results (Python, one node per process)

`benchmarks/results/memory_profile.json` (both runs, same script, same machine):

| Events | Peak before | Peak after | Change | Derived state after |
| --- | --- | --- | --- | --- |
| 1,000 | 56.5 MB | 52.0 MB | −8% | 51.9 MB |
| 10,000 | 158.1 MB | 90.2 MB | −43% | 89.2 MB |
| 100,000 | 1,141.4 MB | 424.3 MB | **−63%** | 394.3 MB |

Rebuild time at 100k: 6.2 → 4.4 s (`graph()`); digest 9.7 → 7.6 s (first call only; it is now cached).

**Aggregate benchmark, rerun** (`benchmarks/results/scale_phase3.json`: 4-node chain, one
process, localhost TCP; the same command as in Phase 2.1):

| Events | Phase 2.1 peak RSS | Phase 3 peak RSS | Phase 2.1 converged | Phase 3 converged |
| --- | --- | --- | --- | --- |
| 10,000 | 325 MB | 208 MB | 53.7 s | 50.4 s |
| 100,000 | 2,767 MB | **1,539 MB** | 913.6 s | 652.7 s |

Every event was delivered at both sizes, each received exactly once per link (300,015 receipts for
300,000 necessary transfers at 100k), with no rate-limit drops. Other test suites shared the
machine during the 100k run, so its times are conservative.

## 4. The phone (Kotlin core)

`MemoryProfileTest` (run with `NEXUS_MEM_PROFILE=1000,10000,100000`) measures heap after GC
for the app-start path: replay the journal, then fold the state. JVM, 512 MB max heap.
Results: `benchmarks/results/memory_profile_kotlin.json`.

**Before.** The phone's `EventLog` kept every event fully parsed in memory, about **2.2 KB per
event** (1k: 2.1 MB, 10k: 20.5 MB). The 100k run of the old code did not complete inside the
512 MB test heap. Its failure output was not captured, so the cause is not confirmed; at
2.2 KB per event the log alone would need about 215 MB, plus the fold and a sorted copy.

**Fixes.**

| Change | Where | Effect |
| --- | --- | --- |
| Disk-backed bodies: an event keeps a ~200-byte header in memory (ids, clocks, status, relay data). The signed body and signature are re-read from the journal by byte offset when needed (sending, folding) | `Envelope.kt` `Event`, `EventLog.kt` | Journal format unchanged. Bodies re-read from disk still verify (tested) |
| Batch-size estimate from the journal line length instead of re-serialising | `EventLog.missingFor` | No body reads when choosing what to send |
| Compact `Register`: a single head is held in two fields, and a map is created only while concurrent writes leave several heads | `State.kt` | About 40% less state per incident. A randomized test against the old map version covers 500 histories |
| **Durability fix found on the way.** A crash mid-write left a torn last line, and the next (fsync'd) line was appended onto it and lost at the next replay. The log now ends a torn tail with a newline before appending | `EventLog` init | Own events written after a crash survive (tested) |

**After** (JVM heap):

| Events | Journal on disk | Log in heap | Folded state | Replay | Fold |
| --- | --- | --- | --- | --- | --- |
| 1,000 | 0.9 MB | 0.4 MB (371 B/event) | 0.9 MB | 0.09 s | 0.02 s |
| 10,000 | 9.3 MB | 3.5 MB (366 B/event) | 8.7 MB | 0.47 s | 0.11 s |
| 100,000 | 93.7 MB | 36.5 MB (382 B/event) | 88.2 MB | 3.5 s | 0.85 s |

At 100k the phone core needs about **125 MB of JVM heap** (36.5 + 88.2), down from a
projected ~370 MB. Before this change, the 100k case did not fit the test heap. Most of what
remains is the folded state (≈0.9 KB per incident): titles, descriptions, timelines and
registers that the screens read. 100,000 distinct incidents is not a realistic field load,
but this is still the next item to reduce (section 6).

## 5. What is preserved

- Every signed event stays on disk. Nothing is pruned, compacted or summarised away.
- Authority and backdating checks still run over the **whole** event set. They read light
  rows with the same fields, and `tests/test_authority.py` passes unchanged.
- Python fsync/WAL settings are unchanged. Kotlin still fsyncs own events before sending.
- Convergence digests are byte-identical to Phase 2.1's for the same event set.

## 6. Limits and next steps

- **Not measured on a phone.** ART object sizes and Android's per-app heap limit (often
  192–512 MB; `largeHeap` is not set) decide the real headroom. Run
  `device_harness.py snapshot` at 1k/10k/100k on the lowest-RAM test phone.
- The Python node still **rebuilds the whole state** after every change (now streamed, but
  O(N) CPU: about 4 s at 100k). An incremental fold is the right fix. It was not attempted here
  because the authority checks are whole-set and must stay deterministic.
- The Kotlin fold state grows with the number of incidents. Options, none implemented:
  paginate the incident list from disk, or keep closed incidents as headers only.
- Kotlin replay parses every journal line at start (3.5 s at 100k on this machine). On a
  slow phone that is visible start-up time. A persisted header index would remove it.
- The journal is never compacted (by design, for auditability), so disk use grows by about 0.9 KB per event.
