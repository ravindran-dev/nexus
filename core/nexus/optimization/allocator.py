"""Explainable emergency resource recommendation (never automatic dispatch).

Demand: open primary incidents x needs (units not yet covered by approved assignments).
Supply: available, fresh, non-conflicted resources x remaining capacity.

Hard constraints (a candidate is infeasible if any fails):
    type compatible; remaining capacity > 0; availability known and not in conflict;
    resource updated within ``stale_after``; a route exists that avoids segments
    known to be blocked/flooded for that travel mode.

Objective (both solvers):  minimise  sum  urgency_i * travel_minutes_ij * x_ij
                                    + sum  urgency_i * UNMET_PENALTY * unmet_i
    urgency_i = severity/5 * (0.4 + 0.6 * confidence) + 0.1 * min(1, people/20)

Solvers:
    greedy   - deterministic baseline: incidents by urgency, nearest feasible unit.
    mincost  - min-cost flow (OR-Tools SimpleMinCostFlow), falling back to the
               Hungarian algorithm (SciPy linear_sum_assignment) on unit-expanded
               matrices, then to greedy if neither library is installed.
Every recommendation carries its rationale, alternatives, assumptions and warnings.
"""
from __future__ import annotations

import math
import time
from dataclasses import dataclass, field
from typing import Any

from ..geo.routing import MODE_FOR_RESOURCE, SPEEDS, RoadGraph, haversine_m

UNMET_PENALTY_MIN = 240.0  # an unmet unit "costs" four hours of urgency-weighted delay
COST_SCALE = 100_000       # OR-Tools needs integer costs; large scale keeps rounding error negligible


@dataclass
class Demand:
    key: str
    incident_id: str
    title: str
    resource_type: str
    units: int
    urgency: float
    lat: float
    lon: float
    confidence: float
    label: str


@dataclass
class Supply:
    resource_id: str
    name: str
    resource_type: str
    units: int
    lat: float
    lon: float
    updated_at: int
    owner: str


@dataclass
class Candidate:
    feasible: bool
    travel_s: float
    distance_m: float
    reason: str
    route: dict | None = None


@dataclass
class AllocationResult:
    algorithm: str
    recommendations: list[dict] = field(default_factory=list)
    unmet: list[dict] = field(default_factory=list)
    excluded_resources: list[dict] = field(default_factory=list)
    objective: float = 0.0
    weighted_travel_min: float = 0.0
    unmet_units: int = 0
    unmet_weighted: float = 0.0
    compute_ms: float = 0.0
    solver: str = ""
    demands: int = 0
    supplies: int = 0

    def to_dict(self) -> dict:
        return {k: (round(v, 3) if isinstance(v, float) else v) for k, v in self.__dict__.items()}


def urgency(severity: int, confidence: float, people: int | None) -> float:
    return severity / 5 * (0.4 + 0.6 * confidence) + 0.1 * min(1.0, (people or 0) / 20)


