# NEXUS benchmark summary

Generated 2026-12-10T05:10:56+00:00 by `benchmarks/run_all.py` on Linux-6.18.44-fc-v1478-x86_64-with-glibc2.39.

Kinds: **measured-local** = real code on this machine (no radio); **simulated** = discrete-event model.

## Protocol, crypto and storage throughput

*Kind: measured-local*

```json
{
  "events": 1000,
  "create_sign_persist_per_s": 4318,
  "ingest_validate_verify_persist_per_s": 3928,
  "duplicate_rejection_per_s": 17538,
  "ed25519_sign_per_s": 25611,
  "ed25519_verify_per_s": 8162,
  "incident_envelope_bytes_median": 774.0,
  "full_state_rebuild_ms_1000_events": 24.3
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
    "median": 0.91,
    "p95": 1.09,
    "min": 0.6,
    "max": 3.02
  },
  "three_hop_latency_ms": {
    "n": 500,
    "median": 1.82,
    "p95": 2.76,
    "min": 1.42,
    "max": 5.29
  },
  "partition_recovery_s (20+20 events, until identical state digests)": {
    "n": 10,
    "median": 0.669,
    "p95": 0.693,
    "min": 0.164,
    "max": 0.705
  },
  "bytes_sent_by_origin_per_event_incl_heartbeats": 905
}
```

Includes the full Ed25519 + X25519/ChaCha20-Poly1305 stack and SQLite. Partition recovery includes reconnect back-off (min 0.5 s with jitter). Localhost has ~zero network latency: radio links will be slower.

## Crash durability: events acknowledged before SIGKILL that survive restart

*Kind: measured-local*

```json
{
  "trials": 10,
  "acknowledged_writes_total": 4505,
  "lost_after_restart": 0,
  "per_trial": [
    {
      "trial": 1,
      "acknowledged_writes": 398,
      "lost": 0
    },
    {
      "trial": 2,
      "acknowledged_writes": 391,
      "lost": 0
    },
    {
      "trial": 3,
      "acknowledged_writes": 900,
      "lost": 0
    },
    {
      "trial": 4,
      "acknowledged_writes": 1024,
      "lost": 0
    },
    {
      "trial": 5,
      "acknowledged_writes": 623,
      "lost": 0
    },
    {
      "trial": 6,
      "acknowledged_writes": 239,
      "lost": 0
    },
    {
      "trial": 7,
      "acknowledged_writes": 147,
      "lost": 0
    },
    {
      "trial": 8,
      "acknowledged_writes": 386,
      "lost": 0
    },
    {
      "trial": 9,
      "acknowledged_writes": 169,
      "lost": 0
    },
    {
      "trial": 10,
      "acknowledged_writes": 228,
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
  "equal": 40,
  "mincost_worse": 1,
  "objective_improvement_pct": {
    "n": 50,
    "median": 0.0,
    "p95": 0.49,
    "min": -0.0,
    "max": 1.74
  },
  "greedy_compute_ms": {
    "n": 50,
    "median": 2.13,
    "p95": 5.37,
    "min": 0.34,
    "max": 6.78
  },
  "mincost_compute_ms": {
    "n": 50,
    "median": 2.31,
    "p95": 5.87,
    "min": 0.39,
    "max": 47.73
  },
  "urgency_weighted_unmet_total": {
    "greedy": 58.86,
    "mincost": 58.86
  },
  "scaling": [
    {
      "incidents": 10,
      "resources": 5,
      "compute_ms": 1.0,
      "solver": "ortools_min_cost_flow"
    },
    {
      "incidents": 50,
      "resources": 16,
      "compute_ms": 19.8,
      "solver": "ortools_min_cost_flow"
    },
    {
      "incidents": 150,
      "resources": 50,
      "compute_ms": 210.1,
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
      "precision": 0.995,
      "recall": 0.874,
      "f1": 0.931,
      "predicted_pairs": 182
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
  "detection_ms": 2.21
}
```

Synthetic generator: GPS-like noise scaled to reported accuracy, 10% category label noise, reports of one event within 8 minutes. Real-world precision/recall must be measured on labelled drill data.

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
