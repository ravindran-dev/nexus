"""Build NEXUS's offline road graph from an OpenStreetMap Overpass export.

    python tools/build_osm_roads.py raw.json core/nexus/data/velachery_roads.json

Input: Overpass JSON with road ways ("out body" + their nodes) and water features
("out geom": natural=water, waterway=*, landuse=reservoir). Output: junction-split road
segments with their real geometry, and a flood_prone flag for roads within
FLOOD_BUFFER_M of mapped water. Roads are treated as two-way (in a disaster, one-way
rules do not bind rescue boats or walkers).

Data © OpenStreetMap contributors, ODbL 1.0 (https://www.openstreetmap.org/copyright).
"""
from __future__ import annotations

import json
import math
import sys
from collections import defaultdict

FLOOD_BUFFER_M = 120.0
ARTERIAL = {"motorway", "trunk", "primary", "secondary", "tertiary", "motorway_link", "trunk_link",
            "primary_link", "secondary_link", "tertiary_link"}
R = 6_371_000.0


def hav(a, b):
    p1, p2 = math.radians(a[0]), math.radians(b[0])
    dp, dl = p2 - p1, math.radians(b[1] - a[1])
    h = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * R * math.asin(min(1.0, math.sqrt(h)))


def main(src: str, dst: str, name: str = "Velachery, Chennai") -> None:
    els = json.load(open(src))["elements"]
    coords = {e["id"]: (e["lat"], e["lon"]) for e in els if e["type"] == "node"}
    roads = [e for e in els if e["type"] == "way" and "highway" in e.get("tags", {})]
    water_lines = []
    for e in els:
        t = e.get("tags", {})
        if e["type"] == "way" and ("waterway" in t or t.get("natural") == "water" or t.get("landuse") == "reservoir") and "geometry" in e:
            water_lines.append([(g["lat"], g["lon"]) for g in e["geometry"]])
        if e["type"] == "relation" and t.get("natural") == "water":
            for m in e.get("members", []):
                if "geometry" in m:
                    water_lines.append([(g["lat"], g["lon"]) for g in m["geometry"]])

    # local equirectangular projection (metres) for water distance checks
    lat0 = sum(c[0] for c in coords.values()) / len(coords)
    kx, ky = math.cos(math.radians(lat0)) * math.pi / 180 * R, math.pi / 180 * R
    P = lambda c: (c[1] * kx, c[0] * ky)  # noqa: E731
    cell = FLOOD_BUFFER_M
    grid: dict[tuple[int, int], list] = defaultdict(list)
    for line in water_lines:
        pts = [P(c) for c in line]
        for a, b in zip(pts, pts[1:] or pts):
            for gx in range(int(min(a[0], b[0]) // cell) - 1, int(max(a[0], b[0]) // cell) + 2):
                for gy in range(int(min(a[1], b[1]) // cell) - 1, int(max(a[1], b[1]) // cell) + 2):
                    grid[(gx, gy)].append((a, b))

    def near_water(c) -> bool:
        x, y = P(c)
        for a, b in grid.get((int(x // cell), int(y // cell)), ()):
            dx, dy = b[0] - a[0], b[1] - a[1]
            L = dx * dx + dy * dy
            t = 0 if L == 0 else max(0.0, min(1.0, ((x - a[0]) * dx + (y - a[1]) * dy) / L))
            if math.hypot(x - a[0] - t * dx, y - a[1] - t * dy) <= FLOOD_BUFFER_M:
                return True
        return False

    use = defaultdict(int)
    for w in roads:
        for i, n in enumerate(w["nodes"]):
            use[n] += 2 if i in (0, len(w["nodes"]) - 1) else 1
    junction = {n for n, k in use.items() if k > 1}

    segs, used_nodes = [], set()
    for w in roads:
        t = w["tags"]
        ns = [n for n in w["nodes"] if n in coords]
        start = 0
        k = 0
        for i in range(1, len(ns)):
            if ns[i] in junction or i == len(ns) - 1:
                part = ns[start:i + 1]
                if len(part) >= 2 and part[0] != part[-1]:
                    geom = [coords[n] for n in part]
                    length = sum(hav(a, b) for a, b in zip(geom, geom[1:]))
                    if length > 1:
                        segs.append({"id": f"w{w['id']}-{k}", "a": f"o{part[0]}", "b": f"o{part[-1]}",
                                     "name": t.get("name") or t.get("name:en") or "Unnamed road",
                                     "class": "arterial" if t["highway"] in ARTERIAL else "street",
                                     "flood_prone": any(near_water(c) for c in geom[::2] + [geom[-1]]),
                                     "length_m": round(length, 1),
                                     "geom": [[round(a, 6), round(b, 6)] for a, b in geom]})
                        used_nodes.update((part[0], part[-1]))
                        k += 1
                start = i

    # keep the largest connected component: routing across islands is meaningless
    adj = defaultdict(set)
    for s in segs:
        adj[s["a"]].add(s["b"]); adj[s["b"]].add(s["a"])
    seen, best = set(), set()
    for n in adj:
        if n in seen:
            continue
        comp, stack = set(), [n]
        while stack:
            m = stack.pop()
            if m in comp:
                continue
            comp.add(m); stack.extend(adj[m] - comp)
        seen |= comp
        if len(comp) > len(best):
            best = comp
    segs = [s for s in segs if s["a"] in best]
    nodes = [{"id": f"o{n}", "lat": round(coords[n][0], 6), "lon": round(coords[n][1], 6)} for n in sorted(used_nodes) if f"o{n}" in best]
    water = [[[round(a, 6), round(b, 6)] for a, b in line] for line in water_lines if len(line) > 1]
    out = {"name": name, "synthetic": False, "source": "OpenStreetMap via Overpass API",
           "license": "© OpenStreetMap contributors, ODbL 1.0", "flood_buffer_m": FLOOD_BUFFER_M,
           "nodes": nodes, "segments": segs, "water": water}
    json.dump(out, open(dst, "w"), separators=(",", ":"))
    fp = sum(s["flood_prone"] for s in segs)
    print(f"{len(nodes)} junctions, {len(segs)} segments ({fp} flood-prone), {len(water)} water features -> {dst}")


if __name__ == "__main__":
    main(*sys.argv[1:3])
