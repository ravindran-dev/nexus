# NEXUS benchmark summary

Generated 2026-12-20T16:52:15+00:00 by `benchmarks/run_all.py` on Linux-6.18.44-fc-v3140-x86_64-with-glibc2.39.

Commit `657b16ac45bb278b7d785c23332066b8982f204a` (modified (uncommitted changes present)), Python 3.13.18, 4 CPUs. Dependencies: sqlite 3.53.1, cryptography 51.0.1, pydantic 2.14.4, ortools 9.15.6755, scipy 1.18.1, numpy 2.5.5, fastapi 0.168.3, uvicorn 0.58.0.

Kinds: **measured-local** = real code on this machine (no radio); **simulated** = discrete-event model.

## Protocol, crypto and storage throughput

*Kind: measured-local*

```json
{
  "events": 1000,
  "create_sign_persist_per_s": 4000,
  "ingest_validate_verify_persist_per_s": 4142,
  "duplicate_rejection_per_s": 299157,
  "ed25519_sign_per_s": 26540,
  "ed25519_verify_per_s": 8930,
  "incident_envelope_bytes_median": 774.0,
  "full_state_rebuild_ms_1000_events": 26.4
}
```

SQLite synchronous=FULL; in-memory database for this test (file-backed durability measured separately).

## Delivery latency and partition recovery (4 nodes, chain A-B-C-D, localhost TCP)

*Kind: measured-local*

```json
{
  "trials": 10,
  "events_per_trial": 50,
  "delivered": "500/500",
  "one_hop_latency_ms": {
    "n": 500,
    "median": 0.88,
    "p95": 1.08,
    "min": 0.6,
    "max": 1.55
  },
  "three_hop_latency_ms": {
    "n": 500,
    "median": 2.26,
    "p95": 3.02,
    "min": 1.39,
    "max": 4.26
  },
  "partition_recovery_s (20+20 events, until identical state digests)": {
    "n": 10,
    "median": 0.434,
    "p95": 0.686,
    "min": 0.156,
    "max": 0.693
  },
  "bytes_sent_by_origin_per_event_incl_heartbeats": 906
}
```

Includes the full Ed25519 + X25519/ChaCha20-Poly1305 stack and SQLite. Partition recovery includes reconnect back-off (min 0.5 s with jitter). Localhost has ~zero network latency: radio links will be slower.

## Crash durability: events acknowledged before SIGKILL that survive restart

*Kind: measured-local*

```json
{
  "trials": 10,
  "acknowledged_writes_total": 4865,
  "lost_after_restart": 0,
  "per_trial": [
    {
      "trial": 1,
      "acknowledged_writes": 1050,
      "lost": 0
    },
    {
      "trial": 2,
      "acknowledged_writes": 726,
      "lost": 0
    },
    {
      "trial": 3,
      "acknowledged_writes": 471,
      "lost": 0
    },
    {
      "trial": 4,
      "acknowledged_writes": 355,
      "lost": 0
    },
    {
      "trial": 5,
      "acknowledged_writes": 477,
      "lost": 0
    },
    {
      "trial": 6,
      "acknowledged_writes": 478,
      "lost": 0
    },
    {
      "trial": 7,
      "acknowledged_writes": 607,
      "lost": 0
    },
    {
      "trial": 8,
      "acknowledged_writes": 216,
      "lost": 0
    },
    {
      "trial": 9,
      "acknowledged_writes": 213,
      "lost": 0
    },
    {
      "trial": 10,
      "acknowledged_writes": 272,
      "lost": 0
    }
  ]
}
```

A writer process is killed with SIGKILL at a random moment, the database is reopened and every event id the writer reported as committed is looked up. Power-loss behaviour depends on the storage device (not tested).

## Resource recommendation: greedy baseline vs min-cost flow (random synthetic cases)

*Kind: measured-local*

```json
{
  "cases": 50,
  "mincost_strictly_better": 9,
  "equal": 41,
  "mincost_worse": 0,
  "objective_improvement_pct": {
    "n": 50,
    "median": 0.0,
    "p95": 0.49,
    "min": 0.0,
    "max": 1.74
  },
  "greedy_compute_ms": {
    "n": 50,
    "median": 3.13,
    "p95": 7.93,
    "min": 0.51,
    "max": 9.76
  },
  "mincost_compute_ms": {
    "n": 50,
    "median": 3.33,
    "p95": 8.7,
    "min": 0.54,
    "max": 54.24
  },
  "urgency_weighted_unmet_total": {
    "greedy": 58.86,
    "mincost": 58.86
  },
  "scaling": [
    {
      "incidents": 10,
      "resources": 5,
      "compute_ms": 1.8,
      "solver": "ortools_min_cost_flow"
    },
    {
      "incidents": 50,
      "resources": 16,
      "compute_ms": 31.0,
      "solver": "ortools_min_cost_flow"
    },
    {
      "incidents": 150,
      "resources": 50,
      "compute_ms": 297.3,
      "solver": "ortools_min_cost_flow"
    }
  ],
  "hard_constraint_violations": 0
}
```

