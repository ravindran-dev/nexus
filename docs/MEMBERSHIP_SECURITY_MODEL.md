# Membership security model

How NEXUS decides whether a signed event's author was allowed to write it, especially when a
device's certificate has expired while it was out of contact. Code:
`core/nexus/security/membership.py`, `core/nexus/security/authority.py`,
`core/nexus/graph/reducer.py`. Kotlin: `Membership.kt`, `Authority.kt`, `State.kt`.

## 1. What is trusted

| Source | Trusted for | Not trusted for |
|---|---|---|
| Group admin key (in the join code) | Granting, renewing, revoking membership; checkpoints | — |
| A member's signature | Who wrote the event | When it was written, or whether it is true |
| `created_at` signed by a member | Ordering that member's own claims | Proving the event existed before a deadline |
| `created_at` signed by the admin | "Trusted time": the latest admin signature seen | Wall-clock accuracy (the admin's clock can drift too) |
| A replica's own clock | Nothing that changes derived state | — |

Every decision below uses only the signed event set, so every replica holding the same events
derives the same state. No replica's wall clock is consulted, which means no divergence between
replicas with different clocks.

## 2. Rules

**Certificate window.** An event is a candidate only if its signed `created_at` is no later than
`valid_until + CLOCK_SKEW_MS` (5 minutes). Events past that are held as `pending`, not applied,
and are retried when a renewal arrives.

**Revocation.** A revocation carries `max_valid_seq`. Events by the revoked device with a higher
`author_seq` are rejected, whatever timestamp they claim.

**Authority status** (`authority.classify`). For every non-admin author whose certificate is
known:

- `expiry = valid_until + CLOCK_SKEW_MS`
- `trusted_now` = newest `created_at` among admin-signed events in the log
- `anchor_seq` = highest `author_seq` of this author that any *other* member referenced in an
  event signed at or before `expiry`. Devices sign their sequence numbers in order, so a
  reference to seq *n* proves seqs 1..*n* existed by then.
- `floor` = newest admin `created_at` among events this author referenced, walking its chain
  in seq order.

| Status | Condition | Effect |
|---|---|---|
| `valid` | none of the below | applied normally |
| `backdated` | `floor > expiry`: the author cited an admin event signed after it expired, yet claims an earlier time | **rejected** (`backdated_after_expiry`) |
| `uncertain` | timestamp runs backwards more than the skew against the author's earlier events | kept, see below |
| `uncertain` | `trusted_now > expiry` and `author_seq > anchor_seq` | kept, see below |

**What "uncertain" means in practice:**

- Incidents and observations are shown, marked `authority: "uncertain"`. They are kept for
  review, never deleted.
- Their reports do not count toward corroboration labels (`partially_corroborated`,
  `multi_source_corroborated`). The assessment lists them as "not counted".
- Privileged operations are **held** in `authority_review` and not applied:
  - `ASSIGNMENT_APPROVED`, `ASSIGNMENT_CANCELLED`, `CONFLICT_RESOLVED`, `TOMBSTONE`,
    `OBSERVATION_UNLINKED`;
  - `INCIDENT_UPDATED` that changes status;
  - resource-owner acknowledgements of an approval.

  An uncertain device therefore cannot silently confirm a booking, cancel one, resolve a
  conflict or delete a report.

**Checkpoints.** The administrator node signs a checkpoint (`NexusNode.checkpoint()`, called
from the renewal loop). It is an ordinary capability advert whose `refs` name each member's
newest event, up to 32. A checkpoint signed before a member expires anchors everything that
member signed up to the referenced seq. Any member's ordinary reference to another member's
event, for example a link or an update, anchors in the same way. Older peers relay checkpoints
unchanged, because the format is not new.

## 3. Worked example

Phone X's certificate expires at 18:00. It is cut off from 17:00. At 17:30 it signs a report
and a tombstone. The admin renews nobody until 21:00.

1. Neither event is referenced by anyone before 18:00 → both `uncertain` once the 21:00 admin
   event arrives.
2. The report is visible with an "uncertain authority" mark and does not count as
   corroboration. The tombstone is held for review.
3. If X had synced at 17:45 and the admin's 17:50 checkpoint referenced the tombstone, the
   tombstone would be `valid`. The proof that it existed comes from the admin, not from X.
4. Suppose X is stolen, and at 22:00 the thief signs an event dated 17:40. If it references
   anything the admin signed after 18:00, it is `backdated` and rejected. If it references
   nothing, it is `uncertain`: shown for review, never trusted.

## 4. Limits

- **Signed time is a claim.** An expired key that references nothing recent can still produce
  events that look like they were signed just before the expiry. Such events are `uncertain`,
  never `valid`, but they are shown. A human decides.
- **Trusted time only moves when the admin signs.** If the admin is offline for days, nothing
  becomes uncertain during that time. This is deliberate: without trusted time, "expired" cannot
  be told apart from "my clock is wrong". The certificate-window check still applies.
- **The admin's clock is the reference.** If it runs far ahead, members can look expired early
  and their unanchored events become uncertain. They are held, not lost, and a renewal
  plus a checkpoint clears it.
- **Anchoring needs references.** A device whose events nobody else referenced before expiry
  stays uncertain even if it was honest. The renewal loop (every 10 minutes on the admin node) and its checkpoints keep this
  window small while devices are in contact.
- **Classification can change as events arrive.** A later-arriving checkpoint can move an event
  from `uncertain` to `valid`, and a later admin event can move one from `valid` to
  `uncertain`. Both directions are deterministic for a given event set.
- **No secure hardware time.** Phones have no tamper-proof clock here. Android key attestation
  or a trusted time service would help, but needs infrastructure the network may not have.
- **The Kotlin core does not derive owner acknowledgements**, so it holds only the privileged
  types and status changes. The Python dashboard is where acknowledgements are shown.

## 5. Tests

- Python: `tests/test_authority.py` (12), `tests/test_membership_validity.py` (11).
- Kotlin: `AuthorityTest` (7): signed-timestamp expiry, valid member, uncertain kept,
  checkpoint anchoring and late-reference non-anchoring, backdated rejection, held tombstone,
  order independence.

Run:

```
.venv/bin/python -m pytest tests/test_authority.py tests/test_membership_validity.py
cd apps/android && ./gradlew -PcoreOnly :nexus-core-kt:test
```

## 6. Final authorization model (Phase 3 recheck)

Re-checked against the code in Phase 3. No rule was weakened, and the cryptography is unchanged.

| Question | Answer | Where |
| --- | --- | --- |
| Who may connect? | Only a device with an admin-signed, unrevoked certificate whose public key matches the one proven in the handshake. The admin also accepts join requests into a restricted session that shares nothing until approval | `NexusNode.authorize_peer`, `Node.authorize` (Kotlin) |
| Is that checked on every carrier? | Yes. Authorization runs inside the handshake, which every transport uses (TCP, in-memory links, and any future `Duplex`). `TransportTest` shows it refusing a peer over a non-socket carrier | `SecureLink.handshake` (both) |
| Who may author what? | Role permissions per event type, checked at ingest and again when the state is derived | `security/roles.py` |
| Expired certificate, event claims a time before expiry, nothing anchors it | **Uncertain.** The event is kept and shown. It never counts as corroboration, and its privileged effects are held for human review | `authority.classify` |
| Event references an admin event signed after the author's expiry | **Backdated**, and rejected | `authority.classify` |
| Uncertain owner accepts a booking | The acceptance is **held** (`OWNER_ACK` in `authority_review`), and the booking stays `awaiting_owner`. New test: `test_uncertain_owner_acceptance_does_not_confirm_a_booking` | `reducer._on_resource_updated` |
| Owner acceptance references an approval signed after the owner's expiry | Rejected as backdated, and the booking is not confirmed. New test: `test_backdated_owner_acceptance_is_rejected` | same |
| Booking approved in two partitions | `contested` on every device after the merge. Never `confirmed` until a human resolves it and the owner accepts | RESOURCE_ALLOCATION_RULES.md; drill step 8 |
| Can the phone show a booking as confirmed? | No. The Kotlin core does not derive confirmations, so the phone cannot confirm silently. Booking status is read on a laptop dashboard | KNOWN_LIMITATIONS.md |
| Unenrolled device next to a relay | Handshake refused. An event it signs by hand is not applied and not relayed | `tests/test_multihop.py::test_unenrolled_device_cannot_join_mid_chain_or_inject` |

The limits in section 4 still apply: collusion with another member, a compromised admin
device, and revocation lag during a partition.
