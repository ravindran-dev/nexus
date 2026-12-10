"""Generate the SYNTHETIC road graph used by Operation Chennai Flood.

This is NOT real Chennai road geometry. It is a seeded, programmatic grid placed
near Velachery so that coordinates look plausible on a map. Licence: CC0 (generated).
Usage: python generate_roads.py [output.json]
"""
import json
import random
import sys
from pathlib import Path

ROWS, COLS = 6, 8
LAT0, LON0, STEP = 12.9750, 80.2150, 0.0025
rng = random.Random(2026)

nodes, segments = [], []
for r in range(ROWS):
    for c in range(COLS):
        jitter = (rng.uniform(-1, 1) * 0.0003, rng.uniform(-1, 1) * 0.0003)
        nodes.append({"id": f"n{r}{c}", "lat": round(LAT0 + r * STEP + jitter[0], 6),
                      "lon": round(LON0 + c * STEP + jitter[1], 6)})

def seg(a, b, name, klass):
    ra, ca, rb, cb = int(a[1]), int(a[2]), int(b[1]), int(b[2])
    # synthetic "canal" corridor along columns 3-4 and low-lying row 0 are flood-prone
    flood = (ca in (3, 4) and cb in (3, 4)) or (ra == 0 and rb == 0) or (ca == 3 and cb == 4)
    segments.append({"id": f"s-{a}-{b}", "a": a, "b": b, "name": name, "class": klass, "flood_prone": flood})

for r in range(ROWS):
    for c in range(COLS - 1):
        seg(f"n{r}{c}", f"n{r}{c+1}", f"Synthetic Main Rd {r+1}" if r in (2, 4) else f"Street {chr(65+r)}{c+1}",
            "arterial" if r in (2, 4) else "street")
for c in range(COLS):
    for r in range(ROWS - 1):
        seg(f"n{r}{c}", f"n{r+1}{c}", f"Cross Rd {c+1}" if c in (1, 6) else f"Lane {c+1}{chr(97+r)}",
            "arterial" if c in (1, 6) else "street")

out = {"name": "Operation Chennai Flood - SYNTHETIC road grid", "synthetic": True,
       "license": "CC0-1.0 (programmatically generated; not derived from any map provider)",
       "nodes": nodes, "segments": segments}
path = Path(sys.argv[1] if len(sys.argv) > 1 else Path(__file__).resolve().parents[2] / "core/nexus/data/chennai_synthetic_roads.json")
path.write_text(json.dumps(out, indent=1))
print(f"wrote {len(nodes)} nodes, {len(segments)} segments -> {path}")
