"""Deterministic reducer: event log -> distributed incident knowledge graph.

Determinism is the convergence argument: every replica folds its *set* of applied
events in the same total order (logical clock, then event id). Two replicas holding
the same event set therefore derive byte-identical state (see ``state_digest``),
whatever order the events arrived in.

Safety-relevant fields (incident status, severity, needs; resource availability,
capacity; road status) are causal multi-value registers, not last-writer-wins:
an update names the heads it supersedes in ``refs``. Updates made concurrently in
different partitions leave several heads; if their values differ the field is in
CONFLICT until an authorised CONFLICT_RESOLVED (or an update that references all
heads) collapses it. Assignment approvals are checked for resource over-allocation
and for duplicate coverage of the same incident need.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from typing import Any, Iterable

from ..protocol.envelope import Envelope, EventType as E
from ..security.membership import GroupConfig, Membership
from ..security.authority import PRIVILEGED, classify
from ..security.roles import Role, can_emit, can_set_status

COORD_ROLES = {Role.INCIDENT_COORDINATOR.value, Role.ADMINISTRATOR.value}


@dataclass
class Register:
    """Causal multi-value register.

    Only the current heads are kept. The full history of a field is the signed event log
    (``EventStore``) and the entity's ``timeline``; a per-write copy here was never read
    and cost about 1.8 KB per incident (Phase 3 memory profile)."""
    heads: dict[str, Any] = field(default_factory=dict)  # event_id -> value

    def write(self, event_id: str, value: Any, refs: list[str], meta: dict | None = None) -> None:
        for r in refs:
            self.heads.pop(r, None)
        self.heads[event_id] = value

    def resolve(self, chosen: str | None, refs: list[str], value: Any = None, event_id: str | None = None) -> bool:
        if chosen is not None and chosen in self.heads:
            v = self.heads[chosen]
            for r in refs:
                if r != chosen:
                    self.heads.pop(r, None)
            return True
        return False

    @property
    def values(self) -> list[Any]:
        out = []
        for v in self.heads.values():
            if v not in out:
                out.append(v)
        return out

    @property
    def conflicted(self) -> bool:
        return len(self.values) > 1

    @property
    def value(self) -> Any:
        vs = self.values
        if not vs:
            return None
        # Deterministic display value even under conflict (lowest head id); callers
        # must check `conflicted` before acting on it.
        return self.heads[sorted(self.heads)[0]] if len(vs) > 1 else vs[0]


def _loc(p: dict) -> dict:
    return {"lat": p["lat_e7"] / 1e7, "lon": p["lon_e7"] / 1e7, "accuracy_m": p["accuracy_m"],
            "source": p["source"], "label": p.get("label")}


class GraphState:
    def __init__(self, group: GroupConfig):
        self.membership = Membership(group)
        self.incidents: dict[str, dict] = {}
        self.observations: dict[str, dict] = {}
        self.links: dict[str, dict] = {}
        self.resources: dict[str, dict] = {}
        self.roads: dict[str, dict] = {}
        self.assignments: dict[str, dict] = {}
        self.resolutions: dict[str, dict] = {}
        self.alerts: list[dict] = []
        self.capabilities: dict[str, dict] = {}
        self.rejected: list[dict] = []
        self.tombstoned: set[str] = set()
        self.event_count = 0
        self.time_anomalies: list[dict] = []
        self._approvals: dict[str, str] = {}  # approval event id -> assignment id
        self.timeline: dict[str, list[dict]] = {}
        # event_id -> (status, reason) for events whose author authority is in doubt; filled
        # by reduce_events from security.authority.classify. Absent ids are "valid".
        self.authority: dict[str, tuple[str, str]] = {}
        self.authority_review: list[dict] = []

    # ------------------------------------------------------------------ helpers
    def _reject(self, env: Envelope, reason: str) -> None:
        self.rejected.append({"event_id": env.event_id, "type": env.event_type, "origin": env.origin, "reason": reason})

    def _role(self, env: Envelope) -> str | None:
        return self.membership.role_of(env.origin)

    def _meta(self, env: Envelope) -> dict:
        return {"by": env.origin, "role": self._role(env), "at": env.body["created_at"], "lamport": env.lamport,
                "type": env.event_type}

    def _tl(self, key: str, env: Envelope, summary: str) -> None:
        self.timeline.setdefault(key, []).append(dict(self._meta(env), event_id=env.event_id, summary=summary))

    # ------------------------------------------------------------------ apply
    def apply(self, env: Envelope) -> None:
        self.event_count += 1
        t, p = env.event_type, env.payload
        if t == E.MEMBERSHIP_GRANTED.value:
            ok, why = self.membership.apply_grant(env.event_id, env.origin, p)
            if not ok:
                self._reject(env, why)
            return
        if t == E.MEMBERSHIP_REVOKED.value:
            ok, why = self.membership.apply_revocation(env.origin, p)
            if not ok:
                self._reject(env, why)
            return
        ok, why = self.membership.is_valid_author(env.origin, env.seq, env.body["created_at"])
        if not ok:
            return self._reject(env, why)
        role = self._role(env)
        if not can_emit(role, t):
            return self._reject(env, "role_not_permitted")
        if env.event_id in self.tombstoned:
            return
        auth = self.authority.get(env.event_id)
        if auth is not None:
            status, reason = auth
            if status == "backdated":
                return self._reject(env, "backdated_after_expiry")
            # Uncertain authority: privileged effects wait for a human; reports stay visible
            # but are marked and never count as trusted corroboration.
            if t in PRIVILEGED or (t == E.INCIDENT_UPDATED.value and p.get("status")):
                self.authority_review.append({"event_id": env.event_id, "type": t, "origin": env.origin,
                                              "at": env.body["created_at"], "status": status, "reason": reason})
                return
        handler = getattr(self, "_on_" + t.lower(), None)
        if handler:
            handler(env, p, role)

    def _on_capability_advertisement(self, env, p, role):
        self.capabilities[env.origin] = dict(p, node_id=env.origin, at=env.body["created_at"])

    def _on_incident_created(self, env, p, role):
        iid = env.event_id
        inc = {
            "id": iid, "category": p["category"], "title": p["title"], "description": p["description"],
            "location": _loc(p["location"]), "observed_at": p["observed_at"], "created_at": env.body["created_at"],
            "created_by": env.origin, "reporter_role": role, "evidence_refs": p["evidence_refs"],
            "review_after_ms": p.get("review_after_ms"), "synthetic": p.get("synthetic", False),
            "lamport": env.lamport, "priority": env.priority,
            "status": Register(), "severity": Register(), "needs": Register(), "people_affected": Register(),
            "observations": [], "updated_at": env.body["created_at"],
            "authority": self.authority.get(iid, ("valid",))[0],
        }
        m = self._meta(env)
        inc["status"].write(iid, "reported", [], m)
        inc["severity"].write(iid, p["severity"], [], m)
        inc["needs"].write(iid, [dict(n) for n in p["needs"]], [], m)
        inc["people_affected"].write(iid, p.get("people_affected"), [], m)
        self.incidents[iid] = inc
        self._tl(iid, env, f"Incident reported: {p['title']}")

    def _on_incident_updated(self, env, p, role):
        inc = self.incidents.get(p["incident_id"])
        if inc is None:
            return self._reject(env, "unknown_incident")
        if p.get("status") and not can_set_status(role, p["status"]):
            return self._reject(env, "status_change_not_permitted")
        m = self._meta(env)
        refs = env.refs
        changed = []
        for f in ("status", "severity", "people_affected", "needs"):
            if p.get(f) is not None:
                reg: Register = inc[f]
                # Only refs that point at this register's heads/history supersede.
                inc[f].write(env.event_id, p[f] if f != "needs" else [dict(n) for n in p[f]],
                             [r for r in refs if r in reg.heads], m)
                changed.append(f"{f}={p[f] if f != 'needs' else len(p[f])}")
        inc["updated_at"] = max(inc["updated_at"], env.body["created_at"])
        self._tl(inc["id"], env, "Updated " + ", ".join(changed) + (f" - {p['note']}" if p.get("note") else ""))

    def _on_incident_observation(self, env, p, role):
        obs = {
            "id": env.event_id, "incident_id": p.get("incident_id"), "category": p["category"],
            "description": p["description"], "location": _loc(p["location"]), "observed_at": p["observed_at"],
            "reported_urgency": p["reported_urgency"], "source_type": p["source_type"], "stance": p["stance"],
            "detection": p.get("detection"), "evidence_ref": p.get("evidence_ref"), "origin": env.origin,
            "reporter_role": role, "created_at": env.body["created_at"], "synthetic": p.get("synthetic", False),
            "lamport": env.lamport, "authority": self.authority.get(env.event_id, ("valid",))[0],
        }
        self.observations[env.event_id] = obs
        if obs["incident_id"] and obs["incident_id"] in self.incidents:
            inc = self.incidents[obs["incident_id"]]
            inc["observations"].append(env.event_id)
            inc["updated_at"] = max(inc["updated_at"], env.body["created_at"])
            self._tl(inc["id"], env, f"Observation ({p['source_type']}, {p['stance']}): {p['description'][:80]}")

    def _on_observation_linked(self, env, p, role):
        if p["source_id"] == p["target_id"]:
            return self._reject(env, "self_link")
        known = set(self.incidents) | set(self.observations)
        if p["source_id"] not in known or p["target_id"] not in known:
            return self._reject(env, "unknown_link_endpoint")
        self.links[env.event_id] = {"id": env.event_id, "source": p["source_id"], "target": p["target_id"],
                                    "relation": p["relation"], "rationale": p["rationale"], "by": env.origin,
                                    "role": role, "at": env.body["created_at"], "active": True}
        for k in (p["source_id"], p["target_id"]):
            self._tl(k, env, f"Linked {p['relation']} ({p['source_id'][:8]} -> {p['target_id'][:8]})")

    def _on_observation_unlinked(self, env, p, role):
        link = self.links.get(p["link_event_id"])
        if link is None:
            return self._reject(env, "unknown_link")
        link["active"] = False
        link["unlinked_by"] = env.origin
        for k in (link["source"], link["target"]):
            self._tl(k, env, f"Link removed (manual split): {p['rationale']}")

    def _on_resource_advertisement(self, env, p, role):
        rid = p["resource_id"]
        if rid in self.resources:
            res = self.resources[rid]
            if res["owner"] != env.origin:
                # Concurrent claim of the same resource id by different nodes.
                res.setdefault("ownership_conflicts", []).append(env.event_id)
                return self._reject(env, "resource_id_owned_by_other_node")
        m = self._meta(env)
        res = self.resources.get(rid) or {
            "id": rid, "owner": env.origin, "available": Register(), "capacity": Register(),
            "location": Register(), "advertised_event": env.event_id,
        }
        res.update({"type": p["resource_type"], "name": p["name"], "capabilities": p["capabilities"],
                    "constraints": p["constraints"], "synthetic": p.get("synthetic", False),
                    "updated_at": env.body["created_at"]})
        refs = [r for r in env.refs]
        res["available"].write(env.event_id, p["available"], [r for r in refs if r in res["available"].heads], m)
        res["capacity"].write(env.event_id, p["capacity"], [r for r in refs if r in res["capacity"].heads], m)
        res["location"].write(env.event_id, _loc(p["location"]), [r for r in refs if r in res["location"].heads], m)
        self.resources[rid] = res
        self._tl("res:" + rid, env, f"Resource advertised: {p['name']} ({p['resource_type']}, capacity {p['capacity']})")

    def _on_resource_updated(self, env, p, role):
        res = self.resources.get(p["resource_id"])
        if res is None:
            return self._reject(env, "unknown_resource")
        if env.origin != res["owner"] and role not in COORD_ROLES:
            return self._reject(env, "resource_update_not_owner")
        if env.origin == res["owner"] and env.event_id in self.authority:
            # An owner whose authority is uncertain cannot confirm an assignment.
            if any(r in self._approvals for r in env.refs):
                self.authority_review.append({"event_id": env.event_id, "type": "OWNER_ACK", "origin": env.origin,
                                              "at": env.body["created_at"], "status": self.authority[env.event_id][0],
                                              "reason": self.authority[env.event_id][1]})
        elif env.origin == res["owner"]:
            # The device that controls the resource acknowledges an approval by referencing it.
            for r in env.refs:
                aid = self._approvals.get(r)
                a = self.assignments.get(aid) if aid else None
                if a and a.get("resource_id") == res["id"] and a.get("owner_ack") is None:
                    a["owner_ack"] = {"event_id": env.event_id, "at": env.body["created_at"], "note": p.get("note", "")}
                    self._tl(a["incident_id"], env, f"Resource owner accepted assignment {aid}")
        m = self._meta(env)
        changed = []
        for f in ("available", "capacity", "location"):
            if p.get(f) is not None:
                v = _loc(p[f]) if f == "location" else p[f]
                res[f].write(env.event_id, v, [r for r in env.refs if r in res[f].heads], m)
                changed.append(f)
        res["updated_at"] = max(res["updated_at"], env.body["created_at"])
        self._tl("res:" + res["id"], env, "Resource updated: " + ", ".join(changed))

    def _on_road_status(self, env, p, role):
        seg = self.roads.setdefault(p["segment_id"], {"segment_id": p["segment_id"], "status": Register(), "reports": []})
        seg["status"].write(env.event_id, p["status"], [r for r in env.refs if r in seg["status"].heads], self._meta(env))
        seg["reports"].append({"event_id": env.event_id, "status": p["status"], "by": env.origin, "at": p["observed_at"], "note": p["note"]})
        seg["updated_at"] = max(seg.get("updated_at", 0), p["observed_at"])

    def _assignment(self, aid: str) -> dict:
        return self.assignments.setdefault(aid, {"id": aid, "state": "proposed", "proposals": [], "approval": None,
                                                 "cancellation": None})

    def _on_assignment_proposed(self, env, p, role):
        a = self._assignment(p["assignment_id"])
        a["proposals"].append(dict(p, event_id=env.event_id, by=env.origin, at=env.body["created_at"]))
        a.setdefault("incident_id", p["incident_id"])
        a.setdefault("resource_id", p["resource_id"])
        a.setdefault("units", p["units"])
        self._tl(p["incident_id"], env, f"Assignment proposed: {p['resource_id']} x{p['units']} ({p['algorithm']})")

    def _on_assignment_approved(self, env, p, role):
        if role not in COORD_ROLES:
            return self._reject(env, "approval_requires_coordinator")
        if p["incident_id"] not in self.incidents:
            return self._reject(env, "unknown_incident")
        a = self._assignment(p["assignment_id"])
        if a["approval"] is not None:
            # A second approval of the same assignment id is redundant, not a conflict.
            a.setdefault("duplicate_approvals", []).append(env.event_id)
            return
        a.update(incident_id=p["incident_id"], resource_id=p["resource_id"], units=p["units"])
        self._approvals[env.event_id] = p["assignment_id"]
        a["approval"] = {"event_id": env.event_id, "by": env.origin, "at": env.body["created_at"], "note": p["note"],
                         "refs": list(env.refs), "lamport": env.lamport}
        if a["cancellation"] is None:
            a["state"] = "approved"
        self._tl(p["incident_id"], env, f"Assignment APPROVED (simulated): {p['resource_id']} x{p['units']}")
        self._tl("res:" + p["resource_id"], env, f"Approved for incident {p['incident_id'][:8]}")

    def _on_assignment_cancelled(self, env, p, role):
        if role not in COORD_ROLES:
            return self._reject(env, "cancel_requires_coordinator")
        a = self.assignments.get(p["assignment_id"])
        if a is None:
            return self._reject(env, "unknown_assignment")
        a["cancellation"] = {"event_id": env.event_id, "by": env.origin, "reason": p["reason"], "at": env.body["created_at"],
                             "refs": list(env.refs)}
        a["state"] = "cancelled"
        if a.get("incident_id"):
            self._tl(a["incident_id"], env, f"Assignment cancelled: {p['reason']}")

    def _on_conflict_resolved(self, env, p, role):
        if role not in COORD_ROLES:
            return self._reject(env, "resolution_requires_coordinator")
        key = p["conflict_key"]
        self.resolutions[key] = {"event_id": env.event_id, "by": env.origin, "refs": set(env.refs),
                                 "chosen": p.get("chosen_event_id"), "note": p["note"], "at": env.body["created_at"]}
        # Field conflicts: collapse register heads to the chosen value.
        kind, _, rest = key.partition(":")
        target = None
        if kind == "incident_field":
            iid, _, f = rest.partition(":")
            inc = self.incidents.get(iid)
            target = inc and inc.get(f)
        elif kind == "resource_field":
            rid, _, f = rest.rpartition(":")
            res = self.resources.get(rid)
            target = res and res.get(f)
        elif kind == "road":
            seg = self.roads.get(rest)
            target = seg and seg["status"]
        if isinstance(target, Register) and p.get("chosen_event_id"):
            target.resolve(p["chosen_event_id"], list(env.refs))

    def _on_tombstone(self, env, p, role):
        self.tombstoned.add(p["target_event_id"])
        for coll in (self.incidents, self.observations):
            if p["target_event_id"] in coll:
                coll[p["target_event_id"]]["tombstoned"] = {"by": env.origin, "reason": p["reason"]}

    def _on_security_alert(self, env, p, role):
        self.alerts.append(dict(p, event_id=env.event_id, reported_by=env.origin, at=env.body["created_at"]))

    # ------------------------------------------------------------------ derived
    def active_assignments(self) -> list[dict]:
        """Approved bookings that still hold their resource (not cancelled, not completed)."""
        return [a for a in self.assignments.values() if a["state"] == "approved" and not self._completed(a)]

    def _owner_confirmed(self, a: dict) -> bool:
        res = self.resources.get(a.get("resource_id", ""))
        return bool(a.get("owner_ack")) or (res is not None and a["approval"] is not None and a["approval"]["by"] == res["owner"])

    def _completed(self, a: dict) -> bool:
        """A booking is complete when its owner had confirmed it and an authorised member has
        since marked the incident resolved (the explicit, signed end of the job). Completion
        releases the resource's capacity; nothing completes without both human actions."""
        if a["state"] != "approved" or a["approval"] is None or not self._owner_confirmed(a):
            return False
        inc = self.incidents.get(a.get("incident_id", ""))
        return inc is not None and not inc["status"].conflicted and inc["status"].value == "resolved"

    def conflicts(self) -> list[dict]:
        """All open conflicts requiring human review (never silently resolved)."""
        out = []

        def unresolved(key: str, involved: set[str]) -> bool:
            r = self.resolutions.get(key)
            return r is None or not involved <= (r["refs"] | ({r["chosen"]} if r["chosen"] else set()))

        for iid, inc in self.incidents.items():
            for f in ("status", "severity", "needs", "people_affected"):
                reg: Register = inc[f]
                if reg.conflicted:
                    key = f"incident_field:{iid}:{f}"
                    if unresolved(key, set(reg.heads)):
                        out.append({"key": key, "kind": "concurrent_update", "subject": iid, "field": f,
                                    "title": inc["title"], "heads": [{"event_id": h, "value": v} for h, v in sorted(reg.heads.items())]})
        for rid, res in self.resources.items():
            for f in ("available", "capacity", "location"):
                reg = res[f]
                if reg.conflicted:
                    key = f"resource_field:{rid}:{f}"
                    if unresolved(key, set(reg.heads)):
                        out.append({"key": key, "kind": "concurrent_resource_update", "subject": rid, "field": f,
                                    "title": res["name"], "heads": [{"event_id": h, "value": v} for h, v in sorted(reg.heads.items())]})
            if res.get("ownership_conflicts"):
                out.append({"key": f"resource_owner:{rid}", "kind": "resource_id_claimed_twice", "subject": rid,
                            "title": res["name"], "heads": [{"event_id": e} for e in res["ownership_conflicts"]]})
        for sid, seg in self.roads.items():
            if seg["status"].conflicted:
                key = f"road:{sid}"
                if unresolved(key, set(seg["status"].heads)):
                    out.append({"key": key, "kind": "contradictory_road_reports", "subject": sid, "title": sid,
                                "heads": [{"event_id": h, "value": v} for h, v in sorted(seg["status"].heads.items())]})
        # Resource over-allocation across (possibly partitioned) coordinators.
        by_res: dict[str, list[dict]] = {}
        for a in self.active_assignments():
            by_res.setdefault(a["resource_id"], []).append(a)
        for rid, assigns in by_res.items():
            res = self.resources.get(rid)
            cap = res["capacity"].value if res else None
            units = sum(a["units"] for a in assigns)
            incidents = {a["incident_id"] for a in assigns}
            if cap is not None and units > cap and len(incidents) == 1:
                ids = {a["approval"]["event_id"] for a in assigns}
                key = f"assignment_exceeds_capacity:{rid}"
                if unresolved(key, ids):
                    out.append({"key": key, "kind": "assignment_exceeds_capacity", "subject": rid,
                                "title": res["name"] if res else rid, "capacity": cap, "approved_units": units,
                                "heads": [{"event_id": a["approval"]["event_id"], "assignment_id": a["id"],
                                           "incident_id": a["incident_id"], "units": a["units"], "by": a["approval"]["by"]} for a in assigns]})
            if cap is not None and units > cap and len(incidents) > 1:
                ids = {a["approval"]["event_id"] for a in assigns}
                key = f"resource_overallocated:{rid}"
                if unresolved(key, ids):
                    out.append({"key": key, "kind": "resource_overallocated", "subject": rid,
                                "title": res["name"] if res else rid, "capacity": cap, "approved_units": units,
                                "concurrent": self._concurrent(assigns),
                                "heads": [{"event_id": a["approval"]["event_id"], "assignment_id": a["id"],
                                           "incident_id": a["incident_id"], "units": a["units"], "by": a["approval"]["by"]} for a in assigns]})
        # A cancellation made without knowing the owner had already accepted: the crew may be
        # under way. Someone has to make sure they are told; never resolved automatically.
        for aid, a in self.assignments.items():
            ack, cx = a.get("owner_ack"), a.get("cancellation")
            if ack and cx and ack["event_id"] not in cx.get("refs", []):
                key = f"cancel_after_owner_accept:{aid}"
                if unresolved(key, {ack["event_id"], cx["event_id"]}):
                    inc = self.incidents.get(a.get("incident_id", ""))
                    out.append({"key": key, "kind": "cancel_after_owner_accept", "subject": a.get("incident_id"),
                                "title": inc["title"] if inc else aid, "resource_id": a.get("resource_id"),
                                "heads": [{"event_id": ack["event_id"], "assignment_id": aid, "by": self.resources.get(
                                    a.get("resource_id", ""), {}).get("owner"), "value": "accepted"},
                                          {"event_id": cx["event_id"], "assignment_id": aid, "by": cx["by"], "value": "cancelled"}]})
        # Approvals a coordinator should look at again: unknown resource, or a type the
        # incident never asked for (e.g. a boat sent to a medical need).
        for a in self.active_assignments():
            res, inc = self.resources.get(a["resource_id"]), self.incidents.get(a["incident_id"])
            needed = {n["resource_type"] for n in ((inc["needs"].value if inc else None) or [])}
            kind = "unknown_resource" if res is None else (
                "incompatible_resource_type" if needed and res["type"] not in needed else None)
            if kind:
                key = f"{kind}:{a['id']}"
                if unresolved(key, {a["approval"]["event_id"]}):
                    out.append({"key": key, "kind": kind, "subject": a["incident_id"], "title": inc["title"] if inc else a["incident_id"],
                                "resource_id": a["resource_id"], "needed_types": sorted(needed),
                                "heads": [{"event_id": a["approval"]["event_id"], "assignment_id": a["id"], "by": a["approval"]["by"]}]})
        # Duplicate coverage of the same incident need (e.g. two partitions each sent a boat).
        by_inc: dict[tuple[str, str], list[dict]] = {}
        for a in self.active_assignments():
            res = self.resources.get(a["resource_id"])
            rtype = res["type"] if res else "unknown"
            by_inc.setdefault((a["incident_id"], rtype), []).append(a)
        for (iid, rtype), assigns in by_inc.items():
            inc = self.incidents.get(iid)
            if not inc or len(assigns) < 2:
                continue
            need = sum(n["units"] for n in (inc["needs"].value or []) if n["resource_type"] == rtype) or 1
            covered = 0
            for a in assigns:
                res = self.resources.get(a["resource_id"])
                covered += a["units"] if rtype not in ("boat", "vehicle") else 1
            if covered > need and self._concurrent(assigns):
                ids = {a["approval"]["event_id"] for a in assigns}
                key = f"duplicate_assignment:{iid}:{rtype}"
                if unresolved(key, ids):
                    out.append({"key": key, "kind": "duplicate_assignment", "subject": iid, "title": inc["title"],
                                "resource_type": rtype, "need_units": need,
                                "heads": [{"event_id": a["approval"]["event_id"], "assignment_id": a["id"],
                                           "resource_id": a["resource_id"], "units": a["units"], "by": a["approval"]["by"]} for a in assigns]})
        return out

    def assignment_view(self, conflicts: list[dict]) -> dict[str, dict]:
        """Assignments with an explicit ``confirmation``, so no screen can show a contested or
        unacknowledged approval as settled:

        * ``proposed``        - no coordinator approval yet
        * ``cancelled``       - cancelled by a coordinator
        * ``contested``       - part of an open conflict (double allocation, over capacity,
                                wrong type, unknown resource); a human must resolve it
        * ``awaiting_owner``  - approved, but the device that controls the resource has not
                                accepted it yet (it may be out of range, or already busy)
        * ``confirmed``       - approved, uncontested, and accepted by the resource owner
                                (or approved by the owner itself)
        * ``completed``       - confirmed, and the incident has since been marked resolved;
                                the resource is free again
        """
        contested: dict[str, list[str]] = {}
        for c in conflicts:
            for h in c.get("heads", []):
                if h.get("assignment_id"):
                    contested.setdefault(h["assignment_id"], []).append(c["key"])
        out = {}
        for aid, a in self.assignments.items():
            d = dict(a)
            res = self.resources.get(a.get("resource_id", ""))
            owner = res["owner"] if res else None
            if a["state"] == "cancelled":
                conf = "cancelled"
            elif self._completed(a):
                conf = "completed"
            elif a["approval"] is None:
                conf = "proposed"
            elif aid in contested:
                conf = "contested"
            elif self._owner_confirmed(a):
                conf = "confirmed"
            else:
                conf = "awaiting_owner"
            d["confirmation"] = conf
            d["contested_by"] = sorted(contested.get(aid, []))
            d["resource_owner"] = owner
            out[aid] = d
        return out

    @staticmethod
    def _concurrent(assigns: list[dict]) -> bool:
        """True if at least one pair of approvals was made without knowledge of the other."""
        ids = [a["approval"]["event_id"] for a in assigns]
        for i, a in enumerate(assigns):
            for b in assigns[i + 1:]:
                if a["approval"]["event_id"] not in b["approval"]["refs"] and b["approval"]["event_id"] not in a["approval"]["refs"]:
                    return True
        return False

    def road_status_map(self) -> dict[str, str]:
        """Effective status per segment for routing. Under conflict, the most
        restrictive reported value is used (blocked > flooded > unknown > passable)."""
        rank = {"blocked": 3, "flooded": 2, "unknown": 1, "passable": 0}
        out = {}
        for sid, seg in self.roads.items():
            vals = seg["status"].values
            out[sid] = max(vals, key=lambda v: rank[v]) if vals else "unknown"
        return out

    # ------------------------------------------------------------------ export
    @staticmethod
    def _reg_view(r: Register) -> dict:
        return {"value": r.value, "conflicted": r.conflicted, "values": r.values, "heads": sorted(r.heads)}

    @classmethod
    def _incident_view(cls, inc: dict) -> dict:
        d = {k: v for k, v in inc.items() if not isinstance(v, Register)}
        for f in ("status", "severity", "needs", "people_affected"):
            d[f] = cls._reg_view(inc[f])
        return d

    @classmethod
    def _resource_view(cls, res: dict) -> dict:
        d = {k: v for k, v in res.items() if not isinstance(v, Register)}
        for f in ("available", "capacity", "location"):
            d[f] = cls._reg_view(res[f])
        return d

    @classmethod
    def _road_view(cls, sid: str, s: dict) -> dict:
        return {"segment_id": sid, "status": cls._reg_view(s["status"]), "reports": s["reports"],
                "updated_at": s.get("updated_at")}

    def _parts(self, lazy: bool) -> dict:
        """The exported state. With ``lazy`` the three large maps are _LazyMap views that
        build one entry at a time (used by ``state_digest``)."""
        def m(src: dict, fn):
            view = _LazyMap(src, fn)
            return view if lazy else {k: fn(k, v) for k, v in src.items()}
        conflicts = self.conflicts()
        return {
            "incidents": m(self.incidents, lambda k, v: self._incident_view(v)), "observations": self.observations,
            "links": self.links, "resources": m(self.resources, lambda k, v: self._resource_view(v)),
            "roads": m(self.roads, self._road_view), "assignments": self.assignment_view(conflicts),
            "conflicts": conflicts, "alerts": self.alerts, "members": self.membership.members(),
            "capabilities": self.capabilities, "rejected": self.rejected, "event_count": self.event_count,
            "time_anomalies": self.time_anomalies, "authority_review": self.authority_review,
        }

    def to_dict(self) -> dict:
        return self._parts(lazy=False)


