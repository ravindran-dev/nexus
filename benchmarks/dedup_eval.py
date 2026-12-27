"""Duplicate-report detection: split evaluation, hard cases and calibration.

    python benchmarks/dedup_eval.py            # writes benchmarks/results/dedup_eval.json

Splits (synthetic, labelled; seeds never overlap):
  train       seeds 11-15     what the defaults were chosen on (Phase 1 sweep used seed 11)
  validation  seeds 21-25     used to compare candidate changes and to fit calibration bins
  test        seeds 101-505   scored once per configuration; never used to choose anything

Hard cases are separate generators, each aimed at one failure mode. Everything is synthetic:
these numbers show behaviour on the generator's assumptions, not real-world accuracy.
"""
from __future__ import annotations

import json
import math
import random
import statistics
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "core"))

from nexus.intelligence.verification import Report, VerificationConfig, VerificationEngine  # noqa: E402

SPLITS = {"train": (11, 12, 13, 14, 15), "validation": (21, 22, 23, 24, 25), "test": (101, 202, 303, 404, 505)}
CENTRE = (12.9800, 80.2200)      # Velachery, Chennai
CATS = ["flooding", "stranded_people", "medical", "blocked_road", "fire"]
M = 1 / 111_000                  # degrees per metre (latitude)


def jitter(rng, acc):
    """GPS-like error: the reported accuracy is roughly a 1-sigma radius."""
    return rng.gauss(0, acc / 1.5) * M, rng.gauss(0, acc / 1.5) * M


def general(rng, n_events=120, bad_gps=0.0):
    """Same shape as run_all.synthetic_reports, with independent lat/lon error, plus an
    optional fraction of reports with poor (300-2000 m) or missing (landmark only) GPS."""
    reps, truth = [], {}
    for e in range(n_events):
        lat = CENTRE[0] + rng.uniform(-0.02, 0.02)
        lon = CENTRE[1] + rng.uniform(-0.02, 0.02)
        cat, t0 = rng.choice(CATS), rng.randint(0, 6 * 3_600_000)
        for k in range(rng.choice([1, 1, 2, 2, 3, 4])):
            acc = rng.choice([8, 15, 30, 60])
            if rng.random() < bad_gps:
                acc = rng.choice([300, 800, 2000])
            dl, dn = jitter(rng, acc)
            rid = f"{e:04d}-{k}"
            reps.append(Report(rid, "incident", cat if rng.random() > 0.1 else rng.choice(CATS), lat + dl, lon + dn, acc,
                               t0 + rng.randint(0, 8 * 60_000), f"dev{rng.randint(0, 30)}", "rescue_volunteer"))
            truth[rid] = e
    return reps, truth


def same_place_different_incidents(rng, n=40):
    """Two distinct incidents at one spot (a building, a junction) within minutes:
    same category (two families on one roof) or a compatible one (fire + structural damage)."""
    reps, truth = [], {}
    pairs = [("stranded_people", "stranded_people"), ("fire", "structural_damage"), ("flooding", "blocked_road"),
             ("medical", "stranded_people"), ("fire", "medical")]
    for e in range(n):
        lat, lon = CENTRE[0] + rng.uniform(-0.02, 0.02), CENTRE[1] + rng.uniform(-0.02, 0.02)
        c1, c2 = rng.choice(pairs)
        t = rng.randint(0, 6 * 3_600_000)
        for k, c in enumerate((c1, c2)):
            dl, dn = jitter(rng, 15)
            rid = f"{e:04d}-{k}"
            reps.append(Report(rid, "incident", c, lat + dl, lon + dn, 15, t + rng.randint(0, 5 * 60_000),
                               f"dev{rng.randint(0, 30)}", "rescue_volunteer"))
            truth[rid] = f"{e}-{k}"
    return reps, truth


