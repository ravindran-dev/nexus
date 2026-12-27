# Known limitations

NEXUS is a research prototype. It has not been field-tested, audited by a third party or
certified, and must not be relied on as the only means of emergency coordination.

## Security

- **Expiry without a trusted clock.** Offline devices share no trusted clock, so an author
  could backdate `created_at`. Since Phase 2.1, a member's event counts as valid only if
  other evidence places it before expiry: a reference from another member's event signed
  before then, or an administrator checkpoint. Events with no such evidence are kept and
  shown as **uncertain**. They are not counted as corroboration, and their privileged
  actions (approvals, cancellations, resolutions, tombstones, status changes, owner
  acceptances) are held for review. Events contradicted by evidence are rejected as
  backdated. A device that colludes with another member, or a compromised administrator,
  can still get backdated events accepted. Full model: MEMBERSHIP_SECURITY_MODEL.md.
- **Honest devices that were offline at expiry** are also marked uncertain until a
  coordinator reviews their held actions. This is deliberate: a false "valid" is worse
  than a review.
- **Revocation lag.** A device enforces a revocation only once it has received it. During
  a partition, revoked devices can still reach peers who have not heard yet.
- **Single administrator key.** No quorum, no key escrow and no admin rotation flow. Losing
  the admin device means no new members and no renewals. Members' certificates then expire
  after at most 30 days, and their new reports are held as pending.
- **Handshake not formally analysed.** It is a conventional SIGMA-style design on vetted
  primitives, but a reviewed Noise XX implementation should replace it.
- **Keys at rest.** Python keys are PKCS8 files, encrypted only with
  `NEXUS_KEY_PASSPHRASE`. The Android app does not use the hardware-backed keystore.
- **Dashboard token in `localStorage`.** Mitigated by serving no third-party script, but
  not ideal. Without a token the API answers on loopback only.
- **No metadata privacy.** Peers learn node ids, timing and volume.
- **Expired devices can still open sessions**, so they can receive their renewal. They
  cannot author accepted events while expired.

## Networking and scale

- **Hop limit 8** for ordinary events (16 for membership). In a line of more than 9
  devices, reports do not reach the far end until devices move. This is tested in
  `test_distributed_faults.py::test_hop_limit_bounds_relay_in_a_16_node_chain`.
- **Transport:** Wi-Fi LAN or phone hotspot (TCP plus UDP multicast discovery). Bluetooth between
  paired phones is **built, not yet tested between real phones**, so do not count on it. No
  Wi-Fi Direct, Wi-Fi Aware, Nearby Connections or LoRa (TRANSPORT_ARCHITECTURE.md).
- **Bluetooth limits, known from the design:** phones only (laptops need Wi-Fi or a hotspot); each
  pair of phones must be paired by hand beforehand; a new phone still joins through the laptop's
  network; a link stays on Bluetooth even when Wi-Fi comes back, until it drops.
- **Slow links:** 450 waiting reports need about 45 s at 10 KB/s and 90 s at 5 KB/s, in tests over
  a slowed local connection, not over a radio. When the device with the backlog still runs the
  version before the byte limit (28 December 2026), it takes about 80 s and 5 minutes. Two such
  devices got nothing across in 100 s at 10 KB/s (PROTOCOL_SPECIFICATION.md, section 7).
- **"Not confirmed yet" does not mean "not arrived":** the phone counts its own entries that no
  other device has acknowledged. When a link breaks after a report arrived but before the
  acknowledgement came back, the report stays in that count until some other
  device acknowledges it too, which may never happen, although it was delivered.
- **Leaving a group and joining it again can lose reports.** The phone keeps its device key but
  deletes its entries, so it can give a new report a number it has used before. The new
  report is then not delivered to devices that hold the old report under that number, and the phone
  shows no error. Until this is
  fixed, do not use *Leave group* to join the same group again on that phone. Join as a new device instead: uninstall
  NEXUS, install it again and let the administrator approve it. That makes a new key, whose reports are
  accepted (checked with the protocol core on the JVM, not on a phone). Reports that had not reached any other device are
  lost in both cases.
- **Multi-hop is store-and-forward, not routing.** A report crosses between two networks only
  if a device moves between them or is in both. Nothing guarantees delivery without such a
  path, and the author's device knows only what its direct peers acknowledge.