Objective = urgency-weighted travel minutes + 240 x urgency-weighted unmet units. Hard constraints are asserted in tests/test_intelligence.py; compute time includes routing for every candidate pair.

## Duplicate-report detection on a labelled synthetic dataset

*Kind: measured-local*

```json
{
  "reports": 253,
  "true_events": 120,
  "true_duplicate_pairs": 207,
  "dataset_seed (sweep)": 11,
  "default_config (D=100 m, T=10 min, theta=0.6)": {
    "threshold": 0.6,
    "distance_m": 100,
    "precision": 0.965,
    "recall": 0.923,
    "f1": 0.943,
    "predicted_pairs": 198
  },
  "sweep": [
    {
      "threshold": 0.5,
      "distance_m": 50,
      "precision": 0.979,
      "recall": 0.923,
      "f1": 0.95,
      "predicted_pairs": 195
    },
    {
      "threshold": 0.5,
      "distance_m": 100,
      "precision": 0.965,
      "recall": 0.923,
      "f1": 0.943,
      "predicted_pairs": 198
    },
    {
      "threshold": 0.5,
      "distance_m": 200,
      "precision": 0.927,
      "recall": 0.923,
      "f1": 0.925,
      "predicted_pairs": 206
    },
    {
      "threshold": 0.6,
      "distance_m": 50,
      "precision": 0.99,
      "recall": 0.923,
      "f1": 0.955,
      "predicted_pairs": 193
    },
    {
      "threshold": 0.6,
      "distance_m": 100,
      "precision": 0.965,
      "recall": 0.923,
      "f1": 0.943,
      "predicted_pairs": 198
    },
    {
      "threshold": 0.6,
      "distance_m": 200,
      "precision": 0.936,
      "recall": 0.923,
      "f1": 0.929,
      "predicted_pairs": 204
    },
    {
      "threshold": 0.7,
      "distance_m": 50,
      "precision": 0.99,
      "recall": 0.918,
      "f1": 0.952,
      "predicted_pairs": 192
    },
    {
      "threshold": 0.7,
      "distance_m": 100,
      "precision": 0.979,
      "recall": 0.918,
      "f1": 0.948,
      "predicted_pairs": 194
    },
    {
      "threshold": 0.7,
      "distance_m": 200,
      "precision": 0.969,
      "recall": 0.918,
      "f1": 0.943,
      "predicted_pairs": 196
    },
    {
      "threshold": 0.8,
      "distance_m": 50,
      "precision": 0.994,
      "recall": 0.865,
      "f1": 0.925,
      "predicted_pairs": 180
    },
    {
      "threshold": 0.8,
      "distance_m": 100,
      "precision": 0.989,
      "recall": 0.874,
      "f1": 0.928,
      "predicted_pairs": 183
    },
    {
      "threshold": 0.8,
      "distance_m": 200,
      "precision": 0.978,
      "recall": 0.874,
      "f1": 0.923,
      "predicted_pairs": 185
    }
  ],
  "held_out (default config, independent seeds)": {
    "mean": {
      "precision": 0.979,
      "recall": 0.87,
      "f1": 0.921
    },
    "per_seed": [
      {
        "seed": 101,
        "reports": 252,
        "true_pairs": 210,
        "precision": 0.984,
        "recall": 0.9,
        "f1": 0.94
      },
      {
        "seed": 202,
        "reports": 256,
        "true_pairs": 207,
        "precision": 0.97,
        "recall": 0.923,
        "f1": 0.946
      },
      {
        "seed": 303,
        "reports": 252,
        "true_pairs": 207,
        "precision": 0.973,
        "recall": 0.86,
        "f1": 0.913
      },
      {
        "seed": 404,
        "reports": 281,
        "true_pairs": 264,
        "precision": 1.0,
        "recall": 0.86,
        "f1": 0.925
      },
      {
        "seed": 505,
        "reports": 269,
        "true_pairs": 244,
        "precision": 0.97,
        "recall": 0.807,
        "f1": 0.881
      }
    ]
  },
  "detection_ms": 3.12
}
```

Synthetic generator: GPS-like noise scaled to reported accuracy, 10% category label noise, reports of one event within 8 minutes. The sweep and the default row use seed 11; held-out rows use other seeds at the default configuration. Real-world precision/recall must be measured on labelled drill data.