def same_place_later(rng, n=40):
    """One spot floods again, or a road is blocked again, 15 min to 6 h after the first report."""
    reps, truth = [], {}
    for e in range(n):
        lat, lon = CENTRE[0] + rng.uniform(-0.02, 0.02), CENTRE[1] + rng.uniform(-0.02, 0.02)
        cat, t = rng.choice(CATS), rng.randint(0, 3_600_000)
        for k, gap in enumerate((0, rng.randint(15, 360) * 60_000)):
            dl, dn = jitter(rng, 15)
            rid = f"{e:04d}-{k}"
            reps.append(Report(rid, "incident", cat, lat + dl, lon + dn, 15, t + gap, f"dev{rng.randint(0, 30)}", "rescue_volunteer"))
            truth[rid] = f"{e}-{k}"
    return reps, truth


def bad_gps_neighbours(rng, n=40):
    """Different incidents 300-1500 m apart reported by phones with poor or no GPS fix."""
    reps, truth = [], {}
    for e in range(n):
        lat, lon = CENTRE[0] + rng.uniform(-0.02, 0.02), CENTRE[1] + rng.uniform(-0.02, 0.02)
        cat, t = rng.choice(CATS), rng.randint(0, 6 * 3_600_000)
        sep = rng.uniform(300, 1500) * M
        for k, (dlat, acc) in enumerate(((0, rng.choice([500, 1000, 2000])), (sep, rng.choice([500, 1000, 2000])))):
            rid = f"{e:04d}-{k}"
            reps.append(Report(rid, "incident", cat, lat + dlat, lon, acc, t + rng.randint(0, 5 * 60_000),
                               f"dev{rng.randint(0, 30)}", "rescue_volunteer"))
            truth[rid] = f"{e}-{k}"
    return reps, truth


def bad_gps_same_event(rng, n=40):
    """The same incident, one report with a good fix and one with a poor fix."""
    reps, truth = [], {}
    for e in range(n):
        lat, lon = CENTRE[0] + rng.uniform(-0.02, 0.02), CENTRE[1] + rng.uniform(-0.02, 0.02)
        cat, t = rng.choice(CATS), rng.randint(0, 6 * 3_600_000)
        for k, acc in enumerate((15, rng.choice([300, 800, 2000]))):
            dl, dn = jitter(rng, acc)
            rid = f"{e:04d}-{k}"
            reps.append(Report(rid, "incident", cat, lat + dl, lon + dn, acc, t + rng.randint(0, 5 * 60_000),
                               f"dev{rng.randint(0, 30)}", "rescue_volunteer"))
            truth[rid] = e
    return reps, truth


def same_source_copies(rng, n=40):
    """One phone sends the same report twice (resend after no ack): a duplicate, but one source."""
    reps, truth = [], {}
    for e in range(n):
        lat, lon = CENTRE[0] + rng.uniform(-0.02, 0.02), CENTRE[1] + rng.uniform(-0.02, 0.02)
        cat, t, dev = rng.choice(CATS), rng.randint(0, 6 * 3_600_000), f"dev{e}"
        for k in range(2):
            dl, dn = jitter(rng, 15)
            rid = f"{e:04d}-{k}"
            reps.append(Report(rid, "incident", cat, lat + dl, lon + dn, 15, t + k * rng.randint(10, 120) * 1000, dev,
                               "rescue_volunteer"))
            truth[rid] = e
    return reps, truth


def true_pairs(reps, truth):
    return {frozenset((a.id, b.id)) for i, a in enumerate(reps) for b in reps[i + 1:] if truth[a.id] == truth[b.id]}


def prf(reps, truth, cfg):
    pred = {frozenset((c.a, c.b)) for c in VerificationEngine(cfg).duplicate_candidates(reps)}
    tru = true_pairs(reps, truth)
    tp = len(pred & tru)
    p = tp / len(pred) if pred else 1.0
    r = tp / len(tru) if tru else 1.0
    return {"precision": round(p, 3), "recall": round(r, 3), "f1": round(2 * p * r / (p + r), 3) if p + r else 0.0,
            "predicted": len(pred), "true": len(tru), "false_merges": len(pred - tru), "missed": len(tru - pred)}


