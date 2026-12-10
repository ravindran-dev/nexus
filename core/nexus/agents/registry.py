"""Action-oriented local agents with explicit contracts (not conversational).

Each agent advertises identity, version, capabilities, permissions, resource needs
and JSON Schemas for every action's input and output. Agents call each other only
through ``AgentRegistry.call`` with validated structured messages; every call is
recorded in a bounded trace for the Agents dashboard and the audit log.
"""
from __future__ import annotations

import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Callable, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field

from ..protocol.envelope import EventType as E, Priority
from ..protocol.schemas import (AssignmentProposed, IncidentCreated, IncidentObservation, ResourceAdvertisement,
                                ResourceUpdated)


class _In(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Empty(_In):
    pass


class DetectIn(_In):
    image_b64: str = Field(max_length=12_000_000)
    lat: float
    lon: float
    accuracy_m: int = 30
    incident_id: Optional[str] = None
    category: str = "stranded_people"
    threshold: Optional[float] = None
    publish: bool = False


class RouteIn(_In):
    from_lat: float
    from_lon: float
    to_lat: float
    to_lon: float
    mode: Literal["walk", "vehicle", "boat"] = "vehicle"
    algorithm: Literal["astar", "dijkstra"] = "astar"


class RecommendIn(_In):
    algorithm: Literal["mincost", "greedy"] = "mincost"


class ProposeIn(_In):
    incident_id: str
    resource_id: str
    units: int = 1
    algorithm: Literal["mincost", "greedy"] = "mincost"


class IncidentIdIn(_In):
    incident_id: str


@dataclass
class Action:
    name: str
    description: str
    input: type[BaseModel]
    handler: Callable[[Any], Any]
    emits: list[str] = field(default_factory=list)
    output: dict = field(default_factory=lambda: {"type": "object"})


@dataclass
class Agent:
    name: str
    version: str
    description: str
    capabilities: list[str]
    permissions: list[str]
    resources: dict
    actions: dict[str, Action]
    available: Callable[[], tuple[bool, str]] = lambda: (True, "ok")

    def descriptor(self, node_id: str) -> dict:
        ok, why = self.available()
        return {
            "id": f"nexus:{node_id[:12]}:{self.name}", "name": self.name, "version": self.version,
            "description": self.description, "capabilities": self.capabilities, "permissions": self.permissions,
            "resource_requirements": self.resources, "available": ok, "availability_reason": why,
            "actions": [{"name": a.name, "description": a.description, "input_schema": a.input.model_json_schema(),
                         "output_schema": a.output, "emits_events": a.emits} for a in self.actions.values()],
        }


class AgentRegistry:
    def __init__(self, node):
        self.node = node
        self.agents: dict[str, Agent] = {}
        self.trace: deque = deque(maxlen=300)

    def register(self, agent: Agent) -> None:
        self.agents[agent.name] = agent

    def describe(self) -> list[dict]:
        return [a.descriptor(self.node.node_id) for a in self.agents.values()]

    def call(self, agent: str, action: str, payload: dict | None = None, caller: str = "local") -> Any:
        ag = self.agents.get(agent)
        if ag is None or action not in ag.actions:
            raise KeyError(f"unknown agent action {agent}.{action}")
        ok, why = ag.available()
        if not ok:
            raise RuntimeError(f"agent {agent} unavailable: {why}")
        act = ag.actions[action]
        inp = act.input.model_validate(payload or {})
        t0 = time.perf_counter()
        status = "ok"
        try:
            out = act.handler(inp)
            return out
        except Exception as exc:
            status = f"error: {exc}"
            raise
        finally:
            self.trace.appendleft({"ts": int(time.time() * 1000), "agent": agent, "action": action, "caller": caller,
                                   "ms": round((time.perf_counter() - t0) * 1000, 2), "status": status[:200]})


def attach(node) -> AgentRegistry:
    """Create the seven standard agents for a node."""
    reg = AgentRegistry(node)

    # ---------------------------------------------------------------- perception
    def detect(i: DetectIn):
        import base64
        res = node.detector.detect(base64.b64decode(i.image_b64), i.threshold)
        out = {"result": res.to_dict(), "published_event_id": None}
        if i.publish:
            from ..intelligence.perception import detection_to_observation
            loc = {"lat_e7": int(i.lat * 1e7), "lon_e7": int(i.lon * 1e7), "accuracy_m": i.accuracy_m, "source": "gps", "label": None}
            p = detection_to_observation(res, loc, i.incident_id, i.category)
            if p:
                out["published_event_id"] = node.create(E.INCIDENT_OBSERVATION, p, priority=Priority.HIGH).event_id
        return out

    def det_avail():
        d = node.detector
        return (bool(d and d.available), d.reason if d else "no detector")

    reg.register(Agent("perception", "1.0.0", "Runs the local ONNX detector on camera frames and publishes compact, "
                       "reviewable observation metadata (no raw pixels).", ["object_detection", "person", "image"],
                       ["INCIDENT_OBSERVATION"], {"cpu": "1-4 threads", "memory_mb": 150, "model": "MicroDet-compatible ONNX"},
                       {"detect": Action("detect", "Detect objects in a JPEG/PNG image", DetectIn, detect, ["INCIDENT_OBSERVATION"]),
                        "info": Action("info", "Model availability and latency", Empty, lambda i: node.detector.info() if node.detector else {"available": False})},
                       det_avail))

    # ---------------------------------------------------------------- incident
    def create_incident(i: IncidentCreated):
        return {"event_id": node.create(E.INCIDENT_CREATED, i.model_dump(mode="json"),
                                        priority=Priority.CRITICAL if i.severity >= 5 else Priority.HIGH).event_id}

    def create_obs(i: IncidentObservation):
        return {"event_id": node.create(E.INCIDENT_OBSERVATION, i.model_dump(mode="json"), priority=Priority.HIGH).event_id}

    def incident_detail(i: IncidentIdIn):
        st = node.state()
        return {"incident": st["incidents"].get(i.incident_id), "timeline": node.graph().timeline.get(i.incident_id, [])}

    reg.register(Agent("incident", "1.0.0", "Creates, categorises and maintains incident records and observations.",
                       ["incident_reporting", "observations", "timeline"], ["INCIDENT_CREATED", "INCIDENT_OBSERVATION", "INCIDENT_UPDATED"],
                       {"cpu": "negligible"},
                       {"create": Action("create", "Create a signed incident report", type("IncidentIn", (IncidentCreated,), {"model_config": ConfigDict(extra="forbid", strict=False)}), create_incident, ["INCIDENT_CREATED"]),
                        "observe": Action("observe", "Add an observation", type("ObservationIn", (IncidentObservation,), {"model_config": ConfigDict(extra="forbid", strict=False)}), create_obs, ["INCIDENT_OBSERVATION"]),
                        "detail": Action("detail", "Incident with timeline", IncidentIdIn, incident_detail)}))

    # ---------------------------------------------------------------- verification
    reg.register(Agent("verification", "1.0.0", "Scores corroboration, detects duplicate reports and surfaces conflicts. "
                       "Never auto-merges: humans confirm links.", ["corroboration", "duplicate_detection", "conflict_detection"],
                       ["OBSERVATION_LINKED (human-confirmed)"], {"cpu": "O(n*k) per assessment"},
                       {"assess": Action("assess", "Confidence and label for every incident", Empty, lambda i: node.assessment()),
                        "duplicates": Action("duplicates", "Candidate duplicate pairs with explanations", Empty, lambda i: node.duplicate_suggestions()),
                        "conflicts": Action("conflicts", "Open conflicts needing human review", Empty, lambda i: node.graph().conflicts())}))

    # ---------------------------------------------------------------- resource
    def advertise(i: ResourceAdvertisement):
        return {"event_id": node.create(E.RESOURCE_ADVERTISEMENT, i.model_dump(mode="json"), priority=Priority.HIGH).event_id}

    def update_res(i: ResourceUpdated):
        d = i.model_dump(mode="json", exclude_none=True)
        rid = d.pop("resource_id")
        return {"event_id": node.update_resource(rid, **d).event_id}

    def inventory(i: Empty):
        st = node.state()
        now = int(time.time() * 1000)
        return [{"id": r["id"], "name": r["name"], "type": r["type"], "available": r["available"]["value"],
                 "capacity": r["capacity"]["value"], "conflicted": r["available"]["conflicted"] or r["capacity"]["conflicted"],
                 "age_min": (now - r["updated_at"]) // 60000, "owner": r["owner"]} for r in st["resources"].values()]

    reg.register(Agent("resource", "1.0.0", "Maintains local and received resource availability; flags stale/conflicting state.",
                       ["inventory", "availability", "staleness"], ["RESOURCE_ADVERTISEMENT", "RESOURCE_UPDATED"], {"cpu": "negligible"},
                       {"advertise": Action("advertise", "Advertise a resource this node owns", type("ResAdvIn", (ResourceAdvertisement,), {"model_config": ConfigDict(extra="forbid", strict=False)}), advertise, ["RESOURCE_ADVERTISEMENT"]),
                        "update": Action("update", "Update availability/capacity/location", type("ResUpdIn", (ResourceUpdated,), {"model_config": ConfigDict(extra="forbid", strict=False)}), update_res, ["RESOURCE_UPDATED"]),
                        "inventory": Action("inventory", "Current inventory view", Empty, inventory)}))

    # ---------------------------------------------------------------- routing
    def route(i: RouteIn):
        g = node.road_graph
        if g is None:
            return {"found": False, "warnings": ["no offline road map loaded on this device - use manual navigation"]}
        a, da = g.nearest_node(i.from_lat, i.from_lon)
        b, db = g.nearest_node(i.to_lat, i.to_lon)
        r = g.route(a, b, i.mode, node.graph().road_status_map(), i.algorithm).to_dict()
        r["snap_m"] = [round(da), round(db)]
        if max(da, db) > 300:
            r["warnings"].insert(0, "start/end is far from mapped roads; map data may be incomplete")
        r["coordinates"] = [list(g.nodes[n]) for n in r["nodes"]]
        return r

    reg.register(Agent("routing", "1.0.0", "Evaluates routes on the offline road graph using known blocked/flooded reports.",
                       ["astar", "dijkstra", "blocked_road_avoidance"], [], {"cpu": "ms per query (small graph)"},
                       {"route": Action("route", "Route between two points (never 'safe', only 'not known blocked')", RouteIn, route)},
                       lambda: (node.road_graph is not None, "ok" if node.road_graph else "no road map")))

    # ---------------------------------------------------------------- coordination
    def propose(i: ProposeIn):
        rec = node.recommendations(i.algorithm)
        match = next((r for r in rec["recommendations"] if r["incident_id"] == i.incident_id and r["resource_id"] == i.resource_id), None)
        if match is None:
            raise ValueError("pair is not among current feasible recommendations")
        env = node.create(E.ASSIGNMENT_PROPOSED, {
            "assignment_id": f"asg-{i.incident_id[:8]}-{i.resource_id}"[:64], "incident_id": i.incident_id,
            "resource_id": i.resource_id, "units": i.units, "score_permille": int(match["score"] * 1000),
            "rationale": match["rationale"][:1500], "algorithm": rec["solver"]}, priority=Priority.HIGH)
        return {"event_id": env.event_id}

    reg.register(Agent("coordination", "1.0.0", "Generates explainable, provisional resource assignment proposals. "
                       "Approval always requires an authorised human coordinator.", ["min_cost_flow", "hungarian", "greedy_baseline", "explanations"],
                       ["ASSIGNMENT_PROPOSED"], {"cpu": "< 2 s for demo-sized problems"},
                       {"recommend": Action("recommend", "Compute recommendations", RecommendIn, lambda i: node.recommendations(i.algorithm)),
                        "propose": Action("propose", "Publish a recommendation as a proposal (not a dispatch)", ProposeIn, propose, ["ASSIGNMENT_PROPOSED"])}))

    # ---------------------------------------------------------------- synchronization
    reg.register(Agent("synchronization", "1.0.0", "Manages authenticated anti-entropy event exchange and reconciliation with peers.",
                       ["anti_entropy", "store_and_forward", "multi_hop_relay", "partition_recovery"], [], {"network": "any adapter"},
                       {"status": Action("status", "Sync status and per-peer sessions", Empty,
                                         lambda i: {"summary": node.store.summary(), "sessions": node.sessions_info(), "digest": node.digest()})}))
    node.agents = reg
    return reg
