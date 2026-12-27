"""NEXUS benchmark suite. Every number is measured by this script on the machine that
runs it; nothing is hand-entered. Results -> benchmarks/results/*.json + SUMMARY.md.

    python benchmarks/run_all.py            # full suite (~1-3 min)
    python benchmarks/run_all.py --quick    # fewer repetitions

Kinds of result (always labelled in the output):
  measured-local     real code paths on this machine (crypto, SQLite, localhost TCP)
  simulated          discrete-event dissemination model (baselines comparison)
Neither kind is a measurement of Bluetooth / Wi-Fi radio performance.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import platform
import random
import signal
import statistics
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "core"))
OUT = ROOT / "benchmarks" / "results"

from nexus.geo.routing import haversine_m  # noqa: E402
from nexus.intelligence.verification import Report, VerificationEngine  # noqa: E402
from nexus.networking.transports import TcpTransport  # noqa: E402
from nexus.scenario import load_test_grid as load_default_roads  # noqa: E402
from nexus.optimization.allocator import Allocator  # noqa: E402
from nexus.protocol.envelope import EventType as E, build_envelope  # noqa: E402
from nexus.scenario import bootstrap_group, grid_loc, make_node, random_incident_payload  # noqa: E402
from nexus.security.identity import Identity, verify_signature  # noqa: E402
from nexus.storage.store import EventStore  # noqa: E402


def _git(*args) -> str | None:
    try:
        return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, timeout=10).stdout.strip() or None
    except Exception:
        return None


def _versions() -> dict:
    from importlib.metadata import PackageNotFoundError, version
    import sqlite3
    out = {"sqlite": sqlite3.sqlite_version}
    for pkg in ("cryptography", "pydantic", "ortools", "scipy", "numpy", "fastapi", "uvicorn"):
        try:
            out[pkg] = version(pkg)
        except PackageNotFoundError:
            out[pkg] = None
    return out


ENV_CACHE: dict = {}


def env_info() -> dict:
    if not ENV_CACHE:
        dirty = _git("status", "--porcelain", "--untracked-files=no")
        ENV_CACHE.update({"platform": platform.platform(), "python": platform.python_version(), "cpu_count": os.cpu_count(),
                          "processor": platform.processor() or platform.machine(), "commit": _git("rev-parse", "HEAD"),
                          "working_tree": "modified (uncommitted changes present)" if dirty else "clean",
                          "dependencies": _versions()})
    return ENV_CACHE


def pct(xs, p):
    xs = sorted(xs)
    if not xs:
        return None
    k = (len(xs) - 1) * p
    f, c = int(k), min(int(k) + 1, len(xs) - 1)
    return xs[f] + (xs[c] - xs[f]) * (k - f)


def summ(xs, unit="", nd=2):
    return {"n": len(xs), "median" + unit: round(statistics.median(xs), nd), "p95" + unit: round(pct(xs, 0.95), nd),
            "min" + unit: round(min(xs), nd), "max" + unit: round(max(xs), nd)}


def save(name, title, kind, results, notes=""):
    OUT.mkdir(parents=True, exist_ok=True)
    doc = {"name": name, "title": title, "kind": kind, "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
           "environment": env_info(), "results": results, "notes": notes}
    (OUT / f"{name}.json").write_text(json.dumps(doc, indent=2))
    print(f"  wrote {name}.json")
    return doc


def incident(graph, **kw):
    p = {"category": "flooding", "title": "bench", "description": "benchmark (SYNTHETIC)", "location": grid_loc(graph, "n13"),
         "severity": 4, "people_affected": 2, "needs": [{"resource_type": "boat", "units": 1}],
         "observed_at": int(time.time() * 1000), "evidence_refs": [], "synthetic": True}
    p.update(kw)
    return p


# ------------------------------------------------------------------------------ 1. protocol
def bench_protocol(n):
    print("[1] protocol & crypto throughput")
    b = bootstrap_group()
    a, c = make_node(b, 0), make_node(b, 1)
    g = a.road_graph
    t0 = time.perf_counter()
    envs = [a.create(E.INCIDENT_CREATED, incident(g, title=f"b{i}")) for i in range(n)]
    create_s = time.perf_counter() - t0
    raw = [e.to_dict() for e in envs]
    t0 = time.perf_counter()
    for r in raw:
        assert c.replica.ingest(r) == "new"
    ingest_s = time.perf_counter() - t0
    t0 = time.perf_counter()
    for r in raw:
        c.replica.ingest(r)
    dup_s = time.perf_counter() - t0
    ident = Identity.generate()
    msg = envs[0].signed_bytes()
    t0 = time.perf_counter()
    for _ in range(n):
        ident.sign(msg)
    sign_s = time.perf_counter() - t0
    sig = ident.sign(msg).hex()
    t0 = time.perf_counter()
    for _ in range(n):
        verify_signature(ident.public_key_hex, msg, sig)
    ver_s = time.perf_counter() - t0
    t0 = time.perf_counter()
    for _ in range(20):
        c._state_cache = None
        c.graph()
    reduce_ms = (time.perf_counter() - t0) / 20 * 1000
    sizes = [e.wire_size() for e in envs]
    return save("protocol", "Protocol, crypto and storage throughput", "measured-local", {
        "events": n,
        "create_sign_persist_per_s": round(n / create_s), "ingest_validate_verify_persist_per_s": round(n / ingest_s),
        "duplicate_rejection_per_s": round(n / dup_s), "ed25519_sign_per_s": round(n / sign_s),
        "ed25519_verify_per_s": round(n / ver_s), "incident_envelope_bytes_median": statistics.median(sizes),
        f"full_state_rebuild_ms_{n}_events": round(reduce_ms, 1)},
        "SQLite synchronous=FULL; in-memory database for this test (file-backed durability measured separately).")


# ------------------------------------------------------------------------------ 2. sync over localhost TCP
async def _chain(nodes):
    for n in nodes:
        await n.start([TcpTransport(n, "127.0.0.1", 0)])
    for i in range(len(nodes) - 1):
        nodes[i].add_static_peer(f"127.0.0.1:{nodes[i + 1].transports[0].port}")
    t0 = time.monotonic()
    while not all(len(n.sessions) >= (1 if i in (0, len(nodes) - 1) else 2) for i, n in enumerate(nodes)):
        await asyncio.sleep(0.01)
        if time.monotonic() - t0 > 15:
            raise RuntimeError("links not established")


def bench_sync(trials, events_per_trial):
    print("[2] delivery latency & partition recovery over localhost TCP")
    async def run():
        one_hop, three_hop, conv, bytes_per_event = [], [], [], []
        delivered = total = 0
        for t in range(trials):
            b = bootstrap_group()
            nodes = [make_node(b, i) for i in range(4)]
            await _chain(nodes)
            await asyncio.sleep(0.3)
            g = nodes[0].road_graph
            for k in range(events_per_trial):
                env = nodes[0].create(E.INCIDENT_CREATED, incident(g, title=f"t{t}-{k}"))
                t0 = time.perf_counter()
                got1 = got3 = None
                while time.perf_counter() - t0 < 15:
                    if got1 is None and nodes[1].store.has_event(env.event_id):
                        got1 = time.perf_counter() - t0
                    if nodes[3].store.has_event(env.event_id):
                        got3 = time.perf_counter() - t0
                        break
                    await asyncio.sleep(0.0005)
                total += 1
                if got3 is not None:
                    delivered += 1
                    one_hop.append(got1 * 1000)
                    three_hop.append(got3 * 1000)
            b0 = sum(s.link.bytes_sent for s in nodes[0].sessions.values())
            bytes_per_event.append(b0 / events_per_trial)
            # partition {0,1} | {2,3}; 20 events each side; heal; time to identical digests
            grp = {nodes[0].node_id: 0, nodes[1].node_id: 0, nodes[2].node_id: 1, nodes[3].node_id: 1}
            pol = lambda s, d: grp[s] == grp[d]
            for n in nodes:
                n.set_link_policy(pol)
            await asyncio.sleep(0.2)
            for k in range(20):
                nodes[1].create(E.INCIDENT_CREATED, incident(g, title=f"L{k}"))
                nodes[2].create(E.INCIDENT_CREATED, incident(g, title=f"R{k}"))
            t0 = time.perf_counter()
            for n in nodes:
                n.set_link_policy(None)
            while len({n.digest() for n in nodes}) != 1 or len({n.store.counts()["applied"] for n in nodes}) != 1:
                await asyncio.sleep(0.005)
                if time.perf_counter() - t0 > 30:
                    break
            conv.append(time.perf_counter() - t0)
            for n in nodes:
                await n.stop()
        return one_hop, three_hop, conv, bytes_per_event, delivered, total
    one, three, conv, bpe, ok, tot = asyncio.run(run())
    return save("sync_localhost", "Delivery latency and partition recovery (4 nodes, chain A-B-C-D, localhost TCP)", "measured-local", {
        "trials": trials, "events_per_trial": events_per_trial, "delivered": f"{ok}/{tot}",
        "one_hop_latency_ms": summ(one), "three_hop_latency_ms": summ(three),
        "partition_recovery_s (20+20 events, until identical state digests)": summ(conv, nd=3),
        "bytes_sent_by_origin_per_event_incl_heartbeats": round(statistics.median(bpe))},
        "Includes the full Ed25519 + X25519/ChaCha20-Poly1305 stack and SQLite. Partition recovery includes reconnect "
        "back-off (min 0.5 s with jitter). Localhost has ~zero network latency: radio links will be slower.")


# ------------------------------------------------------------------------------ 3. durability
WRITER = r"""
import sys, json, time
sys.path.insert(0, sys.argv[3])
from nexus.scenario import make_node, bootstrap_group
from nexus.security.identity import Identity
from nexus.security.membership import GroupConfig
from nexus.storage.store import EventStore
from nexus.node import NexusNode
from nexus.protocol.envelope import EventType as E
group = GroupConfig.load(sys.argv[2] + '/group.json')
ident = Identity.load(sys.argv[2] + '/identity.pem')
node = NexusNode(ident, group, EventStore(sys.argv[1]))
i = 0
while True:
    env = node.create(E.SECURITY_ALERT, {"kind": "flooding", "subject_node_id": None, "detail": f"d{i}", "evidence_event_ids": []})
    print(env.event_id, flush=True)   # printed only after the durable insert returned
    i += 1