def split_scores(cfg, gen=general, **kw):
    out = {}
    for name, seeds in SPLITS.items():
        rows = [prf(*gen(random.Random(s), **kw), cfg) for s in seeds]
        out[name] = {k: round(statistics.mean(r[k] for r in rows), 3) for k in ("precision", "recall", "f1")}
        out[name]["false_merges"] = sum(r["false_merges"] for r in rows)
        out[name]["missed"] = sum(r["missed"] for r in rows)
    return out


def hard_cases(cfg):
    gens = {"same place, different incident, same time": same_place_different_incidents,
            "same place, same category, 15 min-6 h later": same_place_later,
            "neighbouring incidents, poor or no GPS": bad_gps_neighbours,
            "same incident, one poor GPS fix": bad_gps_same_event,
            "same phone sends a report twice": same_source_copies}
    out = {}
    for name, g in gens.items():
        rows = [prf(*g(random.Random(s)), cfg) for s in SPLITS["validation"]]
        out[name] = {"false_merges": sum(r["false_merges"] for r in rows), "missed": sum(r["missed"] for r in rows),
                     "true_pairs": sum(r["true"] for r in rows), "suggested": sum(r["predicted"] for r in rows)}
    return out


def calibration(cfg, seeds):
    """Every pair that passes the hard gates (category, time window, distance), scored; then
    how often pairs in each score band are true duplicates. A calibrated score would match."""
    cfg0 = VerificationConfig(**{**cfg.__dict__, "threshold": 0.0})
    pts = []
    for s in seeds:
        reps, truth = general(random.Random(s), bad_gps=0.1)
        for c in VerificationEngine(cfg0).duplicate_candidates(reps):
            pts.append((c.score, truth[c.a] == truth[c.b]))
    bins = []
    edges = [0.0, 0.5, 0.6, 0.7, 0.8, 0.9, 1.01]
    ece = 0.0
    for lo, hi in zip(edges, edges[1:]):
        b = [(s, y) for s, y in pts if lo <= s < hi]
        if not b:
            continue
        mean_s = statistics.mean(s for s, _ in b)
        rate = sum(y for _, y in b) / len(b)
        ece += len(b) / len(pts) * abs(mean_s - rate)
        bins.append({"score_band": f"{lo:.1f}-{min(hi, 1.0):.1f}", "pairs": len(b), "mean_score": round(mean_s, 3),
                     "share_true_duplicates": round(rate, 3)})
    brier = statistics.mean((s - y) ** 2 for s, y in pts)
    return {"pairs": len(pts), "bins": bins, "expected_calibration_error": round(ece, 3), "brier": round(brier, 3)}


def text_invariance():
    """The detector does not read free text, so English and Tamil descriptions score the same."""
    a = Report("a", "incident", "flooding", 12.98, 80.22, 15, 0, "d1", "rescue_volunteer")
    b = Report("b", "incident", "flooding", 12.98005, 80.22, 15, 60_000, "d2", "rescue_volunteer")
    s = VerificationEngine().pair_score(a, b).score
    return {"text_used_by_detector": False, "score": round(s, 4),
            "note": "Report has no text field: titles/descriptions (English, Tamil, mixed) never change a score."}


def main():
    cfg = VerificationConfig()
    out = {
        "name": "dedup_eval", "kind": "measured-local (synthetic labelled data)",
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "config": {k: v for k, v in cfg.__dict__.items()},
        "splits": {"seeds": SPLITS, "clean_gps": split_scores(cfg), "with_10pct_poor_gps": split_scores(cfg, bad_gps=0.1)},
        "hard_cases (validation seeds)": hard_cases(cfg),
        "calibration (validation seeds, 10% poor GPS)": calibration(cfg, SPLITS["validation"]),
        "text": text_invariance(),
    }
    dest = ROOT / "benchmarks" / "results" / "dedup_eval.json"
    dest.write_text(json.dumps(out, indent=1))
    print(json.dumps(out, indent=1))


if __name__ == "__main__":
    main()
