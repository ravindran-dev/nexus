"""Group membership: admin-signed certificates distributed as replicated events.

A group is defined by its administrator's Ed25519 public key (exchanged out of band,
e.g. by QR code). The admin issues MEMBERSHIP_GRANTED events binding a node's public
key to a role, and MEMBERSHIP_REVOKED events. Because certificates are ordinary
signed events, they reach peers by the same store-and-forward path as reports, so a
node can verify a report relayed from an author it has never met.

Limitations (documented in docs/THREAT_MODEL.md): revocation only takes effect on a
node once the revocation event reaches it; a stolen, still-enrolled device can sign
valid events until then.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from .identity import node_id_from_public_key
from .roles import Role

CLOCK_SKEW_MS = 300_000  # tolerated difference between device clocks


@dataclass(frozen=True)
class GroupConfig:
    group_id: str
    name: str
    admin_public_key: str
    admin_name: str = "Group administrator"

    @property
    def admin_node_id(self) -> str:
        return node_id_from_public_key(self.admin_public_key)

    def to_dict(self) -> dict:
        return {"group_id": self.group_id, "name": self.name, "admin_public_key": self.admin_public_key, "admin_name": self.admin_name}

    @classmethod
    def from_dict(cls, d: dict) -> "GroupConfig":
        return cls(d["group_id"], d["name"], d["admin_public_key"], str(d.get("admin_name") or "Group administrator")[:80])

    def save(self, path: str | Path) -> None:
        Path(path).write_text(json.dumps(self.to_dict(), indent=2))

    @classmethod
    def load(cls, path: str | Path) -> "GroupConfig":
        return cls.from_dict(json.loads(Path(path).read_text()))


@dataclass(frozen=True)
class MembershipCert:
    node_id: str
    public_key: str
    role: str
    display_name: str
    valid_from: int
    valid_until: int
    grant_event_id: str


class Membership:
    """In-memory view of who belongs to the group, derived from membership events."""

    def __init__(self, group: GroupConfig):
        self.group = group
        self.certs: dict[str, MembershipCert] = {}
        self.revoked: dict[str, int] = {}  # node_id -> max_valid_seq
        # The administrator is a member by definition of the group.
        self.certs[group.admin_node_id] = MembershipCert(
            group.admin_node_id, group.admin_public_key, Role.ADMINISTRATOR.value, group.admin_name,
            0, 2**53 - 1, "genesis")

    def public_key(self, node_id: str) -> str | None:
        c = self.certs.get(node_id)
        return c.public_key if c else None

    def role_of(self, node_id: str) -> str | None:
        c = self.certs.get(node_id)
        return c.role if c else None

    def is_valid_author(self, node_id: str, seq: int, created_at: int) -> tuple[bool, str]:
        """``created_at`` is the event's own signed timestamp, so the answer is the same on
        every replica and on every replay. Only expiry is checked: a phone whose clock runs
        behind must not lose its reports, so ``valid_from`` is not enforced. The timestamp
        is claimed by the author, so expiry stops honest devices with lapsed certificates;
        a compromised device is stopped by revocation."""
        c = self.certs.get(node_id)
        if c is None:
            return False, "unknown_author"
        if node_id in self.revoked and seq > self.revoked[node_id]:
            return False, "revoked_author"
        if created_at > c.valid_until + CLOCK_SKEW_MS:
            return False, "certificate_expired"
        return True, "ok"

    def expires_at(self, node_id: str) -> int | None:
        c = self.certs.get(node_id)
        return c.valid_until if c else None

    def apply_grant(self, event_id: str, origin: str, payload: dict) -> tuple[bool, str]:
        if origin != self.group.admin_node_id:
            return False, "grant_not_from_admin"
        if payload["group_id"] != self.group.group_id:
            return False, "wrong_group"
        if node_id_from_public_key(payload["public_key"]) != payload["node_id"]:
            return False, "node_id_key_mismatch"
        existing = self.certs.get(payload["node_id"])
        if existing and existing.public_key != payload["public_key"]:
            # Key rotation is expressed as revoke(old node id) + grant(new node id);
            # rebinding a node id to a different key is impossible by construction.
            return False, "conflicting_key"
        if existing and existing.grant_event_id == "genesis":
            return False, "cannot_regrant_admin"
        # Replay order is deterministic (logical clock, event id), so the admin's latest
        # grant for a node wins identically on every replica (role change).
        self.certs[payload["node_id"]] = MembershipCert(
            payload["node_id"], payload["public_key"], payload["role"], payload["display_name"],
            payload["valid_from"], payload["valid_until"], event_id)
        return True, "ok"

    def apply_revocation(self, origin: str, payload: dict) -> tuple[bool, str]:
        if origin != self.group.admin_node_id:
            return False, "revocation_not_from_admin"
        if payload["node_id"] == self.group.admin_node_id:
            return False, "cannot_revoke_admin"
        prev = self.revoked.get(payload["node_id"])
        # Deterministic merge of concurrent revocations: the stricter one wins.
        self.revoked[payload["node_id"]] = payload["max_valid_seq"] if prev is None else min(prev, payload["max_valid_seq"])
        return True, "ok"

    def members(self) -> list[dict]:
        return [dict(node_id=c.node_id, role=c.role, display_name=c.display_name, public_key=c.public_key,
                     revoked=c.node_id in self.revoked, max_valid_seq=self.revoked.get(c.node_id),
                     valid_until=c.valid_until)
                for c in sorted(self.certs.values(), key=lambda c: c.node_id)]
