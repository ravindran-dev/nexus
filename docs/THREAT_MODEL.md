# NEXUS threat model

Scope: NEXUS 0.1.0, protocol 1.0, as in this repository. NEXUS is a prototype. It is not
certified for real emergency deployment.

## What NEXUS protects, and what it cannot

| Property | Mechanism | Holds against | Does not hold against |
| --- | --- | --- | --- |
| Authorship of every event | Ed25519 signature over canonical JSON; content-addressed `event_id` | Forged or edited events, relabelled ids | A stolen, still-enrolled device key |
| Group membership | Admin-signed `MEMBERSHIP_GRANTED` / `MEMBERSHIP_REVOKED` events | Devices the admin never approved | A compromised admin key (single trust anchor) |
| One history per author | `(origin, author_seq)` maps to one event; a second one is equivocation | A member signing two versions of the same report | Nothing more: the first version seen wins locally |
| Link confidentiality and integrity | SIGMA-style X25519 + Ed25519 handshake, HKDF, ChaCha20-Poly1305 frames | Passive listeners, frame tampering, replay inside a link | Traffic analysis (who talks to whom, when, how much) |
| Local API | `RequestGuard` (Host, Origin, request type), bearer token off loopback | DNS rebinding, cross-site forms and fetches, cross-site WebSockets | Malware running as the same OS user, which can read the key file and database |
| Convergence | Deterministic reducer over the event set | Delivery order, duplicates, delays | Replicas that never receive the same events |

Signatures prove who wrote something, not that it is true. Relayed copies never count as
corroboration, and AI detections never count towards verification labels.

## Adversaries

1. **Outsider on the same network.** Has no group key. Cannot join without admin approval, sees
   no group data before approval, cannot read link traffic. Can flood connection attempts
   (mitigation: per-peer blocking, bounded join queue of 100).
2. **Malicious or compromised member.** Holds a valid key. Can sign false reports and
   updates within its role's permissions, and can sign events with any `created_at` it likes.
   Mitigations: role matrix, rate limits per peer, equivocation detection, revocation, and
   human review of every assignment. Detection only: timestamp anomalies (see below).
3. **Stolen device.** Same as (2) until the admin revokes it and the revocation reaches peers.
4. **Web page in the operator's browser.** Mitigated by `RequestGuard`; see SECURITY_AUDIT.md.
5. **Compromised administrator device.** Can enrol attackers and revoke everyone. There is no
   multi-admin quorum. Out of scope for this prototype; listed in KNOWN_LIMITATIONS.md.

## Time, expiry and backdating

Certificates carry `valid_from` and `valid_until`. NEXUS checks expiry against the event's
own signed `created_at`, never against the receiving device's clock. That choice is what
lets every replica reach the same decision, whatever its clock says and whenever the event
arrives.

- A report signed while the certificate was valid stays valid forever, however late it is
  delivered (weeks of partition are fine).
- A report whose `created_at` is past `valid_until` + 5 minutes of clock tolerance is held
  as *pending*: not shown, not relayed. If a renewal from the admin arrives later, the
  report is re-checked and released. Otherwise it stays held. Held events are capped at 20,000.
- A device refuses to author events once its own certificate has expired.
- `valid_from` is not enforced. A phone whose clock runs behind must not lose its reports.

**Limitation, by construction:** `created_at` is claimed by the author. On a disconnected
network there is no trusted time source. An expired or malicious device can backdate an
event into its old validity window, and NEXUS cannot tell. What it does:

- Every replica runs the same deterministic check for timestamps that run backwards
  against the same author's earlier sequence numbers. It lists them under
  `time_anomalies` for coordinators to review.
- Revocation is the real control. A revocation names `max_valid_seq`, which does not
  depend on any clock: events above it are refused regardless of their timestamp.

## Revocation and partitions

- Revocation takes effect on a device only when the revocation event reaches it. Until
  then that device still accepts the revoked author's new events. During a partition this
  window can be long.
- Events with `author_seq <= max_valid_seq` stay valid. Other members relay them, so
  history recorded before the revocation is not lost.
- A revoked device cannot open sessions with members who know about the revocation
  (`authorize_peer`). That is intended: a session would let it push events and probe the
  group. Its valid history still arrives through authorised relays. This is tested in
  `tests/test_membership_validity.py::test_revocation_keeps_history_and_blocks_new_events`.
- If revocations conflict, the stricter (lower) `max_valid_seq` wins on every replica.

## Not defended

- Physical-layer jamming, radio range and battery exhaustion. These are untested.
  Radio transports are Wi-Fi LAN or hotspot, and Bluetooth between paired phones (built, not yet
  tested between real phones). Pairing is not trusted: a paired phone passes the same handshake
  and membership check, and is refused if it is not enrolled.
- Metadata privacy: node ids and timing are visible to peers.
- A key extracted from a device: keys are PKCS8 files, encrypted only if
  `NEXUS_KEY_PASSPHRASE` is set. The Android app does not use the hardware keystore.
- Formal verification of the handshake. A reviewed Noise XX implementation is recommended
  before any real deployment.
