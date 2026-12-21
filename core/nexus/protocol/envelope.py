"""NEXUS event envelope (protocol version 1.0).

An envelope has two parts:

* ``body`` - immutable, canonically encoded and signed by the origin node.
* ``relay`` - mutable per-hop metadata (hop count, previous hop). Never signed,
  never trusted for correctness, rewritten at every hop.

``event_id`` is content-addressed: ``sha256(canonical(body_without_id))`` truncated to
128 bits, hex encoded. A receiver recomputes it, so an event cannot be relabelled,
and identical content can never be stored twice.
"""
from __future__ import annotations

import hashlib
import time
from dataclasses import dataclass, field
from enum import Enum, IntEnum
from typing import Any

from .canonical import canonical_bytes, CanonicalError
from .. import PROTOCOL_VERSION

MAX_PAYLOAD_BYTES = 16 * 1024          # signed payload limit
MAX_ENVELOPE_BYTES = 24 * 1024         # whole serialized envelope limit
MAX_HOP_LIMIT = 16
MAX_REFS = 32
SUPPORTED_MAJOR = "1"


class ProtocolError(ValueError):
    """Raised for malformed or non-conforming envelopes (reason in ``code``)."""

    def __init__(self, code: str, detail: str = ""):
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code
        self.detail = detail


class Priority(IntEnum):
    LOW = 0
    NORMAL = 1
    HIGH = 2
    CRITICAL = 3


class EventType(str, Enum):
    """Replicated (signed, persisted, gossiped) event types."""

    MEMBERSHIP_GRANTED = "MEMBERSHIP_GRANTED"
    MEMBERSHIP_REVOKED = "MEMBERSHIP_REVOKED"
    CAPABILITY_ADVERTISEMENT = "CAPABILITY_ADVERTISEMENT"
    INCIDENT_CREATED = "INCIDENT_CREATED"
    INCIDENT_UPDATED = "INCIDENT_UPDATED"
    INCIDENT_OBSERVATION = "INCIDENT_OBSERVATION"
    OBSERVATION_LINKED = "OBSERVATION_LINKED"
    OBSERVATION_UNLINKED = "OBSERVATION_UNLINKED"
    RESOURCE_ADVERTISEMENT = "RESOURCE_ADVERTISEMENT"
    RESOURCE_UPDATED = "RESOURCE_UPDATED"
    ROAD_STATUS = "ROAD_STATUS"
    ASSIGNMENT_PROPOSED = "ASSIGNMENT_PROPOSED"
    ASSIGNMENT_APPROVED = "ASSIGNMENT_APPROVED"
    ASSIGNMENT_CANCELLED = "ASSIGNMENT_CANCELLED"
    CONFLICT_RESOLVED = "CONFLICT_RESOLVED"
    TOMBSTONE = "TOMBSTONE"
    SECURITY_ALERT = "SECURITY_ALERT"


class LinkMessage(str, Enum):
    """Point-to-point link messages (inside an authenticated channel, never persisted)."""

    HELLO = "HELLO"
    AUTH = "AUTH"
    PEER_STATUS = "PEER_STATUS"
    HEARTBEAT = "HEARTBEAT"
    SYNC_REQUEST = "SYNC_REQUEST"      # inventory summary: "this is what I have"
    SYNC_RESPONSE = "SYNC_RESPONSE"    # batch of events the peer lacks
    ACK = "ACK"                        # durable receipt of event ids
    BYE = "BYE"
    JOIN_REQUEST = "JOIN_REQUEST"      # unenrolled device -> admin: {display_name, platform, requested_role}
    JOIN_STATUS = "JOIN_STATUS"        # admin -> unenrolled device: {state: pending|rejected}


BODY_FIELDS = {
    "protocol_version", "event_id", "origin_node_id", "author_seq", "event_type",
    "created_at", "logical_clock", "priority", "hop_limit", "expires_at", "refs", "payload",
}


def _hash_hex(data: bytes, n: int = 32) -> str:
    return hashlib.sha256(data).hexdigest()[:n]


def compute_event_id(body_without_id: dict[str, Any]) -> str:
    return _hash_hex(canonical_bytes(body_without_id))


def now_ms() -> int:
    return int(time.time() * 1000)


@dataclass
class RelayMeta:
    hops: int = 0
    received_from: str | None = None
    received_at: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return {"hops": self.hops, "received_from": self.received_from, "received_at": self.received_at}

    @classmethod
    def from_dict(cls, d: dict[str, Any] | None) -> "RelayMeta":
        d = d or {}
        hops = d.get("hops", 0)
        if not isinstance(hops, int) or hops < 0 or hops > 255:
            raise ProtocolError("bad_relay", "hops")
        return cls(hops=hops, received_from=d.get("received_from"), received_at=d.get("received_at"))


