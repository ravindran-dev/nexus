"""Local gateway: REST + WebSocket API for one node, and the operations dashboard.

Binds to 127.0.0.1 by default. Whoever can reach this API acts *as this device*
(its key signs what the API creates), so a non-loopback bind requires
NEXUS_API_TOKEN, sent as ``Authorization: Bearer <token>`` (or, for
the WebSocket, in its first message, ``{"t": "auth", "token": ...}``). ``RequestGuard``
checks Host, Origin and the request type on every route; see its docstring. The
API is optional: peer coordination never depends on it.
"""
from __future__ import annotations

import asyncio
import base64
import hmac
import json
import os
import time
from pathlib import Path
from typing import Any, Literal, Optional

# NOTE: every endpoint is `async def` on purpose. The node's asyncio state (sessions,
# push queues) must only be touched from the event loop thread; FastAPI would run
# plain `def` endpoints in a worker thread.
from fastapi import Depends, FastAPI, HTTPException, Request, UploadFile, WebSocket, WebSocketDisconnect, File, Form
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field

from .. import __version__
from ..protocol.envelope import EventType as E, Priority, ProtocolError
from ..protocol.schemas import export_json_schemas

STATIC = Path(__file__).parent / "static"
BENCH_DIR = Path(os.environ.get("NEXUS_BENCH_DIR", Path(__file__).resolve().parents[3] / "benchmarks" / "results"))


class _M(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ReportIn(_M):
    category: str
    title: str = Field(min_length=1, max_length=120)
    description: str = Field(default="", max_length=2000)
    lat: float
    lon: float
    accuracy_m: int = 30
    location_source: Literal["gps", "manual", "approximate", "landmark"] = "manual"
    location_label: Optional[str] = None
    severity: int = Field(ge=1, le=5)
    people_affected: Optional[int] = None
    needs: list[dict] = Field(default_factory=list)
    synthetic: bool = False


class ObservationIn(_M):
    incident_id: Optional[str] = None
    category: str
    description: str
    lat: float
    lon: float
    accuracy_m: int = 30
    reported_urgency: int = 3
    stance: Literal["supports", "contradicts"] = "supports"
    synthetic: bool = False


class ResourceIn(_M):
    resource_id: str
    resource_type: str
    name: str
    capacity: int
    available: bool = True
    lat: float
    lon: float
    accuracy_m: int = 20
    synthetic: bool = False


class ResourceUpdateIn(_M):
    available: Optional[bool] = None
    capacity: Optional[int] = None
    note: str = ""


class IncidentUpdateIn(_M):
    status: Optional[str] = None
    severity: Optional[int] = None
    people_affected: Optional[int] = None
    note: str = ""


class RoadIn(_M):
    status: Literal["blocked", "flooded", "passable", "unknown"]
    note: str = ""


class ApproveIn(_M):
    incident_id: str
    resource_id: str
    units: int = 1
    assignment_id: Optional[str] = None
    note: str = ""
    override: bool = False


class CancelIn(_M):
    reason: str


class LinkIn(_M):
    source_id: str
    target_id: str
    relation: Literal["DUPLICATE_OF", "CORROBORATES", "CONTRADICTS"]
    rationale: str = ""


class ResolveIn(_M):
    conflict_key: str
    chosen_event_id: Optional[str] = None
    note: str


class ConnectIn(_M):
    address: str


class ApproveJoinIn(_M):
    role: Literal["civilian_reporter", "rescue_volunteer", "authorized_responder", "incident_coordinator", "observer"]
    display_name: str = Field(default="", max_length=80)


class RevokeIn(_M):
    reason: str = Field(min_length=1, max_length=200)


class PartitionIn(_M):
    isolate: list[str] = Field(default_factory=list)  # peer ids this node can no longer reach


def _loc(lat: float, lon: float, acc: int, source: str = "manual", label: str | None = None) -> dict:
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        raise HTTPException(422, "coordinates out of range")
    return {"lat_e7": int(round(lat * 1e7)), "lon_e7": int(round(lon * 1e7)), "accuracy_m": int(acc), "source": source,
            "label": label}


LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}
SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}
CLIENT_HEADER = "x-nexus-client"   # custom header: a cross-site form or no-cors fetch cannot set it
MIN_TOKEN_LEN = 16
WS_AUTH_TIMEOUT_S = 5.0


