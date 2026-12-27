"""Replica: the validation + ingest pipeline shared by every transport.

    raw dict -> size/structure -> content-hash event id -> payload schema
             -> author membership -> Ed25519 signature -> equivocation check
             -> role permission -> durable insert -> (re)apply pending

Results are explicit so the caller can ACK, count, rate-limit or alert:
    "new" | "duplicate" | "pending" | "rejected:<reason>"

Events whose author certificate has not arrived yet are stored as ``pending`` (not
relayed, not applied) and re-validated whenever a membership event lands.
"""
from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from typing import Any, Callable

from ..protocol.canonical import canonical_bytes
from ..protocol.envelope import Envelope, EventType, Priority, ProtocolError, build_envelope, MAX_ENVELOPE_BYTES
from ..protocol.schemas import normalize_payload, validate_payload
from ..security.identity import Identity, verify_signature
from ..security.membership import GroupConfig, Membership
from ..security.roles import can_emit
from ..storage.store import EventStore

MAX_PENDING = 20_000  # held events (unknown author, expired certificate) before new ones are refused
MEMBERSHIP_TYPES = {EventType.MEMBERSHIP_GRANTED.value, EventType.MEMBERSHIP_REVOKED.value}


def _ms() -> int:
    return int(time.time() * 1000)


@dataclass
class IngestStats:
    new: int = 0
    duplicate: int = 0
    pending: int = 0
    rejected: dict[str, int] = field(default_factory=dict)

    def add(self, result: str) -> None:
        if result.startswith("rejected:"):
            k = result.split(":", 1)[1]
            self.rejected[k] = self.rejected.get(k, 0) + 1
        else:
            setattr(self, result, getattr(self, result) + 1)

    def to_dict(self) -> dict:
        return {"new": self.new, "duplicate": self.duplicate, "pending": self.pending, "rejected": dict(self.rejected)}


