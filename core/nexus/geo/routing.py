"""Local road graph and routing (Dijkstra and A*), with known-blocked segments.

A route is only "not known to be blocked". Unknown segments in flood-prone areas are
penalised, flooded segments are impassable for road vehicles but allowed for boats,
and every route result carries explicit warnings. Never present a route as safe.
"""
from __future__ import annotations

import heapq
import json
import math
from dataclasses import dataclass, field
from pathlib import Path

EARTH_R = 6_371_000.0


def haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * EARTH_R * math.asin(min(1.0, math.sqrt(a)))


def e7(v: int) -> float:
    return v / 1e7


# Travel speeds in metres/second by mode (conservative disaster-time assumptions).
SPEEDS = {"walk": 1.0, "vehicle": 5.5, "boat": 2.5}
MODE_FOR_RESOURCE = {
    "boat": "boat", "vehicle": "vehicle", "medical_team": "vehicle", "rescue_team": "walk",
    "first_aid_kit": "walk", "shelter": None, "comm_equipment": "walk", "food_water": "vehicle", "generator": "vehicle",
}


@dataclass
class Segment:
    segment_id: str
    a: str
    b: str
    length_m: float
    name: str = ""
    flood_prone: bool = False
    road_class: str = "street"
    geom: list | None = None  # [[lat, lon], ...] real road shape (OSM), endpoints included


@dataclass
class RouteResult:
    found: bool
    mode: str
    nodes: list[str] = field(default_factory=list)
    segments: list[str] = field(default_factory=list)
    distance_m: float = 0.0
    travel_s: float = math.inf
    warnings: list[str] = field(default_factory=list)
    expanded: int = 0
    algorithm: str = "astar"

    def to_dict(self) -> dict:
        return {"found": self.found, "mode": self.mode, "nodes": self.nodes, "segments": self.segments,
                "distance_m": round(self.distance_m, 1), "travel_s": None if math.isinf(self.travel_s) else round(self.travel_s, 1),
                "warnings": self.warnings, "expanded": self.expanded, "algorithm": self.algorithm}


class RoadGraph:
    def __init__(self, nodes: dict[str, tuple[float, float]], segments: list[Segment], name: str = "", license: str = "",
                 water: list | None = None, synthetic: bool = False):
        self.name = name
        self.license = license
        self.water = water or []
        self.synthetic = synthetic
        self.nodes = nodes
        self.segments = {s.segment_id: s for s in segments}
        self.adj: dict[str, list[tuple[str, Segment]]] = {n: [] for n in nodes}
        for s in segments:
            self.adj[s.a].append((s.b, s))
            self.adj[s.b].append((s.a, s))

    @classmethod
    def from_dict(cls, d: dict) -> "RoadGraph":
        nodes = {n["id"]: (n["lat"], n["lon"]) for n in d["nodes"]}
        segs = []
        for s in d["segments"]:
            (la, lo), (lb, lob) = nodes[s["a"]], nodes[s["b"]]
            segs.append(Segment(s["id"], s["a"], s["b"], s.get("length_m") or haversine_m(la, lo, lb, lob),
                                s.get("name", ""), s.get("flood_prone", False), s.get("class", "street"), s.get("geom")))
        return cls(nodes, segs, d.get("name", ""), d.get("license", ""), d.get("water"), bool(d.get("synthetic", False)))

    @classmethod
    def load(cls, path: str | Path) -> "RoadGraph":
        return cls.from_dict(json.loads(Path(path).read_text()))

    def nearest_node(self, lat: float, lon: float) -> tuple[str, float]:
        best, bd = None, math.inf
        for nid, (la, lo) in self.nodes.items():
            d = haversine_m(lat, lon, la, lo)
            if d < bd:
                best, bd = nid, d
        return best, bd

    def _edge_cost(self, seg: Segment, mode: str, status: dict[str, str]) -> float | None:
        st = status.get(seg.segment_id, "unknown")
        if st == "blocked" and mode != "boat":
            return None
        if st == "flooded":
            if mode == "vehicle":
                return None
            if mode == "walk":
                return seg.length_m / SPEEDS[mode] * 4.0  # wading: strongly discouraged
            return seg.length_m / SPEEDS["boat"]
        if mode == "boat":
            # boats on dry roads are carried/towed: allowed but slow
            return seg.length_m / 1.2 if st == "passable" or not seg.flood_prone else seg.length_m / SPEEDS["boat"]
        cost = seg.length_m / SPEEDS[mode]
        if st == "unknown" and seg.flood_prone:
            cost *= 1.5  # uncertainty penalty
        return cost

    def route(self, src: str, dst: str, mode: str = "vehicle", status: dict[str, str] | None = None,
              algorithm: str = "astar") -> RouteResult:
        status = status or {}
        res = RouteResult(False, mode, algorithm=algorithm)
        if src not in self.nodes or dst not in self.nodes:
            res.warnings.append("start or destination is outside the loaded map")
            return res
        vmax = max(SPEEDS.values())
        lat_d, lon_d = self.nodes[dst]

        def h(n: str) -> float:
            if algorithm != "astar":
                return 0.0
            la, lo = self.nodes[n]
            return haversine_m(la, lo, lat_d, lon_d) / vmax  # admissible: straight line at max speed

        dist = {src: 0.0}
        prev: dict[str, tuple[str, Segment]] = {}
        pq = [(h(src), 0.0, src)]
        seen = set()
        while pq:
            _, g, n = heapq.heappop(pq)
            if n in seen:
                continue
            seen.add(n)
            res.expanded += 1
            if n == dst:
                break
            for m, seg in self.adj[n]:
                c = self._edge_cost(seg, mode, status)
                if c is None:
                    continue
                ng = g + c
                if ng < dist.get(m, math.inf):
                    dist[m] = ng
                    prev[m] = (n, seg)
                    heapq.heappush(pq, (ng + h(m), ng, m))
        if dst not in dist:
            res.warnings.append("no route avoiding known blocked/flooded segments in local map data")
            return res
        path, segs, d = [dst], [], 0.0
        while path[-1] != src:
            p, seg = prev[path[-1]]
            path.append(p)
            segs.append(seg.segment_id)
            d += seg.length_m
        path.reverse()
        segs.reverse()
        res.found, res.nodes, res.segments, res.distance_m, res.travel_s = True, path, segs, d, dist[dst]
        unknown_fp = [s for s in segs if self.segments[s].flood_prone and status.get(s, "unknown") == "unknown"]
        flooded = [s for s in segs if status.get(s) == "flooded"]
        if unknown_fp:
            res.warnings.append(f"{len(unknown_fp)} flood-prone segment(s) on route have no recent report")
        if flooded:
            res.warnings.append(f"route crosses {len(flooded)} reported flooded segment(s) ({mode})")
        res.warnings.append("route is based only on reports known to this device; it is not verified safe")
        return res