def reduce_events(group: GroupConfig, events: list[Envelope]) -> GraphState:
    return reduce_stream(group, events, sorted(events, key=lambda e: (e.lamport, e.event_id)))


def reduce_stream(group: GroupConfig, meta: list, ordered: Iterable[Envelope]) -> GraphState:
    """Fold events without holding them all in memory.

    ``meta`` is every event in the set, as objects with event_id, origin, seq, lamport,
    event_type, created_at, refs (and payload for membership events): full Envelopes or
    the light ``storage.store.EventMeta`` rows. ``ordered`` yields the same events as full
    Envelopes in (lamport, event_id) order, for example page by page from the store.
    Events ``ordered`` yields that are not in ``meta`` are skipped, so a page read after a
    concurrent insert cannot apply an event the authority pass did not see."""
    st = GraphState(group)
    st.authority = classify(group, meta)
    ids = {e.event_id for e in meta}
    for env in ordered:
        if env.event_id in ids:
            st.apply(env)
    st.time_anomalies = timestamp_anomalies(meta)
    return st


def timestamp_anomalies(events: list[Envelope], skew_ms: int = 300_000) -> list[dict]:
    """Events whose signed ``created_at`` runs backwards against the same author's earlier
    events (by ``author_seq``). An honest device's sequence numbers and clock both move
    forward, so a large regression suggests a backdated event, for example one signed after
    its certificate expired. This is detection for a human to review, not proof: timestamps
    are claimed by the author and cannot be verified on a disconnected network. Depends only
    on the event set, so every replica holding the same events reports the same list."""
    by_origin: dict[str, list[Envelope]] = {}
    for env in events:
        if env.event_type not in (E.MEMBERSHIP_GRANTED.value, E.MEMBERSHIP_REVOKED.value):
            by_origin.setdefault(env.origin, []).append(env)
    out = []
    for origin, envs in sorted(by_origin.items()):
        latest = None
        for env in sorted(envs, key=lambda e: e.seq):
            t = env.created_at
            if latest is not None and t < latest[0] - skew_ms:
                out.append({"event_id": env.event_id, "origin": origin, "author_seq": env.seq, "created_at": t,
                            "earlier_event_id": latest[1], "earlier_created_at": latest[0],
                            "regression_ms": latest[0] - t})
            if latest is None or t > latest[0]:
                latest = (t, env.event_id)
    return out


