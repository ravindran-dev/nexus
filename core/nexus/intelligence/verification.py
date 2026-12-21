"""Explainable duplicate detection and corroboration scoring.

All formulas, defaults and limitations are documented in docs/AI_MODELS.md
(section "Verification engine"). Summary:

Duplicate candidate (pair a, b):
    category compatible, |t_a - t_b| <= T, d_eff = max(0, d(a,b) - (acc_a + acc_b)) <= D
    score = 0.45 * exp(-(d_eff / D)^2) + 0.35 * (1 - |dt| / T) + 0.20 * cat(a, b)
    suggested if score >= theta. Suggestions are never auto-merged: a human confirms
    with an OBSERVATION_LINKED event; originals are always retained.

Corroboration (per incident cluster), noisy-OR over *independent sources*:
    independent source = distinct signing origin node (relays never re-sign, so a
    relayed copy cannot count twice; several reports by one device count once).
    q_i     = base(source_type, role) * loc(accuracy) [* model_confidence]
    f_i     = exp(-age_i / tau)
    support = 1 - prod(1 - q_i f_i)         over supporting sources
    contra  = 1 - prod(1 - q_j f_j)         over contradicting sources
    confidence = support * (1 - 0.8 * contra)

A signature proves who reported, not that the report is true; "corroborated" never
means "proven". Low-confidence reports are shown with their uncertainty, never hidden.
"""
from __future__ import annotations

import math
import time
from dataclasses import dataclass, field

from ..geo.routing import haversine_m

COMPATIBLE = [
    {"flooding", "blocked_road"},
    {"stranded_people", "missing_person_report", "medical"},
    {"shelter_need", "supply_need"},
    {"structural_damage", "blocked_road"},
    {"fire", "structural_damage"},
]
# Prior reliability per role. Deliberately below 0.6 so that a single report can
# never reach "corroborated" territory on its own; tune on labelled drills.
ROLE_BASE = {
    "observer": 0.25, "civilian_reporter": 0.35, "rescue_volunteer": 0.45, "authorized_responder": 0.55,
    "incident_coordinator": 0.60, "administrator": 0.60,
}


@dataclass
class VerificationConfig:
    distance_m: float = 100.0          # D
    window_ms: int = 10 * 60_000       # T
    threshold: float = 0.60            # theta
    tau_ms: int = 6 * 3_600_000        # freshness decay constant
    stale_after_ms: int = 2 * 3_600_000
    model_weight: float = 0.70         # detector score is not a probability of danger
    # Location uncertainty may excuse at most this much distance. Without a cap, two phones
    # with 1 km accuracy "overlap" anywhere in a neighbourhood and unrelated incidents merge.
    max_uncertainty_credit_m: float | None = 200.0
    # Scale spatial similarity down when combined accuracy exceeds 2*D: a vague location is
    # weak evidence of being the same place, not strong evidence.
    vague_location_penalty: bool = True


def category_similarity(a: str, b: str) -> float:
    if a == b:
        return 1.0
    for grp in COMPATIBLE:
        if a in grp and b in grp:
            return 0.6
    return 0.0


@dataclass
class Report:
    """Uniform view over incidents and observations for scoring."""
    id: str
    kind: str  # "incident" | "observation"
    category: str
    lat: float
    lon: float
    accuracy_m: float
    t: int
    origin: str
    role: str | None
    source_type: str = "human"
    stance: str = "supports"
    model_conf: float | None = None
    incident_id: str | None = None
    authority: str = "valid"   # "uncertain": author's certificate expired without proof of timing


def reports_from_state(state: dict) -> list[Report]:
    out = []
    for i in state["incidents"].values():
        if i.get("tombstoned"):
            continue
        out.append(Report(i["id"], "incident", i["category"], i["location"]["lat"], i["location"]["lon"],
                          i["location"]["accuracy_m"], i["observed_at"], i["created_by"], i.get("reporter_role"),
                          authority=i.get("authority", "valid")))
    for o in state["observations"].values():
        if o.get("tombstoned"):
            continue
        det = o.get("detection")
        out.append(Report(o["id"], "observation", o["category"], o["location"]["lat"], o["location"]["lon"],
                          o["location"]["accuracy_m"], o["observed_at"], o["origin"], o.get("reporter_role"),
                          o["source_type"], o["stance"], det["confidence_permille"] / 1000 if det else None,
                          o.get("incident_id"), authority=o.get("authority", "valid")))
    return out


