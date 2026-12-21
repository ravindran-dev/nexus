# Security audit: Phase 2

Date: 2026-12-20. Scope: `core/nexus/`, `apps/android/nexus-core-kt/`, and the gateway and
dashboard. Method: code reading, plus regression tests that fail without each fix.

## Findings and fixes

### S1. Membership certificates never expired (high), fixed

`Membership.is_valid_author()` only checked validity when given a timestamp, and both
callers (`sync/replica.py`, `graph/reducer.py`) left it out. A 30-day certificate therefore
lasted forever. The Kotlin core had no check either.

Fix: expiry is checked against the event's signed `created_at`, with 5 minutes of clock
tolerance, in Python ingest, the Python reducer, Kotlin ingest and Kotlin state. Events from
an expired author are held as pending, so a renewal that arrives later can release them.
Devices refuse to author once expired. The admin node renews certificates 7 days before
expiry (`NexusNode.renew_expiring`, checked every 10 minutes), and admins can renew by hand
with `POST /api/members/{id}/renew`. Backdating cannot be prevented offline; it is detected
as `time_anomalies` (see THREAT_MODEL.md).

Tests: `tests/test_membership_validity.py` (11 tests: valid, expired, skew bound, delayed
historical, self-authoring refused, renewal in either order, admin auto-renewal, revoked
not renewable, revocation history, backdating flagged, clock independence).

### S2. Local API usable by any web page (high), fixed

With no token (the default on loopback), the API had no check of `Host` or `Origin`:

- A page in the operator's browser could submit a cross-site form to
  `/api/vision/detect?publish=true`, which needs no CORS preflight. That made the device
  sign and broadcast an observation.
- With DNS rebinding, a page could reach every endpoint, including join approval and
  revocation, and could read the whole state.
- A cross-site WebSocket could read the live event stream.

Fix: `RequestGuard` (pure ASGI middleware, so it covers REST and WebSocket):

- Host must be loopback. With a token, this machine's IPv4 addresses and names in
  `NEXUS_API_ALLOWED_HOSTS` are also allowed.
- WebSockets and state-changing requests that carry an `Origin` must be same-origin.
- State-changing requests must be `application/json` or carry `X-Nexus-Client`. Both force a
  CORS preflight that the API never approves, so a cross-site form, including multipart
  uploads, is refused even by browsers that omit `Origin`.

CORS is not used as a boundary; the API sends no CORS headers at all.

### S3. Token handling (medium), fixed

- Tokens shorter than 16 characters are refused at startup.
- The WebSocket token moved from the URL query string, where it ends up in access logs and
  browser history, to the first message: `{"t": "auth", "token": ...}`.
- Comparison uses `hmac.compare_digest`.

Remaining: the dashboard keeps the token in `localStorage`, readable by any script on that
origin. The dashboard loads no third-party scripts, which limits this.

### S4. Accidental publication of signed observations (medium), fixed

`/api/vision/detect` defaulted `lat`/`lon` to 0.0, so `publish=true` without a location
signed an observation at 0°, 0° and replicated it permanently. Publishing now requires a
real, range-checked location. Separately, AI detections no longer count towards
`partially_corroborated` or `multi_source_corroborated`: only devices with a human or
sensor report do. Detections still add confidence and are listed as AI-only in the factors.

Tests: `tests/test_gateway_security.py` (15 tests).

### S5. Revocation semantics (reviewed, unchanged)

A revoked device is refused at session setup. This is intentional and consistent with the
threat model: events up to `max_valid_seq` remain valid and reach others through authorised
relays (tested), and nothing the device signs later is accepted from anyone. Authentication
was not weakened.

## Reliability bugs found while testing (Phase 2B and 2D)

### R1. Anti-entropy livelock after an interrupted transfer (high), fixed

Summaries listed at most 256 held seqs above the contiguous counter. If a receiver lacked
one low-priority event (for example a capability advert) but held more than 256 later ones,
the sender re-sent the same duplicates in every 200-event batch, highest priority first, and
never reached the missing event. Reproduced: a receiver stuck at 458 of 803 events for good.

Fix: summaries now also carry `ranges` (exact held runs) and `ranges_truncated`. Both keys
are additive, so older peers ignore them. Senders skip exactly what is held. For older peers
whose list was cut, the sender fills described gaps first. Implemented in Python
(`storage/store.py`) and Kotlin (`EventLog.kt`). The same change also covers gaps no peer
can fill (expired or hop-limited events), which would otherwise stall delivery behind them.

Tests: `test_interrupted_sync_resumes`, `test_truncated_summary_never_starves_a_gap`,
`test_permanent_gap_neither_stalls_nor_resends_duplicates`.

### R2. Failed write could leave a permanent sequence gap (medium), fixed

The author's sequence counter was committed before the event insert. If the insert failed
(disk full, I/O error), the seq was burned and peers waited for it forever. Reserving the
counter and inserting the event now commit as one transaction. Test:
`test_full_storage_fails_loudly_without_a_sequence_gap`.

### R3. Locally created grants did not release pending events (low), fixed

An admin approving a device locally did not re-check that device's held events. Fixed in
Python and Kotlin.

## Checked, no change needed

- Event ids are content hashes and are recomputed on ingest.
- Equivocation is detected before insert; a property test confirms no forged
  `(origin, seq)` replaces an accepted event.
- Canonical JSON forbids floats, so Python and Kotlin produce identical bytes.
- No custom cryptographic primitives: everything comes from `cryptography` (Python) or
  BouncyCastle (Kotlin).
- Dependency audit: `pip-audit` reported no known vulnerabilities on 2026-12-20.
