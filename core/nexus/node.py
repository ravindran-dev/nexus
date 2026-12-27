"""NexusNode: the runtime every participating device runs (phone, laptop, edge box).

It owns the durable event store, the replica (validation), the transports and sync
sessions, and the derived incident graph. There is no master: any node can accept
reports, relay, derive state and compute recommendations on its own.
"""
from __future__ import annotations

import asyncio
import json
import logging
import random
import time
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from . import PROTOCOL_VERSION, __version__
from .geo.routing import RoadGraph
from .graph.reducer import GraphState, reduce_stream, state_digest
from .intelligence.verification import VerificationConfig, VerificationEngine, reports_from_state
from .optimization.allocator import Allocator
from .protocol.envelope import Envelope, EventType as E, Priority
from .security.identity import Identity, fingerprint
from .security.membership import GroupConfig
from .storage.store import EventStore
from .sync.replica import Replica
from .sync.session import SyncSession

log = logging.getLogger("nexus.node")
DATA_DIR = Path(__file__).parent / "data"
RENEW_BEFORE_MS = 7 * 86_400_000   # admin renews certificates this long before they expire
RENEW_CHECK_S = 600.0


def _ms() -> int:
    return int(time.time() * 1000)


@dataclass
class NodeConfig:
    display_name: str = "nexus-node"
    platform: str = "python"
    reconnect_min_s: float = 0.5
    reconnect_max_s: float = 15.0
    demo_mode: bool = True
    accept_joins: bool = True          # admin only: let unenrolled devices ask to join
    requested_role: str = "rescue_volunteer"  # what this device asks for when it is not enrolled
    # Inbound limit per peer (events/s, burst). Protects a device from a flooding member;
    # it is also the ceiling on one link's sync throughput.
    peer_event_rate: float = 200.0
    peer_event_burst: float = 600.0
    verification: VerificationConfig = field(default_factory=VerificationConfig)