- **Full-replication gossip.** Every device stores every event. Measured on 4 nodes in one
  process on one machine: 10 000 events converge in 50 s and 100 000 in 653 s, with no
  redundant transfers and every event delivered (MOBILE_MEMORY_REPORT.md).
- **Derived state is rebuilt from the whole log** after each change. Since Phase 3 the
  rebuild is streamed (peak 424 MB per Python node at 100k, was 1,141 MB), but it is still
  O(N) CPU: about 4 s at 100 000 events. The Android fold needs about 0.9 KB of heap per incident
  (88 MB at 100k on the JVM). An incremental fold is not implemented.
- **Heartbeat every ~3 s per link** on every device, including phones in the background.
  Peers drop a link after 12 s of silence, so this cannot be slowed on one side only
  (BATTERY_PERFORMANCE_REPORT.md).
- **Per-event fsync.** Each event is committed with `synchronous=FULL` before it is
  offered to peers. This is the main cost at high rates, and it is kept on purpose.
- **Rate limit sets the floor.** Each peer link accepts 200 events/s by default (burst
  600). Draining a 10 000-event backlog over one link therefore takes at least 50 s.
- **Pending cap of 20 000 events.** Under a flood of events from unknown authors, later
  legitimate pending events can be refused (`pending_full`) until membership arrives.

## Data and state

- **No schema versioning** (`PRAGMA user_version`). A future schema change needs a
  migration step that does not exist yet. Today's schema is created idempotently, and an
  interrupted creation is safe (tested).
- **No pruning or compaction.** Tombstones hide items; they do not delete bytes.
- **Kotlin parity gap.** Ported to Kotlin and compiled on the JVM: sync flow control,
  summary ranges, expiry and the authority classification (valid, uncertain, backdated).
  The authority rules have their own Kotlin unit tests; flow control is covered only by
  the interop tests against a Python node.
  Still Python-only: assignment `confirmation` and owner acknowledgement, the newer
  conflict kinds, `time_anomalies` and `state_digest`. The Android app shows raw
  assignment state and never shows a booking as confirmed; use a laptop dashboard for
  booking status. The app builds, passes lint and passes 5 workflow tests under Robolectric,
  but **has never been run on a phone or emulator** (ANDROID_DEVICE_TEST_GUIDE.md).
- **Android start-up replays the whole journal** (3.5 s for 100 000 events on a laptop JVM;
  likely slower on a phone). There is no persisted index.
- **Boats may cross "blocked" segments** in routing. This assumes "blocked" usually means
  water and needs confirming with field responders.
- **AI detections** (vision model) add confidence but never verify an incident. The model
  was evaluated only on synthetic data.
- **Duplicate suggestions are evidence scores, not probabilities.** Measured calibration
  error (ECE 0.08 on the synthetic test split) is too high to call them probabilities.
- **Same place, same time, different incidents** (two families in one building) cannot be
  told apart from location and time alone. They are suggested as possible duplicates, and
  a person must decide. NEXUS never merges automatically.
- **Duplicate detection was tuned on synthetic data** (benchmarks/dedup_eval.py). Real
  reports, including mixed Tamil and English text, may behave differently. Text similarity
  is not used for matching at all.

## Product and legal

- **Licenses.** The code is MIT (`LICENSE`). The bundled Velachery road data is from
  OpenStreetMap contributors under the ODbL 1.0. MicroDet weights (GPL-3.0) are not bundled.
- Not tested on physical devices; see PHYSICAL_DEVICE_TEST_PLAN.md, status NOT RUN for
  every configuration A–F. A short first test is PHONE-TEST-30-MIN.md, also NOT RUN. Battery drain, radio range, Doze and vendor battery managers are
  all unmeasured.
- No accessibility audit of the Android app. The dashboard has keyboard navigation,
  labelled map markers and contrast-checked colours, but was not tested with a screen
  reader or by users with disabilities.
- Some dashboard screenshots (devices, resources, security, sync, join) still show the
  Phase 2 layout; the map, incidents, coordination and detail views are current.
- **Delivery states are local knowledge.** "Received by responder" means a responder
  device's acknowledgement has arrived here. A report can have reached a responder
  without this device knowing yet.
- No integrations with external systems (Twilio, Jira, LoRa and similar are out of scope).
