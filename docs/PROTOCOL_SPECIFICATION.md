# NEXUS protocol specification

Protocol version **1.0** (package 0.1.0). Reference implementations: Python
(`core/nexus/protocol`, `sync`, `networking`, `storage`) and Kotlin
(`apps/android/nexus-core-kt`). The two must produce byte-identical canonical encodings.
`tests/test_interop.py` and `InteropTest.kt` check this against shared vectors.

Status: prototype. The handshake has not been formally analysed. Not certified for
emergency deployment.

## 1. Identity

- Each device has an Ed25519 key pair. `node_id` is derived from the public key
  (`security/identity.py`, `node_id_from_public_key`).
- A group is identified by `group_id` and anchored by the administrator's public key.
  Membership is itself an event (see section 5).

## 2. Canonical encoding

JSON with keys sorted, no whitespace, UTF-8, integers only. Floats are rejected
(`CanonicalError`), because their text form differs between languages. Coordinates are
carried as integer microdegrees.

## 3. Event envelope

```
{ "body": { ...signed... }, "signature": "<hex Ed25519 over canonical(body)>",
  "relay": { "hops": int, "received_from": str|null, "received_at": int|null } }
```

Body fields (all required): `protocol_version`, `event_id`, `origin_node_id`,
`author_seq`, `event_type`, `created_at` (ms, author's clock), `logical_clock` (Lamport),
`priority` (0 LOW to 3 CRITICAL), `hop_limit` (at most 16), `expires_at` (ms or null),
`refs` (at most 32 event ids), `payload`.

- `event_id` = first 128 bits of SHA-256(canonical(body without `event_id`)), in hex.
  Receivers recompute it.
- Size limits: signed payload 16 KiB; serialized envelope 24 KiB.
- `relay` is never signed or trusted. It is rewritten at every hop.
- A major-version mismatch is rejected (`SUPPORTED_MAJOR = "1"`).

### Event types

`MEMBERSHIP_GRANTED`, `MEMBERSHIP_REVOKED`, `CAPABILITY_ADVERTISEMENT`,
`INCIDENT_CREATED`, `INCIDENT_UPDATED`, `INCIDENT_OBSERVATION`, `OBSERVATION_LINKED`,
`OBSERVATION_UNLINKED`, `RESOURCE_ADVERTISEMENT`, `RESOURCE_UPDATED`, `ROAD_STATUS`,
`ASSIGNMENT_PROPOSED`, `ASSIGNMENT_APPROVED`, `ASSIGNMENT_CANCELLED`, `CONFLICT_RESOLVED`,
`TOMBSTONE`, `SECURITY_ALERT`.

### Roles (`security/roles.py`)

| Role | May emit |
| --- | --- |
| observer | capability adverts, security alerts |
| civilian_reporter | + incident created, observation, road status |
| rescue_volunteer | + resource advert/update, incident update, observation link |
| authorized_responder | + assignment proposed, observation unlink |
| incident_coordinator | + assignment approved/cancelled, conflict resolved, tombstone |
| administrator | everything above + membership granted/revoked |

Civilians and volunteers may not set incident status to `resolved`, `assigned`,
`corroborated` or `disputed`.

## 4. Acceptance rules (ingest)

Applied in this order on every replica (`sync/replica.py`):

1. Parse and validate the body: required fields, types, limits, known type, version.
2. Recompute `event_id`; verify the signature against `origin_node_id`.
3. Duplicate (same `event_id`): counted, not stored again.
4. Equivocation (same `(origin, author_seq)`, different id): refused, and a
   `SECURITY_ALERT` is raised once.
5. Authority: `is_valid_author(origin, seq, created_at)`:
   - unknown author: held as **pending**, retried when membership changes;
   - revoked and `seq > max_valid_seq`: refused;
   - `created_at > valid_until + 300 000 ms`: held as pending (`certificate_expired`),
     so a later renewal can release it;
   - role does not permit the event type: refused.
6. `hop_limit`: an event is relayed only while `relay.hops < hop_limit`. Membership
   events use 16; everything else defaults to 8.
7. Pending is capped at 20 000 events. Beyond that, new pending candidates are
   refused (`pending_full`).

## 5. Membership

- `MEMBERSHIP_GRANTED {public_key, node_id, role, display_name, valid_from,
  valid_until}`, signed by the admin. Default validity is 30 days. The admin node renews
  automatically 7 days before expiry. A later grant for the same node replaces the
  earlier one. "Later" means later in `(logical_clock, event_id)` order, so every replica
  picks the same one. A grant cannot rebind a node id to a different key.
- `MEMBERSHIP_REVOKED {node_id, max_valid_seq, reason}`. Events with
  `author_seq <= max_valid_seq` stay valid. With several revocations, the lowest
  `max_valid_seq` wins. A revoked device cannot be renewed.
- Expiry is judged against the event's own `created_at`, never the receiver's clock.
  See THREAT_MODEL.md for the backdating limitation.

## 6. Secure link (`networking/secure_channel.py`)

```
I -> R : HELLO_I {node_id, public_key, group_id, eph_x25519, nonce, cert?, caps}
R -> I : HELLO_R {...}
T      = SHA-256(canonical(HELLO_I) || canonical(HELLO_R))
I -> R : AUTH {Ed25519_I("nexus-auth-v1|I|" || T)}
R -> I : AUTH {Ed25519_R("nexus-auth-v1|R|" || T)}
keys   = HKDF-SHA256(X25519(eph_I, eph_R), salt=T, info="nexus-link-v1") -> k_i2r || k_r2i
```

Frames are a 4-byte big-endian length followed by a ChaCha20-Poly1305 ciphertext, with a
per-direction 64-bit counter nonce. The maximum frame is 512 KiB and the handshake timeout
is 10 s. Any authentication failure closes the link. Each side calls `authorize(peer)`:
the peer must be an enrolled, non-revoked member, or the link is used only for the join
flow.

## 7. Synchronisation (`sync/session.py`)

Link messages: `HELLO`, `AUTH`, `PEER_STATUS`, `HEARTBEAT`, `SYNC_REQUEST`,
`SYNC_RESPONSE`, plus join messages.

- On connect, each side sends `SYNC_REQUEST {summary}`. The other side answers with
  `SYNC_RESPONSE {events}` containing what the requester lacks. Membership events go
  first, then events by priority, highest first.
- Batches hold at most 200 events or 256 KiB. The sender also limits the bytes in flight, sent
  but not acknowledged, to what the link carries in a few seconds (`sync/window.py`,
  `SendWindow.kt`): two messages of 16 KiB at first, more while acknowledgements return within
  2 s, fewer when they take over 5 s or do not come within 10 s; between two of 8 KiB and two of
  256 KiB. This is the sender's choice alone. The messages are the same as before, so older
  nodes need no change.
- Push: newly accepted events are queued per peer (bounded, 5 000). If the queue
  overflows, events are dropped from the queue and anti-entropy recovers them.
- `HEARTBEAT` every 3 s (±20% jitter) carries the summary, so any loss is repaired. A
  peer is dropped after 12 s of silence. Arriving bytes of an unfinished message are not
  silence, for up to 120 s per message. On a slow link heartbeats come less often: a node does
  not send two in a row while an acknowledgement or a report waits.
- Inbound rate limit per peer: token bucket, 200 events/s, burst 600. A link is closed
  after 20 invalid events.

### Summary format

```
{ "vv":      {origin: highest contiguous seq},
  "extras":  {origin: [held seqs above vv, at most 256]},
  "truncated": [origins whose extras were cut],
  "ranges":  {origin: [[first, last], ... at most 512 runs above vv]},
  "ranges_truncated": [origins whose ranges were cut] }
```

`truncated`, `ranges` and `ranges_truncated` were added in Phase 2. They are optional,
so 1.0 peers that do not send them still interoperate. A sender decides whether the peer
holds `(origin, seq)` like this:

1. `seq <= vv[origin]`: held.
2. If `ranges` covers `seq`: held.
3. If `extras` lists `seq`: held.
4. Otherwise, if the list for that origin was truncated and `seq` lies beyond the
   highest seq described: treated as held for this round, so described gaps are filled
   first. The next summary describes the remainder.
5. Otherwise: missing; send it.

Without rule 4, a receiver missing one low-priority event while holding more than 256
later ones made the sender resend the same duplicates forever (SECURITY_AUDIT.md, R1).

## 8. State

Replicas fold the accepted event set in `(logical_clock, event_id)` order into a state
(`graph/reducer.py`, Kotlin `State.kt`). The result depends only on the set. Concurrent
updates to the same field are kept as multiple values and surfaced as conflicts; they are
never silently overwritten. `state_digest` (SHA-256 of the canonical state) exists in
Python only.

## 9. Storage

SQLite in WAL mode with `synchronous=FULL`. An event and its author's sequence counter are
written in one transaction. Startup runs `PRAGMA quick_check`. `nexus verify` re-hashes
every stored event, and `nexus backup` takes an online copy. There is no schema version
field yet (`user_version`); see KNOWN_LIMITATIONS.md.