class NexusNode:
    def __init__(self, identity: Identity, group: GroupConfig, store: EventStore, config: NodeConfig | None = None,
                 road_graph: RoadGraph | None = None):
        self.identity = identity
        self.group = group
        self.store = store
        self.config = config or NodeConfig()
        self.replica = Replica(store, identity, group)
        self.replica.listeners.append(self._on_event)
        self.road_graph = road_graph
        self.verifier = VerificationEngine(self.config.verification)
        self.allocator = Allocator(road_graph)
        self.transports: list = []
        self.discovery: list = []
        self.sessions: dict[str, SyncSession] = {}
        self.known_addresses: dict[str, dict[str, str]] = defaultdict(dict)  # peer_id/addr-key -> {address: source}
        self.static_addresses: set[str] = set()
        self.blocked_until: dict[str, float] = {}
        self.link_policy: Callable[[str, str], bool] | None = None
        self.paused = False
        self.metrics: dict[str, int] = defaultdict(int)
        self.started_at = time.time()
        self._tasks: list[asyncio.Task] = []
        self._dialing: set[str] = set()
        self._backoff: dict[str, float] = {}
        self._state_cache: tuple[int, GraphState] | None = None
        self.change_listeners: list[Callable[[dict], None]] = []
        self.join_requests: dict[str, dict] = {}  # admin: pending requests by node id
        self.join_state: str = ""                 # unenrolled device: "", "pending", "rejected"
        self.agents = None  # set by agents.registry.attach()
        self.detector = None

    @property
    def node_id(self) -> str:
        return self.identity.node_id

    # ------------------------------------------------------------------ factory
    @classmethod
    def open(cls, data_dir: str | Path, group: GroupConfig, display_name: str = "nexus-node",
             passphrase: bytes | None = None, road_graph: RoadGraph | None | str = "default", **cfg) -> "NexusNode":
        d = Path(data_dir)
        d.mkdir(parents=True, exist_ok=True)
        ident = Identity.load_or_create(d / "identity.pem", passphrase)
        store = EventStore(d / "events.db")
        if road_graph == "default":
            road_graph = load_default_roads()
        return cls(ident, group, store, NodeConfig(display_name=display_name, **cfg), road_graph)

    # ------------------------------------------------------------------ lifecycle
    async def start(self, transports: list | None = None, discovery: bool = False, mdns: bool = False) -> None:
        for t in transports or []:
            await t.start(self._on_link)
            self.transports.append(t)
        if discovery:
            from .networking.transports import UdpBeaconDiscovery
            tcp = next((t for t in self.transports if t.name == "tcp"), None)
            if tcp:
                d = UdpBeaconDiscovery(self, tcp.port)
                try:
                    await d.start()
                    self.discovery.append(d)
                except OSError as exc:
                    log.warning("UDP discovery unavailable: %s", exc)
        if mdns:
            from .networking.transports import MdnsDiscovery
            tcp = next((t for t in self.transports if t.name == "tcp"), None)
            if tcp:
                m = MdnsDiscovery(self, tcp.port)
                if await m.start():
                    self.discovery.append(m)
        self._tasks.append(asyncio.create_task(self._dial_loop()))
        if self.is_admin:
            self._tasks.append(asyncio.create_task(self._renewal_loop()))
        if self.replica.role is not None:
            self._advertise_capabilities()
        self.store.audit("node_started", node=self.node_id, version=__version__)

    async def stop(self) -> None:
        for t in self._tasks:
            t.cancel()
        for s in list(self.sessions.values()):
            await s.close("node stopping")
        for d in self.discovery:
            await d.stop()
        for t in self.transports:
            await t.stop()
        self.transports.clear()

    def _advertise_capabilities(self) -> None:
        try:
            last = self.store.kv_get("caps_advertised_at", 0)
            if _ms() - last < 3_600_000:
                return
            self.replica.create(E.CAPABILITY_ADVERTISEMENT, {
                "display_name": self.config.display_name, "platform": self.config.platform,
                "transports": [t.name for t in self.transports] or ["none"],
                "agents": [a.name for a in self.agents.agents.values()] if self.agents else [],
                "inference": [self.detector.model_id] if self.detector and self.detector.available else [],
                "battery_permille": None,
            }, priority=Priority.LOW, ttl_ms=24 * 3_600_000)
            self.store.kv_set("caps_advertised_at", _ms())
        except PermissionError:
            pass

    # ------------------------------------------------------------------ peers
    def add_static_peer(self, address: str) -> None:
        self.static_addresses.add(address)

    def on_discovered(self, peer_id: str, address: str, source: str) -> None:
        if peer_id == self.node_id:
            return
        if address not in self.known_addresses[peer_id]:
            self.store.audit("peer_discovered", peer=peer_id, address=address, source=source)
        self.known_addresses[peer_id][address] = source
        self.store.upsert_peer(peer_id, address=address, last_seen=_ms())

    def block_peer(self, peer_id: str, seconds: float, reason: str) -> None:
        self.blocked_until[peer_id] = time.time() + seconds
        self.store.upsert_peer(peer_id, blocked=1)
        self.store.audit("peer_blocked", "warning", peer=peer_id, seconds=seconds, reason=reason)

    def authorize_peer(self, peer) -> tuple[bool, str]:
        if self.paused:
            return False, "participation paused"
        if self.blocked_until.get(peer.node_id, 0) > time.time():
            return False, "blocked"
        if self.link_policy and not self.link_policy(self.node_id, peer.node_id):
            return False, "unreachable (simulated partition)"
        if peer.node_id in self.sessions:
            return False, "already connected"
        if peer.cert and self.replica.membership.public_key(peer.node_id) is None:
            self.replica.ingest(peer.cert, peer.node_id)  # admin-signed cert carried in HELLO
        pub = self.replica.membership.public_key(peer.node_id)
        if pub is None:
            if self.is_admin and self.config.accept_joins and len(self.join_requests) < 100:
                return True, "join"  # restricted session: nothing is shared until approval
            return False, "not an enrolled member of this group"
        if pub != peer.public_key:
            return False, "public key does not match enrolled certificate"
        if peer.node_id in self.replica.membership.revoked:
            return False, "membership revoked"
        return True, "ok"

    # ------------------------------------------------------------------ joining
    @property
    def is_admin(self) -> bool:
        return self.node_id == self.group.admin_node_id

    def register_join_request(self, session) -> None:
        pid = session.peer_id
        req = self.join_requests.get(pid, {})
        req.update(node_id=pid, public_key=session.link.peer.public_key, fingerprint=fingerprint(session.link.peer.public_key),
                   address=session.address, connected=True, at=req.get("at", _ms()))
        req.setdefault("display_name", "")
        req.setdefault("requested_role", "rescue_volunteer")
        req.setdefault("platform", "")
        self.join_requests[pid] = req
        self.store.audit("join_requested", peer=pid, address=session.address)
        asyncio.create_task(self._send_join_status(session, "pending"))
        self._emit({"kind": "join", "peer": pid, "state": "pending"})

    def update_join_request(self, pid: str, msg: dict) -> None:
        req = self.join_requests.get(pid)
        if req is None:
            return
        from .security.roles import Role
        role = msg.get("requested_role")
        req.update(display_name=str(msg.get("display_name", ""))[:80], platform=str(msg.get("platform", ""))[:20],
                   requested_role=role if role in Role._value2member_map_ and role != "administrator" else "rescue_volunteer")
        self._emit({"kind": "join", "peer": pid, "state": "pending"})

    @staticmethod
    async def _send_join_status(session, state: str) -> None:
        from .protocol.envelope import LinkMessage as L
        try:
            await session.link.send({"t": L.JOIN_STATUS.value, "state": state})
        except Exception:
            pass

    async def approve_join(self, node_id: str, role: str, display_name: str) -> Envelope:
        req = self.join_requests.get(node_id)
        if req is None:
            raise KeyError("no pending join request from this device")
        if role == "administrator":
            raise PermissionError("the administrator role cannot be granted")
        env = self.replica.grant_membership(req["public_key"], role, display_name or req["display_name"] or node_id[:8])
        del self.join_requests[node_id]
        s = self.sessions.get(node_id)
        if s and s.joining:
            await s.upgrade()
        self._emit({"kind": "join", "peer": node_id, "state": "approved"})
        return env

    async def reject_join(self, node_id: str) -> None:
        self.join_requests.pop(node_id, None)
        s = self.sessions.get(node_id)
        if s:
            await self._send_join_status(s, "rejected")
            await s.close("join rejected")
        self.block_peer(node_id, seconds=600, reason="join rejected")
        self._emit({"kind": "join", "peer": node_id, "state": "rejected"})

    def renew_membership(self, node_id: str, valid_days: int = 30) -> Envelope:
        """Admin: issue a fresh certificate for an existing member (same key, role and name)."""
        if not self.is_admin:
            raise PermissionError("only the group administrator can renew devices")
        m = self.replica.membership
        cert = m.certs.get(node_id)
        if cert is None or cert.grant_event_id == "genesis":
            raise KeyError("no renewable member with this node id")
        if node_id in m.revoked:
            raise PermissionError("this device was removed from the group")
        env = self.replica.grant_membership(cert.public_key, cert.role, cert.display_name, valid_days)
        self.store.audit("membership_renewed", peer=node_id)
        return env

    def renew_expiring(self, within_ms: int = RENEW_BEFORE_MS) -> list[str]:
        """Admin: renew every member whose certificate expires within ``within_ms``."""
        if not self.is_admin:
            return []
        m, now, renewed = self.replica.membership, _ms(), []
        for cert in list(m.certs.values()):
            if cert.grant_event_id == "genesis" or cert.node_id in m.revoked or cert.valid_until - now > within_ms:
                continue
            try:
                self.renew_membership(cert.node_id)
                renewed.append(cert.node_id)
            except Exception as exc:  # noqa: BLE001
                log.warning("could not renew %s: %s", cert.node_id[:8], exc)
        return renewed

    async def _renewal_loop(self) -> None:
        """Certificates expire (30 days by default). The administrator's node renews members
        before that, so a long deployment keeps working while the admin device is on."""
        while True:
            self.renew_expiring()
            self.checkpoint()
            await asyncio.sleep(RENEW_CHECK_S)

    def checkpoint(self) -> Envelope | None:
        """Administrator: sign references to each member's latest event (at most 32, the
        newest first). A reference proves the event already existed at the administrator's
        signed time, which anchors that member's history before any later expiry
        (security/authority.py). Carried by an ordinary capability advert, so peers that
        predate checkpoints still accept and relay it."""
        if not self.is_admin:
            return None
        latest: dict[str, tuple[int, str]] = {}
        for env in self.store.events("applied"):
            if env.origin != self.node_id and env.event_type not in (E.MEMBERSHIP_GRANTED.value, E.MEMBERSHIP_REVOKED.value):
                if env.origin not in latest or env.seq > latest[env.origin][0]:
                    latest[env.origin] = (env.seq, env.event_id)
        done = self.store.kv_get("checkpoint_seqs", {}) or {}
        fresh = {o: v for o, v in latest.items() if done.get(o, 0) < v[0]}
        if not fresh:
            return None
        refs = [eid for _, eid in sorted(fresh.values(), reverse=True)][:32]
        env = self.replica.create(E.CAPABILITY_ADVERTISEMENT, {
            "display_name": self.config.display_name, "platform": self.config.platform,
            "transports": [t.name for t in self.transports] or ["none"], "agents": [], "inference": [],
            "battery_permille": None}, priority=Priority.LOW, refs=refs)
        done.update({o: v[0] for o, v in fresh.items() if v[1] in refs})
        self.store.kv_set("checkpoint_seqs", done)
        return env

    def join_code(self) -> str:
        """Everything a new device needs to find and verify this group: group id and name,
        the admin public key (trust anchor), and this device's reachable addresses."""
        import base64
        from .networking.transports import local_ipv4s
        port = next((t.port for t in self.transports if t.name == "tcp"), None)
        addrs = [f"{ip}:{port}" for ip in local_ipv4s()] if port else []
        raw = json.dumps({"v": 1, "g": self.group.group_id, "n": self.group.name, "k": self.group.admin_public_key, "an": self.group.admin_name,
                          "a": addrs}, separators=(",", ":")).encode()
        return "NEXUS1:" + base64.urlsafe_b64encode(raw).decode().rstrip("=")

    def own_cert(self) -> dict | None:
        for env in self.store.events("applied", [E.MEMBERSHIP_GRANTED.value]):
            if env.payload["node_id"] == self.node_id:
                return env.to_dict()
        return None

    def capability_summary(self) -> dict:
        return {"name": self.config.display_name, "platform": self.config.platform, "v": __version__}

    def peer_status(self) -> dict:
        return {"display_name": self.config.display_name, "events": self.store.counts().get("applied", 0),
                "peers": len(self.sessions)}

    async def connect(self, address: str, transport_name: str = "tcp") -> bool:
        t = next((t for t in self.transports if t.name == transport_name), None)
        if t is None or address in self._dialing:
            return False
        self._dialing.add(address)
        try:
            link = await t.connect(address)
        except Exception as exc:
            log.debug("dial %s failed: %s", address, exc)
            return False
        finally:
            self._dialing.discard(address)
        await self._on_link(link, t.name, address)
        return True

    async def _on_link(self, link, transport: str, address: str) -> None:
        pid = link.peer.node_id
        if pid in self.sessions:
            # Simultaneous dial: keep the link initiated by the lower node id.
            keep_new = (link.initiator and self.node_id < pid) or (not link.initiator and pid < self.node_id)
            if not keep_new:
                await link.close()
                return
            await self.sessions[pid].close("duplicate link")
        s = SyncSession(self, link, transport, address)
        self.sessions[pid] = s
        self.metrics["sessions_opened"] += 1
        self._backoff.pop(address, None)
        with self.store._lock:
            self.store._db.execute("UPDATE peers SET sessions=sessions+1 WHERE node_id=?", (pid,))
        asyncio.create_task(s.run())
        self._emit({"kind": "peer", "peer": pid, "state": "connected"})

    def _session_closed(self, s: SyncSession) -> None:
        if self.sessions.get(s.peer_id) is s:
            del self.sessions[s.peer_id]
            self._emit({"kind": "peer", "peer": s.peer_id, "state": "disconnected"})

    async def _dial_loop(self) -> None:
        """Automatic reconnection with exponential backoff + jitter."""
        next_try: dict[str, float] = {}
        while True:
            await asyncio.sleep(0.25)
            if self.paused:
                continue
            now = time.monotonic()
            targets: list[tuple[str, str | None]] = [(a, None) for a in self.static_addresses]
            for pid, addrs in list(self.known_addresses.items()):
                if pid in self.sessions or self.blocked_until.get(pid, 0) > time.time():
                    continue
                targets.extend((a, pid) for a in addrs)
            connected_addrs = {s.address for s in self.sessions.values()}
            for addr, pid in targets:
                if addr in connected_addrs or (pid and pid in self.sessions) or now < next_try.get(addr, 0):
                    continue
                b = self._backoff.get(addr, self.config.reconnect_min_s)
                next_try[addr] = now + b * (0.7 + 0.6 * random.random())
                self._backoff[addr] = min(self.config.reconnect_max_s, b * 2)
                transport = "memory" if any(t.name == "memory" for t in self.transports) and ":" not in addr else "tcp"
                asyncio.create_task(self.connect(addr, transport))

    def set_link_policy(self, fn: Callable[[str, str], bool] | None) -> None:
        """Fault injection: fn(src, dst) -> reachable? Existing links that become
        unreachable are closed, as if the radio went out of range."""
        self.link_policy = fn
        if fn:
            for pid, s in list(self.sessions.items()):
                if not fn(self.node_id, pid):
                    asyncio.create_task(s.close("out of range (simulated)"))

    def pause(self, paused: bool = True) -> None:
        self.paused = paused
        self.store.audit("participation_paused" if paused else "participation_resumed")
        if paused:
            for s in list(self.sessions.values()):
                asyncio.create_task(s.close("participation paused"))

    # ------------------------------------------------------------------ events
    def _on_event(self, env: Envelope, source: str) -> None:
        self._state_cache = None
        for pid, s in list(self.sessions.items()):
            if pid != source:
                s.push(env)
        self._emit({"kind": "event", "event_id": env.event_id, "type": env.event_type, "origin": env.origin,
                    "source": source, "hops": env.relay.hops})

    def _emit(self, msg: dict) -> None:
        for fn in list(self.change_listeners):
            try:
                fn(msg)
            except Exception:
                pass

    # ------------------------------------------------------------------ derived state
    def graph(self) -> GraphState:
        v = self.store.version
        if self._state_cache is None or self._state_cache[0] != v:
            # Streamed: light metadata for the whole-set authority pass, then Envelopes one
            # page at a time. Peak memory is the derived state, not the whole signed log.
            bound = self.store.snapshot_bound()
            self._state_cache = (v, reduce_stream(self.group, self.store.event_meta("applied", bound),
                                                  self.store.iter_events("applied", bound)))
        return self._state_cache[1]

    def state(self) -> dict:
        return self.graph().to_dict()

    def digest(self) -> str:
        g = self.graph()
        c = getattr(self, "_digest_cache", None)
        if c is None or c[0] is not g:          # one hash per derived state, not per poll
            self._digest_cache = c = (g, state_digest(g))
        return c[1]

    def assessment(self) -> dict:
        return self.verifier.assess(self.state())

    def duplicate_suggestions(self) -> list[dict]:
        st = self.state()
        linked = {frozenset((l["source"], l["target"])) for l in st["links"].values() if l["active"]}
        return [c.to_dict() for c in self.verifier.duplicate_candidates(reports_from_state(st), linked)]

    def recommendations(self, algorithm: str = "mincost") -> dict:
        g = self.graph()
        st = g.to_dict()
        return self.allocator.recommend(st, self.verifier.assess(st), g.road_status_map(), algorithm).to_dict()

    # ------------------------------------------------------------------ local actions
    def create(self, event_type, payload: dict, **kw) -> Envelope:
        return self.replica.create(event_type, payload, **kw)

    def heads(self, kind: str, entity_id: str, field_name: str) -> list[str]:
        g = self.graph()
        if kind == "incident":
            ent = g.incidents.get(entity_id)
        elif kind == "resource":
            ent = g.resources.get(entity_id)
        else:
            ent = g.roads.get(entity_id)
        if not ent:
            return []
        return sorted(ent[field_name].heads)

    def update_incident(self, incident_id: str, **changes) -> Envelope:
        refs = set()
        for f in ("status", "severity", "people_affected", "needs"):
            if changes.get(f) is not None:
                refs |= set(self.heads("incident", incident_id, f))
        prio = Priority.HIGH if changes.get("status") else Priority.NORMAL
        return self.create(E.INCIDENT_UPDATED, dict(changes, incident_id=incident_id), refs=sorted(refs), priority=prio)

    def update_resource(self, resource_id: str, **changes) -> Envelope:
        refs = set()
        for f in ("available", "capacity", "location"):
            if changes.get(f) is not None:
                refs |= set(self.heads("resource", resource_id, f))
        return self.create(E.RESOURCE_UPDATED, dict(changes, resource_id=resource_id), refs=sorted(refs), priority=Priority.HIGH)

    def report_road(self, segment_id: str, status: str, note: str = "") -> Envelope:
        return self.create(E.ROAD_STATUS, {"segment_id": segment_id, "status": status, "observed_at": _ms(), "note": note},
                           refs=self.heads("road", segment_id, "status"), priority=Priority.HIGH)

    def approve(self, incident_id: str, resource_id: str, units: int, assignment_id: str | None = None, note: str = "",
                override: bool = False) -> Envelope:
        """Coordinator approval. Refuses what this device can already see is wrong (unknown,
        unavailable or incompatible resource, not enough free capacity) unless the coordinator
        overrides with a note. It cannot see approvals made in another partition: those
        surface as conflicts after the partitions merge."""
        from .security.roles import can_emit
        if not can_emit(self.replica.role, E.ASSIGNMENT_APPROVED.value):
            raise PermissionError(f"role {self.replica.role} may not approve assignments")
        g = self.graph()
        problems = self.approval_problems(incident_id, resource_id, units)
        if problems and not (override and note.strip()):
            raise ValueError("cannot approve: " + "; ".join(problems) + " (override with a note to approve anyway)")
        # reference approvals already known for this resource / incident: records causality
        refs = [a["approval"]["event_id"] for a in g.active_assignments()
                if a["resource_id"] == resource_id or a["incident_id"] == incident_id][:32]
        aid = assignment_id or f"asg-{incident_id[:8]}-{resource_id}"[:64]
        return self.create(E.ASSIGNMENT_APPROVED, {"assignment_id": aid, "incident_id": incident_id,
                                                   "resource_id": resource_id, "units": units, "note": note},
                           refs=refs, priority=Priority.CRITICAL)

    def approval_problems(self, incident_id: str, resource_id: str, units: int) -> list[str]:
        g = self.graph()
        inc, res = g.incidents.get(incident_id), g.resources.get(resource_id)
        out = []
        if inc is None:
            out.append("unknown incident")
        if res is None:
            return out + ["resource not known to this device"]
        if res["available"].conflicted:
            out.append("availability reports conflict")
        elif res["available"].value is False:
            out.append("resource reported unavailable")
        needed = {n["resource_type"] for n in ((inc["needs"].value if inc else None) or [])}
        if needed and res["type"] not in needed:
            out.append(f"{res['type']} does not match the incident's needs ({', '.join(sorted(needed))})")
        cap = res["capacity"].value or 0
        used = sum(a["units"] for a in g.active_assignments() if a["resource_id"] == resource_id)
        if units > cap - used:
            out.append(f"only {max(0, cap - used)} of {cap} unit(s) free")
        return out

    def acknowledge_assignment(self, assignment_id: str, available: bool | None = None, note: str = "") -> Envelope:
        """Resource owner: accept an approved assignment (optionally marking the resource busy)."""
        g = self.graph()
        a = g.assignments.get(assignment_id)
        if a is None or a["approval"] is None or a["state"] != "approved":
            raise KeyError("no active approved assignment with this id")
        res = g.resources.get(a["resource_id"])
        if res is None or res["owner"] != self.node_id:
            raise PermissionError("only the device that advertised this resource can accept its assignments")
        refs = [a["approval"]["event_id"]] + (self.heads("resource", res["id"], "available") if available is not None else [])
        payload = {"resource_id": res["id"], "note": note or f"accepted assignment {assignment_id}"}
        if available is not None:
            payload["available"] = available
        return self.create(E.RESOURCE_UPDATED, payload, refs=refs, priority=Priority.HIGH)

    def cancel_assignment(self, assignment_id: str, reason: str) -> Envelope:
        """Coordinator: cancel a booking. References the approval and, if this device has seen
        it, the owner's acceptance, so peers can tell a cancel that knew the crew had accepted
        from one that raced it (the latter is raised as a conflict)."""
        from .security.roles import can_emit
        if not can_emit(self.replica.role, E.ASSIGNMENT_CANCELLED.value):
            raise PermissionError(f"role {self.replica.role} may not cancel assignments")
        a = self.graph().assignments.get(assignment_id)
        refs = [x["event_id"] for x in (a.get("approval"), a.get("owner_ack")) if x] if a else []
        return self.create(E.ASSIGNMENT_CANCELLED, {"assignment_id": assignment_id, "reason": reason}, refs=refs,
                           priority=Priority.CRITICAL)

    def resolve_conflict(self, key: str, chosen_event_id: str | None, note: str, refs: list[str] | None = None) -> Envelope:
        if refs is None:
            conflict = next((c for c in self.graph().conflicts() if c["key"] == key), None)
            refs = [h["event_id"] for h in conflict["heads"]] if conflict else []
        return self.create(E.CONFLICT_RESOLVED, {"conflict_key": key, "chosen_event_id": chosen_event_id, "note": note},
                           refs=refs, priority=Priority.HIGH)

    # ------------------------------------------------------------------ status
    def status(self) -> dict:
        counts = self.store.counts()
        return {
            "node_id": self.node_id, "display_name": self.config.display_name, "role": self.replica.role,
            "fingerprint": fingerprint(self.identity.public_key_hex), "group": self.group.to_dict(),
            "protocol_version": PROTOCOL_VERSION, "version": __version__, "uptime_s": round(time.time() - self.started_at),
            "events": counts, "connected_peers": sorted(self.sessions), "paused": self.paused,
            "transports": [{"name": t.name, "port": getattr(t, "port", None)} for t in self.transports],
            "discovery": [type(d).__name__ for d in self.discovery], "metrics": dict(self.metrics),
            "ingest": self.replica.stats.to_dict(), "digest": self.digest(), "demo_mode": self.config.demo_mode,
            "partitioned": self.link_policy is not None, "road_map": self.road_graph.name if self.road_graph else None,
            "is_admin": self.is_admin, "join_state": self.join_state, "pending_joins": len(self.join_requests),
        }

    def sessions_info(self) -> list[dict]:
        return [{"peer_id": s.peer_id, "transport": s.transport, "address": s.address, "events_in": s.events_in,
                 "events_out": s.events_out, "bytes_in": s.link.bytes_received, "bytes_out": s.link.bytes_sent,
                 "connected_s": round(time.time() - s.started), "invalid": s.invalid} for s in self.sessions.values()]


def load_default_roads() -> RoadGraph | None:
    """Real road network (OpenStreetMap, ODbL) for the deployment area."""
    p = DATA_DIR / "velachery_roads.json"
    return RoadGraph.load(p) if p.exists() else None
