"""Operation Chennai Flood - reproducible SYNTHETIC scenario + group bootstrap helpers.

Everything here is synthetic and labelled ``synthetic: true`` in the signed payloads.
No real people, locations of real victims, or real resources are represented.
"""
from __future__ import annotations

import json
import random
import uuid
from dataclasses import dataclass
from pathlib import Path

from .geo.routing import RoadGraph
from .protocol.envelope import EventType as E, Priority
from .security.identity import Identity
from .security.membership import GroupConfig
from .storage.store import EventStore

DATA = Path(__file__).parent / "data"

DEVICES = [
    # name, role
    ("A - Control Room", "administrator"),
    ("B - Volunteer Relay", "rescue_volunteer"),
    ("C - Field Responder", "authorized_responder"),
    ("D - Zone Coordinator", "incident_coordinator"),
]


def grid_loc(graph: RoadGraph, node: str, d_lat: float = 0.0, d_lon: float = 0.0, accuracy_m: int = 15,
             source: str = "gps", label: str | None = None) -> dict:
    lat, lon = graph.nodes[node]
    return {"lat_e7": int(round((lat + d_lat) * 1e7)), "lon_e7": int(round((lon + d_lon) * 1e7)),
            "accuracy_m": accuracy_m, "source": source, "label": label}


def new_group(name: str = "Operation Chennai Flood (SYNTHETIC)") -> tuple[GroupConfig, Identity]:
    admin = Identity.generate()
    return GroupConfig(group_id="grp-" + uuid.uuid4().hex[:12], name=name, admin_public_key=admin.public_key_hex), admin


@dataclass
class Bootstrap:
    group: GroupConfig
    identities: list[Identity]
    roles: list[str]
    names: list[str]
    membership_events: list[dict]


def bootstrap_group(devices: list[tuple[str, str]] | None = None, admin_index: int = 0) -> Bootstrap:
    """Create a group whose administrator is ``devices[admin_index]`` and enrol every
    other device. Returns the admin-signed membership events to preload (the
    equivalent of the QR enrolment step on real devices)."""
    devices = devices or DEVICES
    group, admin = new_group()
    idents = [admin if i == admin_index else Identity.generate() for i in range(len(devices))]
    tmp_store = EventStore(":memory:")
    from .sync.replica import Replica
    rep = Replica(tmp_store, admin, group)
    events = []
    for i, (name, role) in enumerate(devices):
        if i == admin_index:
            continue
        env = rep.grant_membership(idents[i].public_key_hex, role, name, valid_days=60)
        events.append(env.to_dict())
    tmp_store.close()
    return Bootstrap(group, idents, [r for _, r in devices], [n for n, _ in devices], events)


def save_bootstrap(b: Bootstrap, out_dir: str | Path) -> list[Path]:
    """Write per-device data dirs: identity.pem, group.json, enrollment.json."""
    out = Path(out_dir)
    dirs = []
    for i, ident in enumerate(b.identities):
        d = out / f"node{chr(65 + i)}"
        d.mkdir(parents=True, exist_ok=True)
        ident.save(d / "identity.pem")
        b.group.save(d / "group.json")
        (d / "enrollment.json").write_text(json.dumps({"display_name": b.names[i], "role": b.roles[i],
                                                       "membership_events": b.membership_events}, indent=1))
        dirs.append(d)
    return dirs


# ---------------------------------------------------------------------------- scenario
RESOURCES = [
    # resource_id, type, name, capacity, grid node, owner device index
    ("boat-1", "boat", "Fishermen boat team 1 (SYNTHETIC)", 1, "n05", 2),
    ("boat-2", "boat", "Fire service boat (SYNTHETIC)", 1, "n57", 0),
    ("boat-3", "boat", "Volunteer inflatable (SYNTHETIC)", 1, "n20", 1),
    ("med-1", "medical_team", "Mobile medical unit (SYNTHETIC)", 2, "n41", 0),
    ("aid-1", "first_aid_kit", "First-aid kits depot (SYNTHETIC)", 40, "n16", 3),
    ("veh-1", "vehicle", "4x4 truck (SYNTHETIC)", 1, "n46", 3),
    ("shelter-1", "shelter", "School shelter (SYNTHETIC)", 120, "n52", 0),
    ("team-1", "rescue_team", "Volunteer rescue team (SYNTHETIC)", 6, "n31", 1),
]