class Replica:
    def __init__(self, store: EventStore, identity: Identity, group: GroupConfig):
        self.store = store
        self.identity = identity
        self.group = group
        self.membership = Membership(group)
        self.stats = IngestStats()
        self.listeners: list[Callable[[Envelope, str], None]] = []
        self._rebuild_membership()

    # ---- membership ---------------------------------------------------------
    def _rebuild_membership(self) -> None:
        m = Membership(self.group)
        for env in self.store.events("applied", MEMBERSHIP_TYPES):
            self._apply_membership(m, env)
        self.membership = m

    @staticmethod
    def _apply_membership(m: Membership, env: Envelope) -> tuple[bool, str]:
        if env.event_type == EventType.MEMBERSHIP_GRANTED.value:
            return m.apply_grant(env.event_id, env.origin, env.payload)
        return m.apply_revocation(env.origin, env.payload)

    @property
    def node_id(self) -> str:
        return self.identity.node_id

    @property
    def role(self) -> str | None:
        return self.membership.role_of(self.node_id)

    # ---- local authoring ----------------------------------------------------
    def create(self, event_type: EventType | str, payload: dict, *, priority: int = Priority.NORMAL,
               refs: list[str] | None = None, ttl_ms: int | None = None, hop_limit: int = 8) -> Envelope:
        et = event_type.value if isinstance(event_type, EventType) else event_type
        role = self.role
        if role is None:
            raise PermissionError("this device is not enrolled in the group")
        if not can_emit(role, et):
            raise PermissionError(f"role {role} may not emit {et}")
        expires = self.membership.expires_at(self.node_id)
        if expires is not None and _ms() > expires:
            raise PermissionError("this device's membership has expired: ask the administrator to renew it")
        payload = normalize_payload(et, payload)
        # Reserving the sequence number and storing the event commit together: a failed
        # write (disk full, I/O error) must not leave a seq gap that peers wait on forever.
        with self.store.atomic():
            seq, lamport = self.store.next_local_clocks(self.node_id)
            env = build_envelope(signer=self.identity, event_type=et, payload=payload, author_seq=seq,
                                 logical_clock=lamport, priority=priority, hop_limit=hop_limit,
                                 ttl_ms=ttl_ms, refs=refs)
            self.store.insert_event(env)  # durable before any transmission (FR-02)
        if et in MEMBERSHIP_TYPES:
            self._apply_membership(self.membership, env)
            self._retry_pending()  # held events may be valid now (new member, renewed certificate)
        self.store.audit("event_created", event_id=env.event_id, type=et)
        self._notify(env, "local")
        return env

    # ---- remote ingest --------------------------------------------------------
    def ingest(self, raw: Any, from_peer: str | None = None, *, _retry: bool = False) -> str:
        result = self._ingest(raw, from_peer)
        if not _retry:
            self.stats.add(result)
        return result

    def _reject(self, reason: str, raw: Any, from_peer: str | None) -> str:
        self.store.quarantine(reason, raw, from_peer)
        sev = "warning" if reason in ("bad_signature", "equivocation", "unauthorized", "revoked_author") else "info"
        self.store.audit("event_rejected", sev, reason=reason, peer=from_peer)
        return f"rejected:{reason}"

    def _ingest(self, raw: Any, from_peer: str | None) -> str:
        # Fast path: an id this store already holds was validated when it was stored. The
        # copy is not stored or relayed again, so skipping its parse and signature check is
        # safe; a forged copy that reuses the id cannot replace the stored event.
        try:
            known = isinstance(raw, dict) and isinstance(raw["body"]["event_id"], str) \
                and self.store.has_event(raw["body"]["event_id"])
        except (KeyError, TypeError):
            known = False
        if known:
            return "duplicate"
        try:
            if isinstance(raw, (bytes, str)):
                if len(raw) > MAX_ENVELOPE_BYTES * 2:
                    return self._reject("oversized", raw[:200], from_peer)
                raw = json.loads(raw)
            env = Envelope.from_dict(raw)
        except ProtocolError as exc:
            return self._reject(exc.code, raw, from_peer)
        except (ValueError, TypeError) as exc:
            return self._reject("malformed", str(raw)[:500], from_peer)

        if self.store.has_event(env.event_id):
            return "duplicate"
        try:
            validate_payload(env.event_type, env.payload)
        except ProtocolError as exc:
            return self._reject("schema", raw, from_peer)

        # Signature: membership events must come from the group admin.
        if env.event_type in MEMBERSHIP_TYPES:
            pub = self.group.admin_public_key if env.origin == self.group.admin_node_id else None
            if pub is None:
                return self._reject("unauthorized", raw, from_peer)
        else:
            pub = self.membership.public_key(env.origin)
        if pub is None:
            # Unknown author: verifiable later once its certificate arrives.
            if self.store.counts().get("pending", 0) >= MAX_PENDING:
                return self._reject("pending_full", raw, from_peer)
            env.relay.hops += 1
            env.relay.received_from = from_peer
            env.relay.received_at = _ms()
            if self.store.insert_event(env, status="pending", reason="unknown_author"):
                return "pending"
            return "duplicate"
        if not verify_signature(pub, canonical_bytes(env.body), env.signature):
            self._alert("invalid_signature", env.origin, f"invalid signature from peer {from_peer}", [])
            return self._reject("bad_signature", raw, from_peer)

        # Equivocation / replay: one (origin, seq) must map to exactly one event.
        existing = self.store.event_at(env.origin, env.seq)
        if existing and existing != env.event_id:
            self._alert("equivocation", env.origin,
                        f"node signed two different events with author_seq {env.seq}", [existing, env.event_id])
            return self._reject("equivocation", raw, from_peer)

        if env.event_type not in MEMBERSHIP_TYPES:
            ok, why = self.membership.is_valid_author(env.origin, env.seq, env.body["created_at"])
            if why == "certificate_expired" and self.store.counts().get("pending", 0) < MAX_PENDING:
                # The renewal may simply not have reached us yet (partition, delayed relay).
                # Hold it like an unknown author's event: not applied, not relayed, re-checked
                # whenever a membership event lands. If no renewal ever covers it, it stays out.
                env.relay.hops += 1
                env.relay.received_from = from_peer
                env.relay.received_at = _ms()
                return "pending" if self.store.insert_event(env, status="pending", reason=why) else "duplicate"
            if not ok:
                return self._reject(why, raw, from_peer)
            role = self.membership.role_of(env.origin)
            if not can_emit(role, env.event_type):
                return self._reject("unauthorized", raw, from_peer)

        env.relay.hops += 1
        env.relay.received_from = from_peer
        env.relay.received_at = _ms()
        if not self.store.insert_event(env):
            return "duplicate"
        if env.event_type in MEMBERSHIP_TYPES:
            ok, why = self._apply_membership(self.membership, env)
            if not ok:
                self.store.set_status(env.event_id, "pending", why)
            else:
                self._retry_pending()
        self._notify(env, from_peer or "remote")
        return "new"

    def _retry_pending(self) -> None:
        for env in self.store.events("pending"):
            if env.event_type not in MEMBERSHIP_TYPES and self.membership.public_key(env.origin) is None:
                continue
            raw = {"body": env.body, "signature": env.signature, "relay": {"hops": max(0, env.relay.hops - 1),
                   "received_from": env.relay.received_from}}
            # remove the pending row and re-run full validation
            with self.store._lock:
                self.store._db.execute("DELETE FROM events WHERE event_id=?", (env.event_id,))
            self.ingest(raw, env.relay.received_from, _retry=True)

    def _alert(self, kind: str, subject: str | None, detail: str, evidence: list[str]) -> None:
        self.store.audit("security_alert", "critical", alert_kind=kind, subject=subject, detail=detail, evidence=evidence)
        role = self.role
        if role and can_emit(role, EventType.SECURITY_ALERT):
            try:
                self.create(EventType.SECURITY_ALERT, {"kind": kind, "subject_node_id": subject, "detail": detail[:500],
                                                       "evidence_event_ids": evidence[:8]}, priority=Priority.HIGH)
            except Exception:  # alerts must never break ingest
                pass

    def _notify(self, env: Envelope, source: str) -> None:
        for fn in list(self.listeners):
            try:
                fn(env, source)
            except Exception:
                pass

    # ---- admin helpers --------------------------------------------------------
    def grant_membership(self, public_key: str, role: str, display_name: str, valid_days: int = 30) -> Envelope:
        from ..security.identity import node_id_from_public_key
        now = _ms()
        return self.create(EventType.MEMBERSHIP_GRANTED, {
            "group_id": self.group.group_id, "node_id": node_id_from_public_key(public_key),
            "public_key": public_key, "role": role, "display_name": display_name,
            "valid_from": now - 60_000, "valid_until": now + valid_days * 86_400_000, "key_epoch": 0,
        }, priority=Priority.CRITICAL, hop_limit=16)

    def revoke_membership(self, node_id: str, reason: str, max_valid_seq: int | None = None) -> Envelope:
        if max_valid_seq is None:
            max_valid_seq = self.store.max_seq(node_id)
        return self.create(EventType.MEMBERSHIP_REVOKED, {
            "group_id": self.group.group_id, "node_id": node_id, "reason": reason,
            "effective_from": _ms(), "max_valid_seq": max_valid_seq,
        }, priority=Priority.CRITICAL, hop_limit=16)