@dataclass
class DuplicateCandidate:
    a: str
    b: str
    score: float
    distance_m: float
    effective_distance_m: float
    dt_s: float
    category_similarity: float
    same_origin: bool
    explanation: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {"a": self.a, "b": self.b, "score": round(self.score, 3), "distance_m": round(self.distance_m, 1),
                "effective_distance_m": round(self.effective_distance_m, 1), "dt_s": round(self.dt_s, 1),
                "category_similarity": self.category_similarity, "same_origin": self.same_origin,
                "explanation": self.explanation}


class VerificationEngine:
    def __init__(self, config: VerificationConfig | None = None):
        self.cfg = config or VerificationConfig()

    # ---------------------------------------------------------------- duplicates
    def pair_score(self, a: Report, b: Report) -> DuplicateCandidate | None:
        c = self.cfg
        cat = category_similarity(a.category, b.category)
        if cat == 0:
            return None
        dt = abs(a.t - b.t)
        if dt > c.window_ms:
            return None
        d = haversine_m(a.lat, a.lon, b.lat, b.lon)
        unc = a.accuracy_m + b.accuracy_m
        credit = unc if c.max_uncertainty_credit_m is None else min(unc, c.max_uncertainty_credit_m)
        d_eff = max(0.0, d - credit)
        if d_eff > c.distance_m:
            return None
        s_sp = math.exp(-((d_eff / c.distance_m) ** 2))
        if c.vague_location_penalty and unc > 2 * c.distance_m:
            s_sp *= 2 * c.distance_m / unc
        s_t = 1 - dt / c.window_ms
        score = 0.45 * s_sp + 0.35 * s_t + 0.20 * cat
        expl = [f"{d:.0f} m apart ({d_eff:.0f} m after location uncertainty)",
                f"{dt / 1000:.0f} s apart", "same category" if cat == 1 else f"compatible categories ({a.category}/{b.category})"]
        if a.origin == b.origin:
            expl.append("same reporting device: not independent corroboration")
        return DuplicateCandidate(a.id, b.id, score, d, d_eff, dt / 1000, cat, a.origin == b.origin, expl)

    def duplicate_candidates(self, reports: list[Report], linked_pairs: set[frozenset] | None = None) -> list[DuplicateCandidate]:
        linked_pairs = linked_pairs or set()
        reps = sorted(reports, key=lambda r: r.t)
        out = []
        # sliding time window keeps this ~O(n * k)
        for i, a in enumerate(reps):
            for b in reps[i + 1:]:
                if b.t - a.t > self.cfg.window_ms:
                    break
                if frozenset((a.id, b.id)) in linked_pairs:
                    continue
                if a.incident_id and (a.incident_id == b.id or a.incident_id == b.incident_id):
                    continue  # already attached to the same incident
                if b.incident_id and b.incident_id == a.id:
                    continue
                if a.stance == "contradicts" or b.stance == "contradicts":
                    continue
                cand = self.pair_score(a, b)
                if cand and cand.score >= self.cfg.threshold:
                    out.append(cand)
        return sorted(out, key=lambda c: -c.score)

    # ---------------------------------------------------------------- clusters
    @staticmethod
    def clusters(state: dict) -> dict[str, str]:
        """Union-find over confirmed DUPLICATE_OF links and observation attachments.
        Returns member id -> cluster root (earliest incident by logical clock, then id)."""
        parent: dict[str, str] = {}

        def find(x: str) -> str:
            parent.setdefault(x, x)
            while parent[x] != x:
                parent[x] = parent[parent[x]]
                x = parent[x]
            return x

        def order(x: str) -> tuple:
            if x in state["incidents"]:
                return (0, state["incidents"][x]["lamport"], x)
            o = state["observations"].get(x)
            return (1, o["lamport"] if o else 0, x)

        def union(a: str, b: str) -> None:
            ra, rb = find(a), find(b)
            if ra != rb:
                lo, hi = sorted((ra, rb), key=order)
                parent[hi] = lo

        for iid in state["incidents"]:
            find(iid)
        for o in state["observations"].values():
            find(o["id"])
            if o.get("incident_id") in state["incidents"]:
                union(o["incident_id"], o["id"])
        for link in state["links"].values():
            if link["active"] and link["relation"] == "DUPLICATE_OF":
                union(link["source"], link["target"])
        return {k: find(k) for k in list(parent)}

    # ---------------------------------------------------------------- confidence
    def quality(self, r: Report) -> tuple[float, str]:
        if r.source_type == "model" and r.model_conf is not None:
            q, why = self.cfg.model_weight * r.model_conf, f"model detection score {r.model_conf:.2f} x {self.cfg.model_weight}"
        elif r.source_type == "sensor":
            q, why = 0.6, "sensor"
        else:
            q, why = ROLE_BASE.get(r.role or "", 0.4), f"human report by {r.role or 'unknown role'}"
        loc = 1 / (1 + r.accuracy_m / 500)
        return q * loc, f"{why}; location +/-{r.accuracy_m:.0f} m (x{loc:.2f})"

    def assess(self, state: dict, now_ms: int | None = None) -> dict[str, dict]:
        """Confidence + verification label for every incident (cluster root)."""
        now = now_ms or int(time.time() * 1000)
        reports = {r.id: r for r in reports_from_state(state)}
        roots = self.clusters(state)
        members: dict[str, list[str]] = {}
        for m, root in roots.items():
            members.setdefault(root, []).append(m)
        # CONTRADICTS links count against their target's cluster
        contra_extra: dict[str, list[str]] = {}
        for link in state["links"].values():
            if link["active"] and link["relation"] == "CONTRADICTS":
                contra_extra.setdefault(roots.get(link["target"], link["target"]), []).append(link["source"])
            if link["active"] and link["relation"] == "CORROBORATES":
                members.setdefault(roots.get(link["target"], link["target"]), []).append(link["source"])
        out = {}
        for iid, inc in state["incidents"].items():
            root = roots.get(iid, iid)
            ids = set(members.get(root, [iid]))
            sup: dict[str, tuple[float, str, int]] = {}
            con: dict[str, tuple[float, str, int]] = {}
            latest: int | None = None
            held = 0
            for mid in ids | set(contra_extra.get(root, [])):
                r = reports.get(mid)
                if r is None:
                    continue
                if r.authority != "valid":
                    held += 1     # kept for review, never counted as trusted evidence
                    continue
                q, why = self.quality(r)
                f = math.exp(-max(0, now - r.t) / self.cfg.tau_ms)
                bucket = con if (r.stance == "contradicts" or mid in contra_extra.get(root, [])) else sup
                if bucket is sup:
                    latest = r.t if latest is None else max(latest, r.t)
                prev = bucket.get(r.origin)
                if prev is None or q * f > prev[0]:
                    bucket[r.origin] = (q * f, why, r.t)
            support = 1 - math.prod(1 - v[0] for v in sup.values()) if sup else 0.0
            contra = 1 - math.prod(1 - v[0] for v in con.values()) if con else 0.0
            conf = support * (1 - 0.8 * contra)
            n_sup = len(sup)
            # A detector score is evidence to review, never verification: only devices with a
            # human (or sensor) report count towards the corroboration labels.
            n_reviewed = len({reports[m].origin for m in ids if m in reports and reports[m].source_type != "model"
                              and reports[m].origin in sup and reports[m].stance != "contradicts"})
            age = None if latest is None else now - latest
            status = inc["status"]["value"]
            if status == "resolved":
                label = "resolved"
            elif con and sup:
                label = "conflicting"
            elif age is not None and age > self.cfg.stale_after_ms:
                label = "stale"
            elif n_reviewed >= 3 and conf >= 0.8:
                label = "multi_source_corroborated"
            elif n_reviewed >= 2:
                label = "partially_corroborated"
            else:
                label = "unverified"
            factors = [f"{n_sup} independent supporting source(s)" + (f", {len(con)} contradicting" if con else "")]
            factors += [f"source {o[:8]}: {why} -> {q:.2f}" for o, (q, why, _) in sorted(sup.items())]
            factors += [f"CONTRA {o[:8]}: {why} -> {q:.2f}" for o, (q, why, _) in sorted(con.items())]
            if held:
                factors.append(f"{held} report(s) from devices with uncertain authority are not counted")
            if n_sup > n_reviewed:
                factors.append(f"{n_sup - n_reviewed} source(s) are AI detections only: they add confidence but do not verify")
            dupes_same_origin = sum(1 for mid in ids if reports.get(mid) and reports[mid].origin in sup) - n_sup
            if dupes_same_origin > 0:
                factors.append(f"{dupes_same_origin} additional report(s) from already-counted devices ignored")
            out[iid] = {"incident_id": iid, "cluster_root": root, "cluster_size": len(ids), "confidence": round(conf, 3),
                        "support": round(support, 3), "contradiction": round(contra, 3), "independent_sources": n_sup,
                        "contradicting_sources": len(con), "label": label,
                        "age_s": None if age is None else round(age / 1000), "factors": factors,
                        "is_primary": root == iid}
        return out