class Allocator:
    def __init__(self, graph: RoadGraph | None, stale_after_ms: int = 2 * 3_600_000):
        self.graph = graph
        self.stale_after_ms = stale_after_ms

    # ----------------------------------------------------------------- inputs
    def build(self, state: dict, assessment: dict, road_status: dict[str, str], now_ms: int | None = None
              ) -> tuple[list[Demand], list[Supply], list[dict]]:
        now = now_ms or int(time.time() * 1000)
        approved_units_by_res: dict[str, int] = {}
        covered: dict[tuple[str, str], int] = {}
        for a in state["assignments"].values():
            if a["state"] != "approved" or a.get("confirmation") == "completed":
                continue                       # cancelled or finished bookings hold no capacity
            approved_units_by_res[a["resource_id"]] = approved_units_by_res.get(a["resource_id"], 0) + a["units"]
            res = state["resources"].get(a["resource_id"])
            if res:
                covered[(a["incident_id"], res["type"])] = covered.get((a["incident_id"], res["type"]), 0) + a["units"]
        demands = []
        for iid, inc in state["incidents"].items():
            ass = assessment.get(iid, {})
            if inc.get("tombstoned") or inc["status"]["value"] == "resolved" or not ass.get("is_primary", True):
                continue
            needs = inc["needs"]["value"] or []
            conf = ass.get("confidence", 0.3)
            u = urgency(inc["severity"]["value"] or 3, conf, inc["people_affected"]["value"])
            for n in needs:
                remaining = n["units"] - covered.get((iid, n["resource_type"]), 0)
                if remaining > 0:
                    demands.append(Demand(f"{iid}:{n['resource_type']}", iid, inc["title"], n["resource_type"], remaining,
                                          u, inc["location"]["lat"], inc["location"]["lon"], conf, ass.get("label", "unverified")))
        supplies, excluded = [], []
        for rid, res in state["resources"].items():
            reason = None
            if res["available"]["conflicted"]:
                reason = "availability reports conflict - needs human resolution"
            elif not res["available"]["value"]:
                reason = "reported unavailable"
            elif res["capacity"]["conflicted"]:
                reason = "capacity reports conflict"
            elif now - res["updated_at"] > self.stale_after_ms:
                reason = f"availability stale ({(now - res['updated_at']) // 60000} min old)"
            cap = (res["capacity"]["value"] or 0) - approved_units_by_res.get(rid, 0)
            if reason is None and cap <= 0:
                reason = "capacity fully assigned"
            if reason:
                excluded.append({"resource_id": rid, "name": res["name"], "reason": reason})
                continue
            loc = res["location"]["value"]
            supplies.append(Supply(rid, res["name"], res["type"], cap, loc["lat"], loc["lon"], res["updated_at"], res["owner"]))
        return demands, supplies, excluded

    # ----------------------------------------------------------------- costs
    def candidate(self, s: Supply, d: Demand, road_status: dict[str, str]) -> Candidate:
        if s.resource_type != d.resource_type:
            return Candidate(False, math.inf, 0, f"type {s.resource_type} does not match need {d.resource_type}")
        mode = MODE_FOR_RESOURCE.get(s.resource_type) or "walk"
        straight = haversine_m(s.lat, s.lon, d.lat, d.lon)
        if self.graph is None:
            # No local map: straight-line estimate with an explicit warning.
            return Candidate(True, straight * 1.4 / SPEEDS[mode], straight * 1.4, "no road map: straight-line x1.4 estimate")
        a, da = self.graph.nearest_node(s.lat, s.lon)
        b, db = self.graph.nearest_node(d.lat, d.lon)
        r = self.graph.route(a, b, mode, road_status)
        if not r.found:
            return Candidate(False, math.inf, straight, f"no {mode} route avoiding known blocked/flooded roads", r.to_dict())
        snap = (da + db) / SPEEDS["walk"]
        # One distance everywhere: road route plus the walk to and from the nearest road.
        return Candidate(True, r.travel_s + snap, r.distance_m + da + db, f"{mode} route", r.to_dict())

    # ----------------------------------------------------------------- solve
    def recommend(self, state: dict, assessment: dict, road_status: dict[str, str], algorithm: str = "mincost",
                  now_ms: int | None = None) -> AllocationResult:
        t0 = time.perf_counter()
        demands, supplies, excluded = self.build(state, assessment, road_status, now_ms)
        cand = {(i, j): self.candidate(s, d, road_status) for i, s in enumerate(supplies) for j, d in enumerate(demands)}
        if algorithm == "greedy":
            flows, solver = self._greedy(supplies, demands, cand), "greedy"
        else:
            flows, solver = self._mincost(supplies, demands, cand)
        res = self._explain(algorithm, solver, supplies, demands, cand, flows, excluded)
        res.compute_ms = (time.perf_counter() - t0) * 1000
        return res

    @staticmethod
    def _cost(d: Demand, c: Candidate) -> float:
        return d.urgency * (c.travel_s / 60.0)

    def _greedy(self, supplies, demands, cand) -> dict[tuple[int, int], int]:
        remaining = [s.units for s in supplies]
        flows: dict[tuple[int, int], int] = {}
        order = sorted(range(len(demands)), key=lambda j: (-demands[j].urgency, demands[j].key))
        for j in order:
            need = demands[j].units
            while need > 0:
                best = None
                for i in range(len(supplies)):
                    c = cand[(i, j)]
                    if c.feasible and remaining[i] > 0 and (best is None or (c.travel_s, supplies[i].resource_id) < best[0]):
                        best = ((c.travel_s, supplies[i].resource_id), i)
                if best is None:
                    break
                i = best[1]
                take = min(need, remaining[i])
                flows[(i, j)] = flows.get((i, j), 0) + take
                remaining[i] -= take
                need -= take
        return flows

    def _mincost(self, supplies, demands, cand) -> tuple[dict[tuple[int, int], int], str]:
        try:
            from ortools.graph.python import min_cost_flow
        except Exception:
            min_cost_flow = None
        if min_cost_flow is not None:
            return self._ortools(supplies, demands, cand, min_cost_flow), "ortools_min_cost_flow"
        try:
            from scipy.optimize import linear_sum_assignment  # noqa: F401
            return self._hungarian(supplies, demands, cand), "scipy_hungarian"
        except Exception:
            return self._greedy(supplies, demands, cand), "greedy_fallback"

    def _ortools(self, supplies, demands, cand, mcf_mod) -> dict[tuple[int, int], int]:
        mcf = mcf_mod.SimpleMinCostFlow()
        S, T = 0, 1
        rn = lambda i: 2 + i
        dn = lambda j: 2 + len(supplies) + j
        total = sum(d.units for d in demands)
        if total == 0:
            return {}
        arcs = {}
        for i, s in enumerate(supplies):
            mcf.add_arc_with_capacity_and_unit_cost(S, rn(i), s.units, 0)
        for (i, j), c in cand.items():
            if c.feasible:
                cost = int(round(self._cost(demands[j], c) * COST_SCALE))
                arcs[mcf.add_arc_with_capacity_and_unit_cost(rn(i), dn(j), demands[j].units, cost)] = (i, j)
        for j, d in enumerate(demands):
            mcf.add_arc_with_capacity_and_unit_cost(S, dn(j), d.units, int(round(d.urgency * UNMET_PENALTY_MIN * COST_SCALE)))
            mcf.add_arc_with_capacity_and_unit_cost(dn(j), T, d.units, 0)
        mcf.set_node_supply(S, total)
        mcf.set_node_supply(T, -total)
        status = mcf.solve()
        if status != mcf.OPTIMAL:
            return self._greedy(supplies, demands, cand)
        flows = {}
        for arc, key in arcs.items():
            f = mcf.flow(arc)
            if f > 0:
                flows[key] = f
        return flows

    def _hungarian(self, supplies, demands, cand) -> dict[tuple[int, int], int]:
        import numpy as np
        from scipy.optimize import linear_sum_assignment
        rows = [i for i, s in enumerate(supplies) for _ in range(min(s.units, sum(d.units for d in demands)))]
        cols = [j for j, d in enumerate(demands) for _ in range(d.units)]
        if not rows or not cols:
            return {}
        big = 1e9
        m = np.full((len(rows), len(cols) + len(cols)), 0.0)
        for r, i in enumerate(rows):
            for c, j in enumerate(cols):
                cd = cand[(i, j)]
                m[r, c] = self._cost(demands[j], cd) if cd.feasible else big
        # dummy "leave unit unused" columns at the unmet penalty, so the solver may
        # leave a demand unmet rather than take an infeasible pairing
        for c, j in enumerate(cols):
            m[:, len(cols) + c] = demands[j].urgency * UNMET_PENALTY_MIN
        ri, ci = linear_sum_assignment(m)
        flows = {}
        for r, c in zip(ri, ci):
            if c < len(cols) and m[r, c] < big:
                key = (rows[r], cols[c])
                flows[key] = flows.get(key, 0) + 1
        return flows

    # ----------------------------------------------------------------- explain
    def _explain(self, algorithm, solver, supplies, demands, cand, flows, excluded) -> AllocationResult:
        res = AllocationResult(algorithm, solver=solver, excluded_resources=excluded, demands=len(demands), supplies=len(supplies))
        met = {j: 0 for j in range(len(demands))}
        for (i, j), units in sorted(flows.items(), key=lambda kv: (-demands[kv[0][1]].urgency, kv[0])):
            s, d, c = supplies[i], demands[j], cand[(i, j)]
            met[j] += units
            cost = self._cost(d, c) * units
            res.weighted_travel_min += cost
            alts = []
            for k, s2 in enumerate(supplies):
                if k == i or s2.resource_type != d.resource_type:
                    continue
                c2 = cand[(k, j)]
                if c2.feasible:
                    alts.append({"resource_id": s2.resource_id, "name": s2.name, "eta_min": round(c2.travel_s / 60, 1),
                                 "why_not": "slower" if c2.travel_s >= c.travel_s else "reserved for a more urgent or closer incident"})
                else:
                    alts.append({"resource_id": s2.resource_id, "name": s2.name, "eta_min": None, "why_not": c2.reason})
            alts.sort(key=lambda a: (a["eta_min"] is None, a["eta_min"] or 0))
            warnings = list((c.route or {}).get("warnings", []))
            if d.label in ("unverified", "conflicting", "stale"):
                warnings.insert(0, f"incident is {d.label} - verify before committing resources")
            if self.graph is None:
                warnings.append("no local road map loaded - travel time is a straight-line estimate")
            # Badge and rationale must quote the same numbers: compute and round once.
            eta_min, dist_km = round(c.travel_s / 60, 1), round(c.distance_m / 1000, 2)
            res.recommendations.append({
                "incident_id": d.incident_id, "incident_title": d.title, "resource_id": s.resource_id,
                "resource_name": s.name, "resource_type": s.resource_type, "units": units,
                "eta_min": eta_min, "distance_km": dist_km,
                "urgency": round(d.urgency, 3), "confidence": round(d.confidence, 3), "verification": d.label,
                "score": round(max(0.0, 1 - (c.travel_s / 60) / UNMET_PENALTY_MIN), 3),
                "rationale": (f"{s.name} is a compatible {s.resource_type} with {s.units} unit(s) free; {c.reason} "
                              f"{dist_km:.2f} km, ETA ~{eta_min:g} min. Chosen by {solver} minimising urgency-weighted travel "
                              f"time across all open needs (urgency {d.urgency:.2f})."),
                "assumptions": [f"speeds: {SPEEDS}", "resource location and availability as last reported",
                                "roads without reports are assumed passable (with flood-prone penalty)"],
                "alternatives": alts[:3], "route": c.route, "warnings": warnings, "provisional": True,
            })
        for j, d in enumerate(demands):
            short = d.units - met[j]
            if short > 0:
                reasons = sorted({cand[(i, j)].reason for i in range(len(supplies)) if supplies[i].resource_type == d.resource_type and not cand[(i, j)].feasible})
                if not any(s.resource_type == d.resource_type for s in supplies):
                    reasons.append(f"no available {d.resource_type} known to this device")
                elif not reasons:
                    reasons.append("all compatible units allocated to more urgent / closer needs")
                res.unmet.append({"incident_id": d.incident_id, "incident_title": d.title, "resource_type": d.resource_type,
                                  "units_short": short, "urgency": round(d.urgency, 3), "reasons": reasons})
                res.unmet_units += short
                res.unmet_weighted += short * d.urgency
        res.objective = res.weighted_travel_min + res.unmet_weighted * UNMET_PENALTY_MIN
        return res