@dataclass
class Envelope:
    body: dict[str, Any]
    signature: str  # hex Ed25519 signature over canonical(body)
    relay: RelayMeta = field(default_factory=RelayMeta)

    # ---- convenient accessors -------------------------------------------------
    @property
    def event_id(self) -> str:
        return self.body["event_id"]

    @property
    def origin(self) -> str:
        return self.body["origin_node_id"]

    @property
    def seq(self) -> int:
        return self.body["author_seq"]

    @property
    def event_type(self) -> str:
        return self.body["event_type"]

    @property
    def payload(self) -> dict[str, Any]:
        return self.body["payload"]

    @property
    def lamport(self) -> int:
        return self.body["logical_clock"]

    @property
    def priority(self) -> int:
        return self.body["priority"]

    @property
    def refs(self) -> list[str]:
        return self.body["refs"]

    @property
    def created_at(self) -> int:
        return self.body["created_at"]

    def signed_bytes(self) -> bytes:
        return canonical_bytes(self.body)

    def is_expired(self, at_ms: int | None = None) -> bool:
        exp = self.body.get("expires_at")
        return exp is not None and (at_ms or now_ms()) > exp

    def to_dict(self) -> dict[str, Any]:
        return {"body": self.body, "signature": self.signature, "relay": self.relay.to_dict()}

    def wire_size(self) -> int:
        return len(canonical_bytes({"body": self.body, "signature": self.signature}))

    @classmethod
    def from_dict(cls, d: Any) -> "Envelope":
        """Parse and structurally validate an untrusted envelope. Does NOT verify signature."""
        if not isinstance(d, dict):
            raise ProtocolError("malformed", "envelope must be an object")
        body, sig = d.get("body"), d.get("signature")
        if not isinstance(body, dict) or not isinstance(sig, str):
            raise ProtocolError("malformed", "missing body/signature")
        if len(sig) != 128 or any(c not in "0123456789abcdef" for c in sig):
            raise ProtocolError("malformed", "signature encoding")
        env = cls(body=body, signature=sig, relay=RelayMeta.from_dict(d.get("relay")))
        validate_body(body)
        return env


def validate_body(body: dict[str, Any]) -> None:
    keys = set(body)
    if keys != BODY_FIELDS:
        raise ProtocolError("malformed", f"fields mismatch: missing={sorted(BODY_FIELDS - keys)} extra={sorted(keys - BODY_FIELDS)}")
    pv = body["protocol_version"]
    if not isinstance(pv, str) or pv.split(".")[0] != SUPPORTED_MAJOR:
        raise ProtocolError("unsupported_version", str(pv))
    if body["event_type"] not in EventType._value2member_map_:
        raise ProtocolError("unknown_type", str(body["event_type"]))
    origin = body["origin_node_id"]
    if not isinstance(origin, str) or len(origin) != 32:
        raise ProtocolError("malformed", "origin_node_id")
    for k in ("author_seq", "logical_clock", "created_at", "hop_limit", "priority"):
        if not isinstance(body[k], int) or isinstance(body[k], bool) or body[k] < 0:
            raise ProtocolError("malformed", k)
    if body["author_seq"] < 1:
        raise ProtocolError("malformed", "author_seq")
    if body["hop_limit"] > MAX_HOP_LIMIT:
        raise ProtocolError("malformed", "hop_limit")
    if body["priority"] > Priority.CRITICAL:
        raise ProtocolError("malformed", "priority")
    exp = body["expires_at"]
    if exp is not None and (not isinstance(exp, int) or exp < body["created_at"]):
        raise ProtocolError("malformed", "expires_at")
    refs = body["refs"]
    if not isinstance(refs, list) or len(refs) > MAX_REFS or not all(isinstance(r, str) and len(r) == 32 for r in refs):
        raise ProtocolError("malformed", "refs")
    if not isinstance(body["payload"], dict):
        raise ProtocolError("malformed", "payload")
    try:
        payload_size = len(canonical_bytes(body["payload"]))
        total = len(canonical_bytes(body))
    except CanonicalError as exc:
        raise ProtocolError("malformed", str(exc)) from exc
    if payload_size > MAX_PAYLOAD_BYTES:
        raise ProtocolError("oversized", f"payload {payload_size} bytes")
    if total > MAX_ENVELOPE_BYTES:
        raise ProtocolError("oversized", f"envelope {total} bytes")
    unsigned = {k: v for k, v in body.items() if k != "event_id"}
    if compute_event_id(unsigned) != body["event_id"]:
        raise ProtocolError("bad_event_id", "content hash mismatch")


def build_envelope(*, signer, event_type: EventType | str, payload: dict[str, Any], author_seq: int,
                   logical_clock: int, priority: int = Priority.NORMAL, hop_limit: int = 8,
                   ttl_ms: int | None = None, refs: list[str] | None = None,
                   created_at: int | None = None) -> Envelope:
    """Create and sign a new envelope. ``signer`` must expose ``node_id`` and ``sign(bytes)->bytes``."""
    created = created_at if created_at is not None else now_ms()
    et = event_type.value if isinstance(event_type, EventType) else str(event_type)
    unsigned = {
        "protocol_version": PROTOCOL_VERSION,
        "origin_node_id": signer.node_id,
        "author_seq": author_seq,
        "event_type": et,
        "created_at": created,
        "logical_clock": logical_clock,
        "priority": int(priority),
        "hop_limit": hop_limit,
        "expires_at": created + ttl_ms if ttl_ms else None,
        "refs": sorted(set(refs or [])),
        "payload": payload,
    }
    body = dict(unsigned, event_id=compute_event_id(unsigned))
    validate_body(body)
    sig = signer.sign(canonical_bytes(body)).hex()
    return Envelope(body=body, signature=sig)