# Ground-truth labels for duplicate detection evaluation: same `truth` => same real event.
INCIDENTS = [
    # key, device, category, title, node, (dlat,dlon), severity, people, needs, minutes_ago, truth, acc
    ("I1", 0, "stranded_people", "Family stranded on rooftop", "n13", (0.0001, 0.0001), 5, 5,
     [("boat", 1), ("first_aid_kit", 2)], 30, "T1", 10),
    ("I2", 2, "flooding", "Underpass flooded, water rising", "n23", (0, 0), 4, None, [("boat", 1)], 25, "T2", 20),
    ("I3", 1, "stranded_people", "Elderly residents need evacuation", "n34", (0.0002, -0.0001), 4, 8,
     [("boat", 1), ("medical_team", 1)], 20, "T3", 30),
    ("I4", 3, "medical", "Injured person needs first aid", "n44", (0, 0.0001), 3, 1, [("medical_team", 1)], 15, "T4", 15),
    ("I5", 0, "shelter_need", "Displaced families need shelter", "n42", (0, 0), 3, 40, [("shelter", 40)], 40, "T5", 50),
]
OBSERVATIONS = [
    # key, device, category, description, node, (dlat,dlon), urgency, source_type, minutes_ago, truth, acc, model?
    ("O1", 1, "stranded_people", "Saw people waving from roof near canal", "n13", (0.0003, 0.0002), 5, "human", 27, "T1", 25, None),
    ("O2", 2, "stranded_people", "Camera: 4 persons detected on rooftop", "n13", (0.0002, 0.0), 5, "model", 26, "T1", 15,
     {"model_id": "microdet-n-person", "model_version": "2.0.0.dev0", "detection_class": "person",
      "confidence_permille": 810, "count": 4}),
    ("O3", 3, "flooding", "Underpass completely under water", "n23", (0.0004, 0.0003), 4, "human", 22, "T2", 40, None),
    ("O4", 1, "medical", "Person with leg injury near market", "n44", (0.0002, 0.0002), 3, "human", 14, "T4", 20, None),
    ("O5", 3, "flooding", "Water receding on Street C5 (contradicts flooding)", "n23", (0.0006, 0.0), 2, "human", 18, "T2-contra", 30, None),
    # A separate, real event close in space but far in time: must NOT be a duplicate.
    ("O6", 2, "flooding", "Older report: drain overflow (earlier, separate event)", "n23", (0.0005, 0.0005), 2, "human", 200, "T6", 20, None),
]
ROADS = [
    # segment, status, device
    ("s-n23-n24", "flooded", 2), ("s-n13-n23", "flooded", 1), ("s-n33-n34", "blocked", 3), ("s-n03-n04", "flooded", 0),
]


def iso_minutes_ago(minutes: float, now_ms: int) -> int:
    return int(now_ms - minutes * 60_000)