class _LazyMap:
    """A read-only map whose values are built on demand by ``fn(key, value)``."""
    __slots__ = ("src", "fn")

    def __init__(self, src: dict, fn):
        self.src, self.fn = src, fn


def _json_default(o):
    return sorted(o) if isinstance(o, set) else str(o)


def _hash_json(h, obj, depth: int) -> None:
    """Feed ``json.dumps(obj, sort_keys=True, default=_json_default)`` into ``h`` without
    building the whole string: dicts down to ``depth`` levels are written key by key with
    json's default separators, so the bytes are identical to a single dumps call."""
    if isinstance(obj, _LazyMap) or (depth > 0 and isinstance(obj, dict)):
        items = obj.src if isinstance(obj, _LazyMap) else obj
        h.update(b"{")
        for i, k in enumerate(sorted(items)):
            if i:
                h.update(b", ")
            h.update(json.dumps(k).encode() + b": ")
            v = obj.fn(k, items[k]) if isinstance(obj, _LazyMap) else items[k]
            _hash_json(h, v, depth - 1)
        h.update(b"}")
    else:
        h.update(json.dumps(obj, sort_keys=True, default=_json_default).encode())


def state_digest(state: GraphState) -> str:
    """Hash of the derived state - equal digests mean replicas converged.

    Same value as hashing ``json.dumps(state.to_dict(), sort_keys=True)`` with each
    incident's ``priority`` removed, but streamed one entity at a time: the full export
    and its JSON text are never in memory at once (Phase 3 memory work)."""
    parts = state._parts(lazy=True)
    inc = parts["incidents"]
    parts["incidents"] = _LazyMap(inc.src, lambda k, v: {f: x for f, x in inc.fn(k, v).items() if f != "priority"})
    h = hashlib.sha256()
    _hash_json(h, parts, depth=2)
    return h.hexdigest()[:16]