def _hostname(value: str) -> str:
    """Host part of a Host header value ("127.0.0.1:8080", "[::1]:8080", "localhost")."""
    value = value.strip().lower()
    if value.startswith("["):
        return value[1:value.find("]")] if "]" in value else value
    return value.rsplit(":", 1)[0] if value.count(":") == 1 else value


def default_allowed_hosts(token: str | None) -> set[str]:
    """Loopback always. With a token (API opened to the LAN) also this machine's IPv4
    addresses, plus names listed in NEXUS_API_ALLOWED_HOSTS (comma separated)."""
    hosts = set(LOOPBACK_HOSTS)
    if token:
        from ..networking.transports import local_ipv4s
        hosts |= set(local_ipv4s())
    hosts |= {h.strip().lower() for h in os.environ.get("NEXUS_API_ALLOWED_HOSTS", "").split(",") if h.strip()}
    return hosts


class RequestGuard:
    """Browser-facing protections in front of every route, REST and WebSocket alike.

    Whoever drives this API acts as this device, and a web page the operator has open is
    a client too. CORS is not relied on: it only limits what a page can *read*.

    * Host must be an allowed name. DNS rebinding makes the browser send the attacker's
      host name, so this refuses it.
    * A WebSocket or a state-changing request that carries Origin must be same-origin.
    * A state-changing request must be ``application/json`` or carry ``X-Nexus-Client``.
      Both force a CORS preflight, which this API never approves, so a cross-site HTML
      form (including multipart uploads) cannot trigger a signed event even in a browser
      that omits Origin. curl and scripts send JSON and keep working.
    """

    def __init__(self, app, allowed_hosts: set[str]):
        self.app = app
        self.allowed_hosts = allowed_hosts

    def _refusal(self, scope, headers: dict[str, str]) -> str | None:
        host = headers.get("host", "")
        if _hostname(host) not in self.allowed_hosts:
            return "host not allowed"
        unsafe = scope["type"] == "websocket" or scope.get("method", "GET") not in SAFE_METHODS
        if not unsafe:
            return None
        origin = headers.get("origin")
        if origin is not None and origin.strip().lower() not in {f"http://{host.lower()}", f"https://{host.lower()}"}:
            return "cross-origin request refused"
        if scope["type"] == "http":
            ctype = headers.get("content-type", "").split(";")[0].strip().lower()
            if ctype != "application/json" and CLIENT_HEADER not in headers:
                return f"state-changing requests must be JSON or send the {CLIENT_HEADER} header"
        return None

    async def __call__(self, scope, receive, send):
        if scope["type"] not in ("http", "websocket"):
            return await self.app(scope, receive, send)
        headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope.get("headers", [])}
        reason = self._refusal(scope, headers)
        if reason is None:
            return await self.app(scope, receive, send)
        if scope["type"] == "websocket":
            return await send({"type": "websocket.close", "code": 4403})
        body = json.dumps({"detail": reason}).encode()
        await send({"type": "http.response.start", "status": 403,
                    "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())]})
        await send({"type": "http.response.body", "body": body})


def create_app(node, token: str | None = None, allowed_hosts: set[str] | None = None) -> FastAPI:
    app = FastAPI(title="NEXUS local gateway", version=__version__,
                  description="Local, offline API of one NEXUS node. Not a cloud service.")
    token = token or os.environ.get("NEXUS_API_TOKEN") or None
    if token is not None and len(token) < MIN_TOKEN_LEN:
        raise ValueError(f"NEXUS_API_TOKEN must be at least {MIN_TOKEN_LEN} characters (try: python -c "
                         "'import secrets; print(secrets.token_urlsafe(24))')")
    clients: set[WebSocket] = set()

    def auth(request: Request):
        if token and not hmac.compare_digest(request.headers.get("authorization", ""), f"Bearer {token}"):
            raise HTTPException(401, "missing or invalid API token")

    def act(fn, *a, **kw):
        try:
            env = fn(*a, **kw)
            return {"event_id": env.event_id, "type": env.event_type, "seq": env.seq}
        except PermissionError as exc:
            raise HTTPException(403, str(exc))
        except ProtocolError as exc:
            raise HTTPException(422, f"{exc.code}: {exc.detail}")

    def broadcast(msg: dict) -> None:
        # All endpoints are async, so node changes happen on the event loop thread.
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        for ws in list(clients):
            loop.create_task(_send(ws, msg))

    async def _send(ws: WebSocket, msg: dict) -> None:
        try:
            await ws.send_json(msg)
        except Exception:
            clients.discard(ws)

    node.change_listeners.append(broadcast)
    D = [Depends(auth)]

    # ------------------------------------------------------------------ read
    @app.get("/api/status", dependencies=D)
    async def status():
        return node.status()

    @app.get("/api/state", dependencies=D)
    async def state():
        return node.state()

    @app.get("/api/overview", dependencies=D)
    async def overview():
        st = node.state()
        ass = node.assessment()
        now = int(time.time() * 1000)
        open_inc = [i for i in st["incidents"].values() if i["status"]["value"] != "resolved"]
        sev = {str(s): 0 for s in range(1, 6)}
        for i in open_inc:
            sev[str(i["severity"]["value"])] += 1
        labels: dict[str, int] = {}
        for a in ass.values():
            labels[a["label"]] = labels.get(a["label"], 0) + 1
        deliv = node.store.delivery_states(node.node_id)
        dstates: dict[str, int] = {}
        for d in deliv.values():
            dstates[d["state"]] = dstates.get(d["state"], 0) + 1
        return {
            "status": node.status(), "open_incidents": len(open_inc), "severity": sev, "verification": labels,
            "resources_available": sum(1 for r in st["resources"].values() if r["available"]["value"] and not r["available"]["conflicted"]),
            "resources_total": len(st["resources"]), "conflicts": len(st["conflicts"]), "alerts": len(st["alerts"]),
            "connected_peers": len(node.sessions), "known_peers": len(node.store.peers()), "delivery": dstates,
            "unassigned": sum(1 for i in open_inc if not any(a["state"] == "approved" and a["incident_id"] == i["id"] for a in st["assignments"].values())),
            "stale_resources": sum(1 for r in st["resources"].values() if now - r["updated_at"] > node.allocator.stale_after_ms),
            "critical_open": sev["5"],
            "contested_bookings": sum(1 for a in st["assignments"].values() if a["confirmation"] == "contested"),
            "awaiting_owner": sum(1 for a in st["assignments"].values() if a["confirmation"] == "awaiting_owner"),
            "authority_review": len(st.get("authority_review", [])),
            "last_contact_at": max((p.get("last_seen") or 0 for p in node.store.peers()), default=0) or None,
            "data_as_of": now,
            "events": node.store.counts(),
        }

    RESPONDER_ROLES = {"authorized_responder", "incident_coordinator", "administrator"}

    def delivery_view(g, st: dict) -> dict[str, dict]:
        """Delivery of reports created on THIS device, kept apart from verification labels:
        saved_here (no other device has it) -> relayed (another device holds it) ->
        received_by_responder (a responder or coordinator device holds it) -> acknowledged
        (another member has signed an update, observation or booking about it). Nothing
        here says the report is true, only how far it has travelled."""
        deliv = node.store.delivery_states(node.node_id)
        roles = {m["node_id"]: m["role"] for m in st["members"]}
        out = {}
        for iid, inc in st["incidents"].items():
            if inc["created_by"] != node.node_id:
                continue
            d = deliv.get(iid, {})
            held = d.get("known_held_by", [])
            acked = sorted({t["by"] for t in g.timeline.get(iid, []) if t["by"] != node.node_id})
            if acked:
                state = "acknowledged"
            elif any(roles.get(h) in RESPONDER_ROLES for h in held):
                state = "received_by_responder"
            elif held:
                state = "relayed"
            else:
                state = "saved_here"
            out[iid] = {"state": state, "held_by": held, "acknowledged_by": acked}
        return out

    @app.get("/api/incidents", dependencies=D)
    async def incidents():
        st = node.state()
        ass = node.assessment()
        out = []
        for iid, inc in st["incidents"].items():
            d = dict(inc)
            d["assessment"] = ass.get(iid)
            d["assignments"] = [a for a in st["assignments"].values() if a.get("incident_id") == iid]
            out.append(d)
        out.sort(key=lambda i: (i["status"]["value"] == "resolved", -(i["severity"]["value"] or 0), -i["created_at"]))
        return out

    @app.get("/api/incidents/{iid}", dependencies=D)
    async def incident(iid: str):
        g = node.graph()
        st = g.to_dict()
        if iid not in st["incidents"]:
            raise HTTPException(404, "unknown incident")
        ass = node.assessment()
        cluster = [k for k, v in ass.items() if v["cluster_root"] == ass[iid]["cluster_root"]]
        obs = [o for o in st["observations"].values() if o.get("incident_id") == iid]
        links = [l for l in st["links"].values() if iid in (l["source"], l["target"])]
        events = []
        for e in g.timeline.get(iid, []):
            env = node.store.get_event(e["event_id"])
            events.append(dict(e, hops=env.relay.hops if env else None, received_from=env.relay.received_from if env else None))
        return {"incident": st["incidents"][iid], "assessment": ass[iid], "cluster": cluster, "observations": obs,
                "delivery": delivery_view(g, st).get(iid), "data_as_of": int(time.time() * 1000),
                "links": links, "timeline": events,
                "assignments": [a for a in st["assignments"].values() if a.get("incident_id") == iid],
                "conflicts": [c for c in st["conflicts"] if c["subject"] == iid]}

    @app.get("/api/observations", dependencies=D)
    async def observations():
        return sorted(node.state()["observations"].values(), key=lambda o: -o["created_at"])

    @app.get("/api/resources", dependencies=D)
    async def resources():
        return node.agents.call("resource", "inventory") if node.agents else list(node.state()["resources"].values())

    @app.get("/api/map", dependencies=D)
    async def map_data(graph: bool = True):
        g = node.road_graph if graph else None
        gs = node.graph()
        st = gs.to_dict()
        roads = gs.road_status_map()
        deliv = delivery_view(gs, st)
        contested = {a["incident_id"] for a in st["assignments"].values() if a["confirmation"] == "contested"}
        now = int(time.time() * 1000)
        out = {"graph": None, "incidents": [], "resources": [], "observations": [], "roads": roads, "data_as_of": now}
        if g:
            out["graph"] = {"name": g.name, "license": g.license, "synthetic": g.synthetic, "water": g.water,
                            "nodes": {k: list(v) for k, v in g.nodes.items()},
                            "segments": [{"id": s.segment_id, "a": s.a, "b": s.b, "name": s.name, "flood_prone": s.flood_prone,
                                          "class": s.road_class, "status": roads.get(s.segment_id, "unknown"),
                                          "geom": s.geom} for s in g.segments.values()]}
        ass = node.assessment()
        for i in st["incidents"].values():
            out["incidents"].append({"id": i["id"], "title": i["title"], "category": i["category"], "location": i["location"],
                                     "severity": i["severity"]["value"], "status": i["status"]["value"],
                                     "label": ass.get(i["id"], {}).get("label"), "confidence": ass.get(i["id"], {}).get("confidence"),
                                     "updated_at": i["updated_at"], "created_by": i["created_by"], "authority": i.get("authority", "valid"),
                                     "contested": i["id"] in contested, "delivery": deliv.get(i["id"], {}).get("state")})
        for r in st["resources"].values():
            out["resources"].append({"id": r["id"], "name": r["name"], "type": r["type"], "location": r["location"]["value"],
                                     "available": r["available"]["value"], "owner": r["owner"], "updated_at": r["updated_at"],
                                     "stale": now - r["updated_at"] > node.allocator.stale_after_ms})
        for o in st["observations"].values():
            out["observations"].append({"id": o["id"], "location": o["location"], "source_type": o["source_type"],
                                        "stance": o["stance"], "incident_id": o.get("incident_id")})
        return out

    @app.get("/api/recommendations", dependencies=D)
    async def recommendations(algorithm: Literal["mincost", "greedy"] = "mincost"):
        return node.recommendations(algorithm)

    @app.get("/api/allocation/compare", dependencies=D)
    async def compare():
        g, m = node.recommendations("greedy"), node.recommendations("mincost")
        keys = ("objective", "weighted_travel_min", "unmet_units", "unmet_weighted", "compute_ms", "solver")
        return {"greedy": {k: g[k] for k in keys}, "mincost": {k: m[k] for k in keys},
                "note": "computed now from this node's live state"}

    @app.get("/api/duplicates", dependencies=D)
    async def duplicates():
        return node.duplicate_suggestions()

    @app.get("/api/conflicts", dependencies=D)
    async def conflicts():
        return node.graph().conflicts()

    @app.get("/api/peers", dependencies=D)
    async def peers():
        st = node.state()
        members = {m["node_id"]: m for m in st["members"]}
        caps = st["capabilities"]
        out = []
        for p in node.store.peers():
            p = dict(p)
            p["connected"] = p["node_id"] in node.sessions
            p["member"] = members.get(p["node_id"])
            p["capabilities_advertised"] = caps.get(p["node_id"])
            p.pop("summary", None)
            out.append(p)
        return {"self": node.node_id, "peers": out, "sessions": node.sessions_info(), "members": st["members"]}

    @app.get("/api/sync", dependencies=D)
    async def sync():
        summ = node.store.summary()
        peers = node.store.peers()
        behind = {}
        for p in peers:
            s = p.get("summary")
            if not s:
                continue
            missing = sum(max(0, c - s.get("vv", {}).get(o, 0)) for o, c in summ["vv"].items())
            ahead = sum(max(0, c - summ["vv"].get(o, 0)) for o, c in s.get("vv", {}).items())
            behind[p["node_id"]] = {"they_lack": missing, "we_lack": ahead, "last_sync": p.get("last_sync")}
        return {"summary": summ, "digest": node.digest(), "peers": behind, "ingest": node.replica.stats.to_dict(),
                "metrics": dict(node.metrics), "pending": node.store.counts().get("pending", 0)}

    @app.get("/api/events", dependencies=D)
    async def events(limit: int = 100, offset: int = 0):
        return node.store.event_rows(min(limit, 500), offset)

    @app.get("/api/events/{eid}", dependencies=D)
    async def event(eid: str):
        env = node.store.get_event(eid)
        if env is None:
            raise HTTPException(404, "unknown event")
        return env.to_dict() | {"acked_by": node.store.acked_by(eid)}

    @app.get("/api/delivery", dependencies=D)
    async def delivery():
        return node.store.delivery_states(node.node_id)

    @app.get("/api/security", dependencies=D)
    async def security():
        st = node.state()
        return {"node_id": node.node_id, "fingerprint": node.status()["fingerprint"], "role": node.replica.role,
                "group": node.group.to_dict(), "members": st["members"], "alerts": st["alerts"],
                "rejected_by_reducer": st["rejected"][-50:], "quarantine": node.store.quarantined(50),
                "audit": node.store.audit_log(100), "blocked": {k: v for k, v in node.blocked_until.items() if v > time.time()},
                "ingest": node.replica.stats.to_dict()}

    @app.get("/api/agents", dependencies=D)
    async def agents():
        return {"agents": node.agents.describe() if node.agents else [], "trace": list(node.agents.trace) if node.agents else []}

    @app.post("/api/agents/{agent}/{action}", dependencies=D)
    async def agent_call(agent: str, action: str, request: Request):
        body = await request.json() if (await request.body()) else {}
        try:
            return node.agents.call(agent, action, body, caller="api")
        except KeyError as exc:
            raise HTTPException(404, str(exc))
        except (RuntimeError, ValueError) as exc:
            raise HTTPException(422, str(exc))
        except PermissionError as exc:
            raise HTTPException(403, str(exc))

    @app.get("/api/schemas")
    async def schemas():
        return export_json_schemas()

    @app.get("/api/benchmarks", dependencies=D)
    async def benchmarks():
        out = []
        if BENCH_DIR.exists():
            for p in sorted(BENCH_DIR.glob("*.json")):
                try:
                    out.append(json.loads(p.read_text()))
                except Exception:
                    pass
        return {"results": out, "source": str(BENCH_DIR),
                "note": "measured results written by benchmarks/run_all.py; nothing here is hand-entered"}

    @app.get("/api/vision", dependencies=D)
    async def vision():
        return node.detector.info() if node.detector else {"available": False, "reason": "no detector"}

    @app.post("/api/vision/detect", dependencies=D)
    async def vision_detect(file: UploadFile = File(...), lat: Optional[float] = Form(None), lon: Optional[float] = Form(None),
                            incident_id: Optional[str] = Form(None), publish: bool = Form(False)):
        if publish and (lat is None or lon is None):
            # A signed observation is permanent and replicated: never publish one at a made-up position.
            raise HTTPException(422, "lat and lon are required to publish a detection")
        if publish:
            _loc(lat, lon, 50, "gps", None)  # range check
            from ..security.roles import can_emit
            if not can_emit(node.replica.role, E.INCIDENT_OBSERVATION.value):
                raise HTTPException(403, f"role {node.replica.role} may not publish observations")
        data = await file.read(8_000_001)
        if len(data) > 8_000_000:
            raise HTTPException(413, "image too large")
        lat, lon = lat or 0.0, lon or 0.0
        try:
            return node.agents.call("perception", "detect", {"image_b64": base64.b64encode(data).decode(), "lat": lat,
                                                              "lon": lon, "incident_id": incident_id or None, "publish": publish}, "api")
        except PermissionError as exc:
            raise HTTPException(403, str(exc))
        except RuntimeError as exc:
            raise HTTPException(503, str(exc))

    @app.get("/api/export", dependencies=D)
    async def export(redact: bool = True):
        """Redacted demo log: coordinates rounded to ~1 km, free text removed."""
        rows = []
        for env in node.store.events("applied"):
            p = dict(env.payload)
            if redact:
                for k in ("description", "note", "rationale", "detail", "title"):
                    if k in p:
                        p[k] = "[redacted]"
                if isinstance(p.get("location"), dict):
                    p["location"] = dict(p["location"], lat_e7=p["location"]["lat_e7"] // 100000 * 100000,
                                         lon_e7=p["location"]["lon_e7"] // 100000 * 100000, label=None)
            rows.append({"event_id": env.event_id, "type": env.event_type, "origin": env.origin[:8], "seq": env.seq,
                         "lamport": env.lamport, "created_at": env.body["created_at"], "hops": env.relay.hops, "payload": p})
        return {"exported_at": int(time.time() * 1000), "node": node.node_id[:8], "redacted": redact, "events": rows,
                "notice": "Redacted export of this device's event log. Not an official emergency record."}

    # ------------------------------------------------------------------ write
    @app.post("/api/reports", dependencies=D)
    async def report(r: ReportIn):
        p = {"category": r.category, "title": r.title, "description": r.description,
             "location": _loc(r.lat, r.lon, r.accuracy_m, r.location_source, r.location_label), "severity": r.severity,
             "people_affected": r.people_affected, "needs": r.needs, "observed_at": int(time.time() * 1000),
             "evidence_refs": [], "synthetic": r.synthetic}
        return act(node.create, E.INCIDENT_CREATED, p, priority=Priority.CRITICAL if r.severity >= 5 else Priority.HIGH)

    @app.post("/api/observations", dependencies=D)
    async def observe(o: ObservationIn):
        p = {"incident_id": o.incident_id, "category": o.category, "description": o.description,
             "location": _loc(o.lat, o.lon, o.accuracy_m), "observed_at": int(time.time() * 1000),
             "reported_urgency": o.reported_urgency, "source_type": "human", "stance": o.stance, "synthetic": o.synthetic}
        return act(node.create, E.INCIDENT_OBSERVATION, p, priority=Priority.HIGH)

    @app.post("/api/incidents/{iid}/update", dependencies=D)
    async def update_incident(iid: str, u: IncidentUpdateIn):
        return act(node.update_incident, iid, **u.model_dump(exclude_none=True))

    @app.post("/api/resources", dependencies=D)
    async def add_resource(r: ResourceIn):
        p = {"resource_id": r.resource_id, "resource_type": r.resource_type, "name": r.name, "capacity": r.capacity,
             "available": r.available, "location": _loc(r.lat, r.lon, r.accuracy_m, "gps"), "capabilities": [],
             "constraints": "", "synthetic": r.synthetic}
        return act(node.create, E.RESOURCE_ADVERTISEMENT, p, priority=Priority.HIGH)

    @app.post("/api/resources/{rid}/update", dependencies=D)
    async def update_resource(rid: str, u: ResourceUpdateIn):
        return act(node.update_resource, rid, **u.model_dump(exclude_none=True))

    @app.post("/api/roads/{sid}", dependencies=D)
    async def road(sid: str, r: RoadIn):
        return act(node.report_road, sid, r.status, r.note)

    @app.post("/api/assignments/approve", dependencies=D)
    async def approve(a: ApproveIn):
        try:
            return act(node.approve, a.incident_id, a.resource_id, a.units, a.assignment_id, a.note, a.override)
        except ValueError as exc:
            raise HTTPException(409, str(exc))

    @app.post("/api/assignments/{aid}/acknowledge", dependencies=D)
    async def acknowledge(aid: str):
        try:
            return act(node.acknowledge_assignment, aid, False)
        except KeyError as exc:
            raise HTTPException(404, str(exc))

    @app.post("/api/assignments/{aid}/cancel", dependencies=D)
    async def cancel(aid: str, c: CancelIn):
        return act(node.cancel_assignment, aid, c.reason)

    @app.post("/api/links", dependencies=D)
    async def link(l: LinkIn):
        return act(node.create, E.OBSERVATION_LINKED, l.model_dump())

    @app.post("/api/links/{lid}/unlink", dependencies=D)
    async def unlink(lid: str, c: CancelIn):
        return act(node.create, E.OBSERVATION_UNLINKED, {"link_event_id": lid, "rationale": c.reason})

    @app.post("/api/conflicts/resolve", dependencies=D)
    async def resolve(r: ResolveIn):
        return act(node.resolve_conflict, r.conflict_key, r.chosen_event_id, r.note)

    @app.post("/api/peers/connect", dependencies=D)
    async def connect(c: ConnectIn):
        node.add_static_peer(c.address)
        ok = await node.connect(c.address)
        return {"connected": ok}

    @app.post("/api/participation", dependencies=D)
    async def participation(paused: bool):
        node.pause(paused)
        return {"paused": node.paused}

    # ------------------------------------------------------------------ joining
    @app.get("/api/join", dependencies=D)
    async def join_info():
        st = node.state()
        return {"is_admin": node.is_admin, "accept_joins": node.config.accept_joins, "code": node.join_code(),
                "group": node.group.to_dict(), "enrolled": node.replica.role is not None, "join_state": node.join_state,
                "fingerprint": node.status()["fingerprint"],
                "requests": sorted(node.join_requests.values(), key=lambda r: -r["at"]), "members": st["members"]}

    @app.get("/api/join/qr.svg", dependencies=D)
    async def join_qr():
        import io
        import segno
        buf = io.BytesIO()
        segno.make(node.join_code(), error="m").save(buf, kind="svg", scale=6, border=2, dark="#0b1220", light="#ffffff",
                                                     xmldecl=False, svgns=True)
        from fastapi.responses import Response
        return Response(buf.getvalue(), media_type="image/svg+xml")

    @app.post("/api/join/{nid}/approve", dependencies=D)
    async def join_approve(nid: str, j: ApproveJoinIn):
        if not node.is_admin:
            raise HTTPException(403, "only the group administrator can approve devices")
        try:
            env = await node.approve_join(nid, j.role, j.display_name)
        except KeyError as exc:
            raise HTTPException(404, str(exc))
        except PermissionError as exc:
            raise HTTPException(403, str(exc))
        return {"event_id": env.event_id}

    @app.post("/api/join/{nid}/reject", dependencies=D)
    async def join_reject(nid: str):
        if not node.is_admin:
            raise HTTPException(403, "only the group administrator can reject devices")
        await node.reject_join(nid)
        return {"rejected": nid}

    @app.post("/api/join/accepting", dependencies=D)
    async def join_accepting(accept: bool):
        if not node.is_admin:
            raise HTTPException(403, "admin only")
        node.config.accept_joins = accept
        return {"accept_joins": accept}

    @app.post("/api/members/{nid}/revoke", dependencies=D)
    async def revoke(nid: str, r: RevokeIn):
        if not node.is_admin:
            raise HTTPException(403, "only the group administrator can revoke devices")
        return act(node.replica.revoke_membership, nid, r.reason)

    @app.post("/api/members/{nid}/renew", dependencies=D)
    async def renew(nid: str):
        try:
            return act(node.renew_membership, nid)
        except KeyError as exc:
            raise HTTPException(404, str(exc))

    @app.post("/api/demo/partition", dependencies=D)
    async def partition(p: PartitionIn):
        """DEMO fault injection: this node treats the listed peers as out of radio range."""
        if not node.config.demo_mode:
            raise HTTPException(403, "fault injection only in demo mode")
        blocked = set(p.isolate)
        node.set_link_policy((lambda s, d: d not in blocked and s not in blocked) if blocked else None)
        node.store.audit("demo_partition", isolate=sorted(blocked))
        return {"isolated": sorted(blocked)}

    # ------------------------------------------------------------------ live
    @app.websocket("/ws")
    async def ws(websocket: WebSocket):
        # The token arrives in the first message, never in the URL, so it cannot end up in
        # access logs, browser history or a proxy's request line.
        await websocket.accept()
        if token:
            try:
                first = await asyncio.wait_for(websocket.receive_json(), WS_AUTH_TIMEOUT_S)
            except Exception:
                first = None
            supplied = first.get("token") if isinstance(first, dict) and first.get("t") == "auth" else None
            if not isinstance(supplied, str) or not hmac.compare_digest(supplied, token):
                await websocket.close(code=4401)
                return
        clients.add(websocket)
        try:
            await websocket.send_json({"kind": "hello", "node_id": node.node_id})
            while True:
                await websocket.receive_text()
        except WebSocketDisconnect:
            pass
        finally:
            clients.discard(websocket)

    if STATIC.exists():
        app.mount("/static", StaticFiles(directory=STATIC), name="static")

        @app.get("/")
        def index():
            return FileResponse(STATIC / "index.html")

    app.add_middleware(RequestGuard, allowed_hosts=allowed_hosts or default_allowed_hosts(token))

    @app.exception_handler(Exception)
    async def unhandled(request: Request, exc: Exception):
        node.store.audit("api_error", "warning", path=str(request.url.path), error=str(exc)[:200])
        return JSONResponse({"detail": "internal error"}, status_code=500)

    return app
