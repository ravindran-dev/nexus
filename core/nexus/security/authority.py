"""Authorization status of each event, decided from the signed event set alone.

Offline devices share no trusted clock, so the ``created_at`` an author signs is a claim,
not proof of when the event was made. Expiry is checked against that claim at ingest
(``Membership.is_valid_author``). This module adds what the event set itself can show,
deterministically, so every replica holding the same events reaches the same answer:

``valid``      Nothing contradicts the author's claim.

``backdated``  Causal proof the event was made after the author's certificate expired:
               it references (directly, or through the author's own earlier events) an
               administrator event whose time is past that expiry. A reference can only
               be made to an event that already exists, so the claim is false. Refused.

``uncertain``  The author's certificate has expired by *trusted time* (the latest time
               the administrator has signed, since the administrator's device is the
               group's time reference), and no other member's event signed before that
               expiry references this event or a later one by the same author. The
               administrator's device signs such references periodically (checkpoints),
               so history from devices that were in contact is anchored. It may be an honest report that was delivered
               late, or it may be backdated: the set cannot tell. Also ``uncertain``: an
               event whose time runs backwards against its author's earlier events.

Effects (applied by the reducer): ``backdated`` events are rejected. ``uncertain``
events stay visible for review, but privileged operations (approvals, cancellations,
conflict resolutions, tombstones, owner acceptances, safety-relevant status changes) are
held instead of applied, and uncertain reports do not count as corroboration.

Limits: a device that never references anything after its expiry and keeps its
timestamps plausible produces ``uncertain``, not ``backdated`` events. Revocation with
``max_valid_seq`` remains the hard control. See docs/MEMBERSHIP_SECURITY_MODEL.md.
"""
from __future__ import annotations

from ..protocol.envelope import Envelope, EventType as E
from .membership import CLOCK_SKEW_MS, GroupConfig, Membership

PRIVILEGED = {E.ASSIGNMENT_APPROVED.value, E.ASSIGNMENT_CANCELLED.value, E.CONFLICT_RESOLVED.value,
              E.TOMBSTONE.value, E.OBSERVATION_UNLINKED.value}
_MEMBERSHIP = {E.MEMBERSHIP_GRANTED.value, E.MEMBERSHIP_REVOKED.value}


def classify(group: GroupConfig, events: list[Envelope], skew_ms: int = CLOCK_SKEW_MS) -> dict[str, tuple[str, str]]:
    """event_id -> (status, reason) for every non-valid event. Absent ids are ``valid``.

    Reads only event_id, origin, seq, lamport, event_type, created_at and refs (payload for
    membership events), so ``events`` may be light ``EventMeta`` rows instead of Envelopes."""
    ordered = sorted(events, key=lambda e: (e.lamport, e.event_id))
    members = Membership(group)
    for env in ordered:                      # final certificates (latest grant wins, as in the reducer)
        if env.event_type == E.MEMBERSHIP_GRANTED.value:
            members.apply_grant(env.event_id, env.origin, env.payload)
        elif env.event_type == E.MEMBERSHIP_REVOKED.value:
            members.apply_revocation(env.origin, env.payload)
    admin = group.admin_node_id
    by_id = {e.event_id: e for e in events}
    admin_times = [e.created_at for e in events if e.origin == admin]
    trusted_now = max(admin_times) if admin_times else None

    # Per author: the highest seq another member referenced before the author's expiry. An
    # author signs its seqs in order, so everything up to it provably existed by then.
    expiry_of = {nid: c.valid_until + skew_ms for nid, c in members.certs.items()}
    anchors: dict[str, int] = {}
    for x in events:
        for r in x.refs:
            ref = by_id.get(r)
            if ref is None or ref.origin == x.origin or ref.origin not in expiry_of:
                continue
            if x.created_at <= expiry_of[ref.origin] and ref.seq > anchors.get(ref.origin, 0):
                anchors[ref.origin] = ref.seq

    out: dict[str, tuple[str, str]] = {}
    by_origin: dict[str, list[Envelope]] = {}
    for e in events:
        if e.event_type not in _MEMBERSHIP and e.origin != admin:
            by_origin.setdefault(e.origin, []).append(e)
    for origin, chain in by_origin.items():
        cert = members.certs.get(origin)
        if cert is None:
            continue
        expiry = cert.valid_until + skew_ms
        anchor_seq = anchors.get(origin, 0)
        floor = 0              # latest admin time this author provably saw before signing
        latest_claim = None
        for e in sorted(chain, key=lambda x: x.seq):
            for r in e.refs:
                ref = by_id.get(r)
                if ref is not None and ref.origin == admin:
                    floor = max(floor, ref.created_at)
            t = e.created_at
            if floor > expiry:
                out[e.event_id] = ("backdated", "references an administrator event signed after this author's certificate expired")
            elif latest_claim is not None and t < latest_claim - skew_ms:
                out[e.event_id] = ("uncertain", "timestamp runs backwards against the author's earlier events")
            elif trusted_now is not None and trusted_now > expiry:
                if e.seq > anchor_seq:
                    out[e.event_id] = ("uncertain", "author's certificate has expired and nothing signed before the expiry vouches for this event")
            latest_claim = t if latest_claim is None else max(latest_claim, t)
    return out