class ScenarioRunner:
    """Feeds the synthetic scenario into a set of nodes (one entry per device)."""

    def __init__(self, nodes: list, graph: RoadGraph, now_ms: int):
        self.nodes, self.graph, self.now = nodes, graph, now_ms
        self.ids: dict[str, str] = {}

    def resources(self) -> None:
        for rid, rtype, name, cap, node, owner in RESOURCES:
            env = self.nodes[owner].create(E.RESOURCE_ADVERTISEMENT, {
                "resource_id": rid, "resource_type": rtype, "name": name, "capacity": cap, "available": True,
                "location": grid_loc(self.graph, node), "capabilities": [], "constraints": "", "synthetic": True},
                priority=Priority.HIGH)
            self.ids[rid] = env.event_id

    def incident(self, key: str) -> str:
        k, dev, cat, title, node, (dla, dlo), sev, people, needs, ago, truth, acc = next(i for i in INCIDENTS if i[0] == key)
        env = self.nodes[dev].create(E.INCIDENT_CREATED, {
            "category": cat, "title": title, "description": f"{title} (SYNTHETIC scenario)",
            "location": grid_loc(self.graph, node, dla, dlo, acc), "severity": sev, "people_affected": people,
            "needs": [{"resource_type": t, "units": u} for t, u in needs], "observed_at": iso_minutes_ago(ago, self.now),
            "evidence_refs": [], "synthetic": True}, priority=Priority.CRITICAL if sev >= 5 else Priority.HIGH)
        self.ids[key] = env.event_id
        return env.event_id

    def observation(self, key: str, attach: bool = False) -> str:
        k, dev, cat, desc, node, (dla, dlo), urg, src, ago, truth, acc, model = next(o for o in OBSERVATIONS if o[0] == key)
        stance = "contradicts" if truth.endswith("contra") else "supports"
        payload = {"category": cat, "description": desc, "location": grid_loc(self.graph, node, dla, dlo, acc),
                   "observed_at": iso_minutes_ago(ago, self.now), "reported_urgency": urg, "source_type": src,
                   "stance": stance, "detection": model, "evidence_ref": None, "synthetic": True}
        if attach or stance == "contradicts":
            target_truth = truth.replace("-contra", "")
            inc = next((i[0] for i in INCIDENTS if i[10] == target_truth), None)
            if inc and inc in self.ids:
                payload["incident_id"] = self.ids[inc]
        env = self.nodes[dev].create(E.INCIDENT_OBSERVATION, payload, priority=Priority.HIGH)
        self.ids[key] = env.event_id
        return env.event_id

    def roads(self) -> None:
        for seg, status, dev in ROADS:
            self.nodes[dev].report_road(seg, status, "SYNTHETIC")

    def all(self) -> None:
        self.resources()
        for i in INCIDENTS:
            self.incident(i[0])
        for o in OBSERVATIONS:
            self.observation(o[0])
        self.roads()

    def truth_pairs(self) -> set[frozenset]:
        """Ground-truth duplicate pairs among incidents and *standalone* observations."""
        items = [(i[0], i[10]) for i in INCIDENTS] + [(o[0], o[9]) for o in OBSERVATIONS]
        items = [(self.ids[k], t) for k, t in items if k in self.ids]
        pairs = set()
        for a in range(len(items)):
            for b in range(a + 1, len(items)):
                if items[a][1] == items[b][1]:
                    pairs.add(frozenset((items[a][0], items[b][0])))
        return pairs


def random_incident_payload(graph: RoadGraph, rng: random.Random, now_ms: int) -> dict:
    node = rng.choice(list(graph.nodes))
    cat = rng.choice(["flooding", "stranded_people", "medical", "blocked_road", "supply_need"])
    need = {"flooding": "boat", "stranded_people": "boat", "medical": "medical_team", "blocked_road": "vehicle",
            "supply_need": "food_water"}[cat]
    return {"category": cat, "title": f"Synthetic {cat} report", "description": "load-test (SYNTHETIC)",
            "location": grid_loc(graph, node, rng.uniform(-3e-4, 3e-4), rng.uniform(-3e-4, 3e-4), rng.choice([10, 25, 60])),
            "severity": rng.randint(1, 5), "people_affected": rng.choice([None, 1, 3, 10]),
            "needs": [{"resource_type": need, "units": 1}], "observed_at": now_ms - rng.randint(0, 3_600_000),
            "evidence_refs": [], "synthetic": True}


def load_test_grid() -> RoadGraph:
    """Deterministic grid used ONLY by tests and benchmarks (stable node ids n00..n57)."""
    from .node import DATA_DIR
    return RoadGraph.load(DATA_DIR / "testgrid_roads.json")


def make_node(b: Bootstrap, index: int, store: EventStore | None = None, graph: RoadGraph | None | str = "default"):
    """Create an enrolled NexusNode for device ``index`` of a bootstrap."""
    from .node import NexusNode, NodeConfig
    if graph == "default":
        graph = load_test_grid()
    node = NexusNode(b.identities[index], b.group, store or EventStore(":memory:"),
                     NodeConfig(display_name=b.names[index]), graph)
    for ev in b.membership_events:
        node.replica.ingest(ev, "enrollment")
    return node