## Baseline comparison under infrastructure outage (20 nodes, 60 reports, random encounters)

*Kind: simulated*

```json
{
  "centralised (server reachable by 20% of nodes)": {
    "delivery_ratio_to_coordinator": 0.225,
    "median_latency_steps": 0.0,
    "event_copies_transferred": 0.0,
    "distinct_items_to_triage": 13.5,
    "true_distinct_events_delivered": 10.5,
    "duplicate_pair_precision": 0.0,
    "duplicate_pair_recall": 0.0,
    "assignment_conflict_detection": 1.0
  },
  "offline messaging (epidemic flooding)": {
    "delivery_ratio_to_coordinator": 1.0,
    "median_latency_steps": 11.5,
    "event_copies_transferred": 51869.0,
    "distinct_items_to_triage": 60.0,
    "true_distinct_events_delivered": 26.0,
    "duplicate_pair_precision": 0.0,
    "duplicate_pair_recall": 0.0,
    "assignment_conflict_detection": 0.0
  },
  "NEXUS (anti-entropy + verification)": {
    "delivery_ratio_to_coordinator": 1.0,
    "median_latency_steps": 11.5,
    "event_copies_transferred": 1209.0,
    "distinct_items_to_triage": 30.0,
    "true_distinct_events_delivered": 26.0,
    "duplicate_pair_precision": 1.0,
    "duplicate_pair_recall": 0.867,
    "assignment_conflict_detection": 1.0
  }
}
```

Median of 20 simulated runs with identical encounter traces per run. Dissemination is a discrete-event model (no radio model); transfers are counted as event copies. Duplicate handling uses the real NEXUS verification engine on generated reports. 'Distinct items to triage' is what a coordinator must review: raw messages for the baselines, duplicate clusters for NEXUS. Plain messaging has no assignment semantics, so conflict detection is 0 for it by construction.

## Scale: N reports through a 4-node chain (localhost TCP, file-backed SQLite)

*Kind: measured-local*

