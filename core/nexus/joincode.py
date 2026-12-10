"""Join codes: how a new device learns which group to join and where to find it.

Format: ``NEXUS1:`` + base64url(JSON {v, g: group_id, n: group name, k: admin public key hex,
a: ["ip:port", ...]}). The admin public key is the trust anchor: every membership
certificate the device later receives must be signed by it. Shown as a QR code on the
admin's dashboard; the Android app scans it.
"""
from __future__ import annotations

import base64
import json

from .security.membership import GroupConfig

PREFIX = "NEXUS1:"


class JoinCodeError(ValueError):
    pass


def parse(code: str) -> tuple[GroupConfig, list[str]]:
    code = code.strip()
    if not code.startswith(PREFIX):
        raise JoinCodeError("not a NEXUS join code")
    raw = code[len(PREFIX):]
    try:
        d = json.loads(base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4)))
        k = d["k"]
        if len(bytes.fromhex(k)) != 32:
            raise ValueError("admin key length")
        addrs = [a for a in d.get("a", []) if isinstance(a, str) and ":" in a][:8]
        return GroupConfig(str(d["g"]), str(d["n"])[:80], k, str(d.get("an") or "Group administrator")[:80]), addrs
    except (ValueError, KeyError, TypeError) as exc:
        raise JoinCodeError(f"invalid join code: {exc}") from exc