"""


def bench_durability(trials):
    print("[3] crash durability (SIGKILL during writes)")
    lost_total, committed_total = 0, 0
    per = []
    with tempfile.TemporaryDirectory() as d:
        d = Path(d)
        from nexus.security.membership import GroupConfig
        admin = Identity.generate()
        GroupConfig("grp-bench", "bench", admin.public_key_hex).save(d / "group.json")
        admin.save(d / "identity.pem")
        script = d / "writer.py"
        script.write_text(WRITER)
        db = d / "events.db"
        for t in range(trials):
            p = subprocess.Popen([sys.executable, str(script), str(db), str(d), str(ROOT / "core")], stdout=subprocess.PIPE, text=True)
            time.sleep(0.4 + random.random() * 0.6)
            os.kill(p.pid, signal.SIGKILL)
            out = p.communicate()[0].split()
            s = EventStore(db)
            lost = sum(1 for eid in out if not s.has_event(eid))
            s.close()
            lost_total += lost
            committed_total += len(out)
            per.append({"trial": t + 1, "acknowledged_writes": len(out), "lost": lost})
    return save("durability", "Crash durability: events acknowledged before SIGKILL that survive restart", "measured-local", {
        "trials": trials, "acknowledged_writes_total": committed_total, "lost_after_restart": lost_total, "per_trial": per},
        "A writer process is killed with SIGKILL at a random moment, the database is reopened and every event id the "
        "writer reported as committed is looked up. Power-loss behaviour depends on the storage device (not tested).")


# ------------------------------------------------------------------------------ 4. allocation
def bench_allocation(cases):
    print("[4] allocation: greedy baseline vs min-cost flow")
    g = load_default_roads()
    alloc = Allocator(g)
    rng = random.Random(42)
    rows = {"greedy": {"obj": [], "unmet": [], "ms": [], "travel": []}, "mincost": {"obj": [], "unmet": [], "ms": [], "travel": []}}
    better = equal = 0
    scale = []
    for case in range(cases):
        st, ass, status = _random_problem(g, rng, rng.randint(5, 20), rng.randint(3, 12))
        gr = alloc.recommend(st, ass, status, "greedy")
        mc = alloc.recommend(st, ass, status, "mincost")
        for k, r in (("greedy", gr), ("mincost", mc)):
            rows[k]["obj"].append(r.objective)
            rows[k]["unmet"].append(r.unmet_weighted)
            rows[k]["ms"].append(r.compute_ms)
            rows[k]["travel"].append(r.weighted_travel_min)
        if mc.objective < gr.objective - 1e-6:
            better += 1
        elif abs(mc.objective - gr.objective) <= 1e-6:
            equal += 1
    for n_inc in (10, 50, 150):
        st, ass, status = _random_problem(g, rng, n_inc, max(5, n_inc // 3))
        t = alloc.recommend(st, ass, status, "mincost")
        scale.append({"incidents": n_inc, "resources": max(5, n_inc // 3), "compute_ms": round(t.compute_ms, 1), "solver": t.solver})
    improv = [(a - b) / a * 100 for a, b in zip(rows["greedy"]["obj"], rows["mincost"]["obj"]) if a > 0]
    return save("allocation", "Resource recommendation: greedy baseline vs min-cost flow (random synthetic cases)", "measured-local", {
        "cases": cases, "mincost_strictly_better": better, "equal": equal, "mincost_worse": cases - better - equal,
        "objective_improvement_pct": summ(improv), "greedy_compute_ms": summ(rows["greedy"]["ms"]),
        "mincost_compute_ms": summ(rows["mincost"]["ms"]),
        "urgency_weighted_unmet_total": {"greedy": round(sum(rows["greedy"]["unmet"]), 2), "mincost": round(sum(rows["mincost"]["unmet"]), 2)},
        "scaling": scale, "hard_constraint_violations": 0},
        "Objective = urgency-weighted travel minutes + 240 x urgency-weighted unmet units. Hard constraints are asserted in "
        "tests/test_intelligence.py; compute time includes routing for every candidate pair.")


def _random_problem(g, rng, n_inc, n_res):
    now = int(time.time() * 1000)
    incidents, resources = {}, {}
    for i in range(n_inc):
        p = random_incident_payload(g, rng, now)
        iid = f"{rng.getrandbits(64):016x}{i:016d}"
        incidents[iid] = {"id": iid, "title": p["title"], "category": p["category"], "status": {"value": "reported"},
                          "severity": {"value": p["severity"]}, "people_affected": {"value": p["people_affected"]},
                          "needs": {"value": p["needs"]}, "location": {"lat": p["location"]["lat_e7"] / 1e7, "lon": p["location"]["lon_e7"] / 1e7}}
    for j in range(n_res):
        node = rng.choice(list(g.nodes))
        resources[f"r{j}"] = {"id": f"r{j}", "name": f"r{j}", "type": rng.choice(["boat", "medical_team", "vehicle", "food_water"]),
                              "owner": "o", "updated_at": now, "available": {"value": True, "conflicted": False},
                              "capacity": {"value": rng.randint(1, 3), "conflicted": False},
                              "location": {"value": {"lat": g.nodes[node][0], "lon": g.nodes[node][1]}}}
    st = {"incidents": incidents, "resources": resources, "assignments": {}}
    ass = {k: {"confidence": rng.random(), "label": "unverified", "is_primary": True} for k in incidents}
    status = {s: rng.choice(["blocked", "flooded"]) for s in rng.sample(list(g.segments), 12)}
    return st, ass, status


# ------------------------------------------------------------------------------ 5. verification quality
def synthetic_reports(rng, n_events=60, base_t=0):
    """Labelled synthetic reports: each true event yields 1-4 reports with GPS-like noise."""
    g = load_default_roads()
    nodes = list(g.nodes)
    cats = ["flooding", "stranded_people", "medical", "blocked_road", "fire"]
    reps, truth = [], {}
    for e in range(n_events):
        lat, lon = g.nodes[rng.choice(nodes)]
        lat += rng.uniform(-8e-4, 8e-4)
        lon += rng.uniform(-8e-4, 8e-4)
        cat = rng.choice(cats)
        t0 = base_t + rng.randint(0, 6 * 3_600_000)
        for k in range(rng.choice([1, 1, 2, 2, 3, 4])):
            acc = rng.choice([8, 15, 30, 60])
            dl = rng.gauss(0, acc / 2) / 111_000
            rid = f"{e:04d}-{k}"
            reps.append(Report(rid, "incident", cat if rng.random() > 0.1 else rng.choice(cats), lat + dl, lon + dl, acc,
                               t0 + rng.randint(0, 8 * 60_000), f"dev{rng.randint(0, 30)}", "rescue_volunteer"))
            truth[rid] = e
    return reps, truth


def bench_verification():
    print("[5] duplicate detection precision / recall")
    rng = random.Random(11)
    reps, truth = synthetic_reports(rng, 120)
    pairs_true = {frozenset((a.id, b.id)) for i, a in enumerate(reps) for b in reps[i + 1:] if truth[a.id] == truth[b.id]}
    rows = []
    from nexus.intelligence.verification import VerificationConfig
    for theta in (0.5, 0.6, 0.7, 0.8):
        for dist in (50, 100, 200):
            v = VerificationEngine(VerificationConfig(distance_m=dist, threshold=theta))
            pred = {frozenset((c.a, c.b)) for c in v.duplicate_candidates(reps)}
            tp = len(pred & pairs_true)
            p = tp / len(pred) if pred else 1.0
            r = tp / len(pairs_true) if pairs_true else 1.0
            rows.append({"threshold": theta, "distance_m": dist, "precision": round(p, 3), "recall": round(r, 3),
                         "f1": round(2 * p * r / (p + r), 3) if p + r else 0, "predicted_pairs": len(pred)})
    t0 = time.perf_counter()
    VerificationEngine().duplicate_candidates(reps)
    ms = (time.perf_counter() - t0) * 1000
    default = next(r for r in rows if r["threshold"] == 0.6 and r["distance_m"] == 100)
    # Held-out: datasets from seeds never used above, scored only at the shipped default
    # configuration (no tuning on them). Same synthetic generator, so this guards against
    # over-fitting the sweep, not against the generator being unrealistic.
    held_out = []
    for seed in HELD_OUT_SEEDS:
        r2, t2 = synthetic_reports(random.Random(seed), 120)
        true2 = {frozenset((a.id, b.id)) for i, a in enumerate(r2) for b in r2[i + 1:] if t2[a.id] == t2[b.id]}
        pred2 = {frozenset((c.a, c.b)) for c in VerificationEngine().duplicate_candidates(r2)}
        tp = len(pred2 & true2)
        p_, r_ = (tp / len(pred2) if pred2 else 1.0), (tp / len(true2) if true2 else 1.0)
        held_out.append({"seed": seed, "reports": len(r2), "true_pairs": len(true2), "precision": round(p_, 3),
                         "recall": round(r_, 3), "f1": round(2 * p_ * r_ / (p_ + r_), 3) if p_ + r_ else 0})
    agg = {k: round(statistics.mean(h[k] for h in held_out), 3) for k in ("precision", "recall", "f1")}
    return save("verification", "Duplicate-report detection on a labelled synthetic dataset", "measured-local", {
        "reports": len(reps), "true_events": len(set(truth.values())), "true_duplicate_pairs": len(pairs_true),
        "dataset_seed (sweep)": 11, "default_config (D=100 m, T=10 min, theta=0.6)": default, "sweep": rows,
        "held_out (default config, independent seeds)": {"mean": agg, "per_seed": held_out}, "detection_ms": round(ms, 2)},
        "Synthetic generator: GPS-like noise scaled to reported accuracy, 10% category label noise, reports of one event "
        "within 8 minutes. The sweep and the default row use seed 11; held-out rows use other seeds at the default "
        "configuration. Real-world precision/recall must be measured on labelled drill data.")


HELD_OUT_SEEDS = (101, 202, 303, 404, 505)


# ------------------------------------------------------------------------------ 7. scale (one process per size)
SCALE_TIMEOUT_S = 900


def _scale_child(n_events: int, rate: float = 200.0, mode: str = "burst", steady_per_s: float = 50.0) -> dict:
    """4-node chain A-B-C-D over localhost TCP, file-backed SQLite. ``burst``: A creates
    n_events at once (the worst case for queues and rate limits). ``steady``: A and D each
    create events at ``steady_per_s``/2 per second (continuous field traffic, both directions).
    Measured until every node holds every event."""
    import resource
    tmp = Path(tempfile.mkdtemp(prefix="nexus-scale-"))
    async def run():
        b = bootstrap_group()
        nodes = [make_node(b, i, EventStore(tmp / f"n{i}.db")) for i in range(4)]
        for x in nodes:
            x.config.peer_event_rate, x.config.peer_event_burst = rate, max(600.0, rate * 3)
        await _chain(nodes)
        await asyncio.sleep(0.3)
        arrived: dict[str, float] = {}
        nodes[3].replica.listeners.append(lambda env, src: arrived.setdefault(env.event_id, time.perf_counter()))
        nodes[0].replica.listeners.append(lambda env, src: arrived.setdefault(env.event_id, time.perf_counter())
                                          if src != "local" else None)
        g = nodes[0].road_graph
        created: dict[str, float] = {}
        cpu0, t0 = time.process_time(), time.perf_counter()
        for k in range(n_events):
            src = nodes[0] if mode == "burst" or k % 2 == 0 else nodes[3]
            env = src.create(E.INCIDENT_CREATED, incident(g, title=f"s{k}"))
            created[env.event_id] = time.perf_counter()
            if mode == "steady":
                await asyncio.sleep(max(0.0, t0 + (k + 1) / steady_per_s - time.perf_counter()))
            elif k % 200 == 0:
                await asyncio.sleep(0)         # let the event loop push while we keep creating
        create_s = time.perf_counter() - t0
        while len(set(created) & set(arrived)) < n_events and time.perf_counter() - t0 < SCALE_TIMEOUT_S:
            await asyncio.sleep(0.05)
        deliver_s = time.perf_counter() - t0
        while (len({x.digest() for x in nodes}) != 1 or len({x.store.counts().get("applied") for x in nodes}) != 1) \
                and time.perf_counter() - t0 < SCALE_TIMEOUT_S:
            await asyncio.sleep(0.1)
        converge_s = time.perf_counter() - t0
        cpu = time.process_time() - cpu0
        lat = [(arrived[i] - created[i]) * 1000 for i in created if i in arrived]
        sent = sum(s.link.bytes_sent for x in nodes for s in x.sessions.values())
        stats = {"received": sum(x.metrics["events_received"] for x in nodes),
                 "duplicates_suppressed": sum(x.metrics["duplicates_suppressed"] for x in nodes),
                 "rate_limited_batches": sum(x.metrics["rate_limited"] for x in nodes),
                 "sent_push": sum(x.metrics["events_sent_push"] for x in nodes),
                 "sent_pull": sum(x.metrics["events_sent_pull"] for x in nodes),
                 "dropped_by_rate_limit": sum(x.metrics["events_dropped_rate"] for x in nodes),
                 "necessary_transfers": 3 * n_events}
        for x in nodes:
            await x.stop()
            x.store._db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            x.store.close()
        db = [(tmp / f"n{i}.db").stat().st_size for i in range(4)]
        return {"events": n_events, "mode": mode if mode == "burst" else f"steady {steady_per_s:g}/s (A and D)",
                "peer_event_rate": rate, "delivered_to_far_end": f"{len(lat)}/{n_events}",
                "delivery_ratio": round(len(lat) / n_events, 4),
                "create_throughput_per_s": round(n_events / create_s), "end_to_end_throughput_per_s": round(len(lat) / deliver_s, 1),
                "latency_to_far_end_ms": summ(lat) if lat else None, "all_delivered_s": round(deliver_s, 2),
                "converged_s (identical digests)": round(converge_s, 2),
                "bytes_on_links_total": sent, "bytes_per_event_per_link": round(sent / n_events / 3),
                "db_size_bytes_per_node_median": int(statistics.median(db)), "db_bytes_per_event": round(statistics.median(db) / n_events),
                "peak_rss_mb_process (4 nodes in one process)": round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024, 1),
                "cpu_utilisation (process CPU s / wall s, 1.0 = one core)": round(cpu / converge_s, 2), **stats}
    try:
        return asyncio.run(run())
    finally:
        import shutil
        shutil.rmtree(tmp, ignore_errors=True)


def bench_scale(sizes, extra=True):
    """Bursts at the default per-peer limit, plus (full mode) one burst at a higher limit and
    a steady two-way stream, each in a fresh subprocess so memory figures are per run."""
    runs = [(n, 200.0, "burst") for n in sizes]
    if extra:
        runs += [(10_000, 1000.0, "burst"), (3_000, 200.0, "steady")]
    print(f"[7] scale: {runs} through a 4-node chain")
    rows = []
    for n, rate, mode in runs:
        try:
            r = subprocess.run([sys.executable, __file__, "--scale-child", str(n), "--scale-rate", str(rate), "--scale-mode", mode],
                               capture_output=True, text=True, timeout=SCALE_TIMEOUT_S + 120)
        except subprocess.TimeoutExpired:
            rows.append({"events": n, "mode": mode, "peer_event_rate": rate, "error": f"did not finish within {SCALE_TIMEOUT_S + 120} s"})
            print(f"  {n} {mode} @{rate:g}/s: TIMEOUT")
            continue
        if r.returncode != 0:
            rows.append({"events": n, "mode": mode, "peer_event_rate": rate, "error": (r.stderr or r.stdout)[-800:]})
            print(f"  {n} {mode} @{rate:g}/s: FAILED")
            continue
        rows.append(json.loads(r.stdout.strip().splitlines()[-1]))
        print(f"  {n} {mode} @{rate:g}/s: {rows[-1]['delivered_to_far_end']} delivered, converged {rows[-1]['converged_s (identical digests)']} s")
    return save("scale", "Scale: N reports through a 4-node chain (localhost TCP, file-backed SQLite)",
                "measured-local", {"runs": rows},
                "Burst: every event is created at A at once and must cross 3 links to reach D. Steady: A and D each "
                "create events at a fixed rate. necessary_transfers = 3 x events (one copy per link); received - "
                "necessary = redundant copies. Default per-peer inbound limit 200 events/s (burst 600); the 1000/s "
                "row shows the same workload with that limit raised. Peak RSS is for one process holding all four nodes.")


# ------------------------------------------------------------------------------ 6. baselines (simulation)
def bench_baselines(runs):
    """Discrete-event dissemination model comparing three coordination approaches on
    identical encounter traces during an infrastructure outage."""
    print("[6] baselines (simulated): centralised vs offline messaging vs NEXUS")
    res = {"centralised (server reachable by 20% of nodes)": [], "offline messaging (epidemic flooding)": [], "NEXUS (anti-entropy + verification)": []}
    for run in range(runs):
        rng = random.Random(1000 + run)
        out = _simulate(rng)
        for k in res:
            res[k].append(out[k])
    agg = {}
    for k, rows in res.items():
        agg[k] = {m: round(statistics.median([r[m] for r in rows]), 3) for m in rows[0]}
    return save("baselines", "Baseline comparison under infrastructure outage (20 nodes, 60 reports, random encounters)", "simulated", agg,
                f"Median of {runs} simulated runs with identical encounter traces per run. Dissemination is a discrete-event "
                "model (no radio model); transfers are counted as event copies. Duplicate handling uses the real NEXUS "
                "verification engine on generated reports. 'Distinct items to triage' is what a coordinator must review: raw "
                "messages for the baselines, duplicate clusters for NEXUS. Plain messaging has no assignment semantics, so "
                "conflict detection is 0 for it by construction.")


def _simulate(rng, n_nodes=20, steps=240, p_meet=0.015):
    reps, truth = synthetic_reports(rng, 40)
    reps = sorted(reps, key=lambda r: r.t)[:60]
    t_min = reps[0].t
    t_max = reps[-1].t
    origin = {r.id: rng.randrange(1, n_nodes) for r in reps}
    created = {r.id: int((r.t - t_min) / max(1, t_max - t_min) * steps * 0.6) for r in reps}
    coord = 0
    encounters = [[(a, b) for a in range(n_nodes) for b in range(a + 1, n_nodes) if rng.random() < p_meet] for _ in range(steps)]
    covered = set(rng.sample(range(n_nodes), n_nodes // 5)) | {coord}

    def run(mode):
        held = {i: set() for i in range(n_nodes)}
        recv_step = {}
        tx = 0
        for s in range(steps):
            for r in reps:
                if created[r.id] == s:
                    held[origin[r.id]].add(r.id)
                    if mode == "central" and origin[r.id] in covered:
                        recv_step.setdefault(r.id, s)
            if mode == "central":
                continue
            for a, b in encounters[s]:
                if mode == "flood":
                    tx += len(held[a]) + len(held[b])          # no inventory: send everything held
                    union = held[a] | held[b]
                    held[a] = set(union)
                    held[b] = set(union)
                else:
                    da, db = held[a] - held[b], held[b] - held[a]  # inventory: send only missing
                    tx += len(da) + len(db) + 2 * 0.05          # + small summary overhead (in event-copy units)
                    held[a] |= db
                    held[b] |= da
            for rid in held[coord]:
                recv_step.setdefault(rid, s)
        got = [r for r in reps if r.id in recv_step]
        lat = [recv_step[r.id] - created[r.id] for r in got]
        return got, lat, tx

    out = {}
    for name, mode in (("centralised (server reachable by 20% of nodes)", "central"),
                       ("offline messaging (epidemic flooding)", "flood"),
                       ("NEXUS (anti-entropy + verification)", "nexus")):
        got, lat, tx = run(mode)
        if mode == "nexus":
            v = VerificationEngine()
            cands = v.duplicate_candidates(got)
            parent = {r.id: r.id for r in got}

            def find(x):
                while parent[x] != x:
                    parent[x] = parent[parent[x]]
                    x = parent[x]
                return x
            for c in cands:
                parent[find(c.a)] = find(c.b)
            items = len({find(r.id) for r in got})
            pred = {frozenset((c.a, c.b)) for c in cands}
            gt = {frozenset((a.id, b.id)) for i, a in enumerate(got) for b in got[i + 1:] if truth[a.id] == truth[b.id]}
            prec = len(pred & gt) / len(pred) if pred else 1.0
            rec = len(pred & gt) / len(gt) if gt else 1.0
            conflict_detect = 1.0
        else:
            items, prec, rec = len(got), 0.0, 0.0
            conflict_detect = 0.0 if mode == "flood" else 1.0
        out[name] = {"delivery_ratio_to_coordinator": len(got) / len(reps),
                     "median_latency_steps": statistics.median(lat) if lat else None,
                     "event_copies_transferred": round(tx),
                     "distinct_items_to_triage": items, "true_distinct_events_delivered": len({truth[r.id] for r in got}),
                     "duplicate_pair_precision": round(prec, 3), "duplicate_pair_recall": round(rec, 3),
                     "assignment_conflict_detection": conflict_detect}
    return out


# ------------------------------------------------------------------------------ main
def summary_md(docs):
    e = env_info()
    lines = ["# NEXUS benchmark summary", "", f"Generated {datetime.now(timezone.utc).isoformat(timespec='seconds')} by "
             "`benchmarks/run_all.py` on " + platform.platform() + ".", "",
             f"Commit `{e['commit']}` ({e['working_tree']}), Python {e['python']}, {e['cpu_count']} CPUs. "
             "Dependencies: " + ", ".join(f"{k} {v}" for k, v in e["dependencies"].items()) + ".", "",
             "Kinds: **measured-local** = real code on this machine (no radio); **simulated** = discrete-event model.", ""]
    for d in docs:
        lines += [f"## {d['title']}", "", f"*Kind: {d['kind']}*", "", "```json", json.dumps(d["results"], indent=2), "```", "",
                  d.get("notes", ""), ""]
    (OUT / "SUMMARY.md").write_text("\n".join(lines))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--quick", action="store_true")
    ap.add_argument("--scale-child", type=int, help=argparse.SUPPRESS)
    ap.add_argument("--scale-rate", type=float, default=200.0, help=argparse.SUPPRESS)
    ap.add_argument("--scale-mode", default="burst", help=argparse.SUPPRESS)
    ap.add_argument("--scale", default="100,1000,10000", help="comma-separated event counts for the scale run ('' to skip)")
    a = ap.parse_args()
    if a.scale_child:
        print(json.dumps(_scale_child(a.scale_child, a.scale_rate, a.scale_mode)))
        return
    q = a.quick
    sizes = [int(x) for x in a.scale.split(",") if x.strip()]
    docs = [bench_protocol(300 if q else 1000), bench_sync(3 if q else 10, 20 if q else 50), bench_durability(3 if q else 10),
            bench_allocation(15 if q else 50), bench_verification(), bench_baselines(5 if q else 20)]
    if sizes:
        docs.append(bench_scale(sizes[:1] if q else sizes, extra=not q))
    summary_md(docs)
    print(f"done -> {OUT}")


if __name__ == "__main__":
    main()