```json
{
  "runs": [
    {
      "events": 100,
      "mode": "burst",
      "peer_event_rate": 200.0,
      "delivered_to_far_end": "100/100",
      "delivery_ratio": 1.0,
      "create_throughput_per_s": 784,
      "end_to_end_throughput_per_s": 209.6,
      "latency_to_far_end_ms": {
        "n": 100,
        "median": 329.51,
        "p95": 345.33,
        "min": 311.97,
        "max": 347.67
      },
      "all_delivered_s": 0.48,
      "converged_s (identical digests)": 0.51,
      "bytes_on_links_total": 278365,
      "bytes_per_event_per_link": 928,
      "db_size_bytes_per_node_median": 229376,
      "db_bytes_per_event": 2294,
      "peak_rss_mb_process (4 nodes in one process)": 106.6,
      "cpu_utilisation (process CPU s / wall s, 1.0 = one core)": 0.69,
      "received": 312,
      "duplicates_suppressed": 0,
      "rate_limited_batches": 0,
      "sent_push": 305,
      "sent_pull": 7,
      "dropped_by_rate_limit": 0,
      "necessary_transfers": 300
    },
    {
      "events": 1000,
      "mode": "burst",
      "peer_event_rate": 200.0,
      "delivered_to_far_end": "1000/1000",
      "delivery_ratio": 1.0,
      "create_throughput_per_s": 942,
      "end_to_end_throughput_per_s": 278.5,
      "latency_to_far_end_ms": {
        "n": 1000,
        "median": 1855.82,
        "p95": 2314.55,
        "min": 1506.1,
        "max": 2516.46
      },
      "all_delivered_s": 3.59,
      "converged_s (identical digests)": 3.89,
      "bytes_on_links_total": 2713928,
      "bytes_per_event_per_link": 905,
      "db_size_bytes_per_node_median": 1439744,
      "db_bytes_per_event": 1440,
      "peak_rss_mb_process (4 nodes in one process)": 106.6,
      "cpu_utilisation (process CPU s / wall s, 1.0 = one core)": 0.65,
      "received": 3012,
      "duplicates_suppressed": 0,
      "rate_limited_batches": 70,
      "sent_push": 1380,
      "sent_pull": 1632,
      "dropped_by_rate_limit": 0,
      "necessary_transfers": 3000
    },
    {
      "events": 10000,
      "mode": "burst",
      "peer_event_rate": 200.0,
      "delivered_to_far_end": "10000/10000",
      "delivery_ratio": 1.0,
      "create_throughput_per_s": 504,
      "end_to_end_throughput_per_s": 200.3,
      "latency_to_far_end_ms": {
        "n": 10000,
        "median": 15695.92,
        "p95": 28737.27,
        "min": 2278.54,
        "max": 30039.79
      },
      "all_delivered_s": 49.92,
      "converged_s (identical digests)": 53.67,
      "bytes_on_links_total": 27537862,
      "bytes_per_event_per_link": 918,
      "db_size_bytes_per_node_median": 13697024,
      "db_bytes_per_event": 1370,
      "peak_rss_mb_process (4 nodes in one process)": 324.6,
      "cpu_utilisation (process CPU s / wall s, 1.0 = one core)": 0.68,
      "received": 30012,
      "duplicates_suppressed": 0,
      "rate_limited_batches": 3194,
      "sent_push": 12299,
      "sent_pull": 17713,
      "dropped_by_rate_limit": 0,
      "necessary_transfers": 30000
    },
    {
      "events": 100000,
      "mode": "burst",
      "peer_event_rate": 200.0,
      "delivered_to_far_end": "100000/100000",
      "delivery_ratio": 1.0,
      "create_throughput_per_s": 336,
      "end_to_end_throughput_per_s": 117.1,
      "latency_to_far_end_ms": {
        "n": 100000,
        "median": 224897.6,
        "p95": 512831.24,
        "min": 2199.44,
        "max": 555962.59
      },
      "all_delivered_s": 853.62,
      "converged_s (identical digests)": 913.58,
      "bytes_on_links_total": 271939525,
      "bytes_per_event_per_link": 906,
      "db_size_bytes_per_node_median": 136962048,
      "db_bytes_per_event": 1370,
      "peak_rss_mb_process (4 nodes in one process)": 2767.0,
      "cpu_utilisation (process CPU s / wall s, 1.0 = one core)": 0.88,
      "received": 300015,
      "duplicates_suppressed": 0,
      "rate_limited_batches": 52,
      "sent_push": 9692,
      "sent_pull": 290323,
      "dropped_by_rate_limit": 0,
      "necessary_transfers": 300000
    },
    {
      "events": 10000,
      "mode": "burst",
      "peer_event_rate": 1000.0,
      "delivered_to_far_end": "10000/10000",
      "delivery_ratio": 1.0,
      "create_throughput_per_s": 521,
      "end_to_end_throughput_per_s": 261.4,
      "latency_to_far_end_ms": {
        "n": 10000,
        "median": 13646.85,
        "p95": 18993.04,
        "min": 2068.96,
        "max": 19137.32
      },
      "all_delivered_s": 38.26,
      "converged_s (identical digests)": 42.79,
      "bytes_on_links_total": 27100200,
      "bytes_per_event_per_link": 903,
      "db_size_bytes_per_node_median": 13690880,
      "db_bytes_per_event": 1369,
      "peak_rss_mb_process (4 nodes in one process)": 326.2,
      "cpu_utilisation (process CPU s / wall s, 1.0 = one core)": 0.76,
      "received": 30012,
      "duplicates_suppressed": 0,
      "rate_limited_batches": 0,
      "sent_push": 1208,
      "sent_pull": 28804,
      "dropped_by_rate_limit": 0,
      "necessary_transfers": 30000
    },
    {
      "events": 3000,
      "mode": "steady 50/s (A and D)",
      "peer_event_rate": 200.0,
      "delivered_to_far_end": "3000/3000",
      "delivery_ratio": 1.0,
      "create_throughput_per_s": 50,
      "end_to_end_throughput_per_s": 50.0,
      "latency_to_far_end_ms": {
        "n": 3000,
        "median": 1.14,
        "p95": 5.94,
        "min": -0.05,
        "max": 51.84
      },
      "all_delivered_s": 60.0,
      "converged_s (identical digests)": 60.86,
      "bytes_on_links_total": 8938442,
      "bytes_per_event_per_link": 993,
      "db_size_bytes_per_node_median": 4118528,
      "db_bytes_per_event": 1373,
      "peak_rss_mb_process (4 nodes in one process)": 137.2,
      "cpu_utilisation (process CPU s / wall s, 1.0 = one core)": 0.25,
      "received": 9012,
      "duplicates_suppressed": 0,
      "rate_limited_batches": 0,
      "sent_push": 9004,
      "sent_pull": 8,
      "dropped_by_rate_limit": 0,
      "necessary_transfers": 9000
    }
  ]
}
```

Burst: every event is created at A at once and must cross 3 links to reach D. Steady: A and D each create events at a fixed rate. necessary_transfers = 3 x events (one copy per link); received - necessary = redundant copies. Default per-peer inbound limit 200 events/s (burst 600); the 1000/s row shows the same workload with that limit raised. Peak RSS is for one process holding all four nodes.
