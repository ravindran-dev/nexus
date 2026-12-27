# Physical device test plan

**Status: NOT RUN.** Nothing in this document has been carried out on real hardware (re-checked in Phase 3). All
results so far come from one machine: localhost TCP, in-memory links and separate local
processes. They do not show that NEXUS works between phones, over radio, or in the field.

Run it only in an isolated setting: your own hotspot or router, a test group, synthetic
reports marked `(SYNTHETIC)`, and no real emergency data or real responders.

Recording sheet: `docs/templates/physical_test_record.csv` (one row per case per device).

## Configurations (Phase 3 lettering)

| Id | Configuration | Topology | Implemented? | Harness | Status |
| --- | --- | --- | --- | --- | --- |
| A | Android ↔ Python | 1 phone + 1 laptop on one Wi-Fi network | Yes (TCP + UDP multicast discovery, static peers) | `deliver`, `partition`, `connect-time`, `snapshot` | NOT RUN |
| B | Android ↔ Android | 2 phones, no laptop, on one hotspot (one of the phones, or a router) | Yes | `snapshot` on both before and after each step; reports made in the app | NOT RUN |
| C | 2 Android + 2 laptops | 4 devices on one Wi-Fi network, with internet | Yes | `deliver` from each laptop; `snapshot` | NOT RUN |
| D | 4 devices, no internet | Same as C; the router or hotspot has no uplink (SIM data off, WAN unplugged) | Yes | As C. Confirm no internet first | NOT RUN |
| E | Router-independent | Phones with no router or hotspot at all | Partly: Bluetooth between paired, already approved phones is built, not yet tested between real phones (TRANSPORT_ARCHITECTURE.md section 6). No Wi-Fi Direct, Wi-Fi Aware or Nearby | By hand: PHONE-TEST-30-MIN.md | NOT RUN |
| F | Multi-hop | Two networks that cannot reach each other, joined only by a device that moves between them (data mule) or sits in both | Partly: store-and-forward relaying is implemented. There is no radio-level multi-hop | `snapshot` on each side; `scripts/chennai_drill.py --physical` | NOT RUN |

The localhost demo (`python scripts/demo_scenario.py`) and the simulations are a baseline
only. Do not report them as evidence for A–F.

## Equipment

| Id | Device | Role | Notes |
| --- | --- | --- | --- |
| L1 | Laptop, Python node + dashboard | administrator / coordinator | Runs `nexus up` (creates the group, so it is admin) and the harness |
| L2 | Second laptop (C, D, F) | incident_coordinator | `nexus up --join CODE --role incident_coordinator` |
| P1 | Android phone (API 26+) | rescue_volunteer, owns a boat resource | The lowest-RAM phone available, for memory |
| P2 | Android phone | civilian_reporter | |
| P3 | Android phone (F) | authorized_responder | Moves between networks in F |
| - | Wi-Fi router, or a phone hotspot | network | For D: confirm there is no internet |

## What to record for every device and run

| Field | How |
| --- | --- |
| Hardware | Model, RAM, chipset |
| OS | Android version and security patch, or OS + Python version |
| Build | `git rev-parse HEAD`, APK SHA-256 (`sha256sum app-debug.apk`) |
| Topology | Which device is on which network; draw it |
| Connection | Wi-Fi band (2.4/5 GHz), router or hotspot model, IP address |
| Signal | RSSI in dBm (Android: Settings > Wi-Fi > network details; or `adb shell dumpsys wifi \| grep RSSI`) and distance in metres |
| Clock | Offset from laptop A in ms (`date +%s%3N` on both, or the app's device screen) |
| Delivery | Time from "saved" on the sender to "received" on each receiver; count of events per device; `nexus verify` digest |
| Recovery | After a partition: time from reconnecting until all digests match |
| Battery | Percentage at start and end, charger on/off, screen on/off |
| Temperature | `adb shell dumpsys battery \| grep temperature` (tenths of °C) at start and end |
| RAM | `adb shell dumpsys meminfo org.nexus.app \| grep TOTAL`; laptop: RSS of the node process |
| Failures | Crashes, ANRs, stuck sync, rejected events, with logs (`adb logcat --pid=$(adb shell pidof org.nexus.app)`, node stdout) |

## Pre-flight

1. Build every device from one commit. Record `git rev-parse HEAD` and the APK hash.
2. For C, D and E: turn off mobile data and confirm there is no internet (opening any
   website must fail).
3. Enrol B, C and D with join codes from A's dashboard. Confirm each device shows the
   correct role.
4. Synchronise clocks if you can, then record each offset anyway.

## Safe partition instructions

Create partitions only in ways that are easy to undo and do not affect anyone else:

- Turn Wi-Fi off on a phone, or switch it to airplane mode with Wi-Fi off.
- Use two separate hotspots or SSIDs that you control, and move devices between them.
- Walk out of range only inside a safe, private area, never near traffic or water.
- Do not jam radio signals, use deauthentication tools, or change a shared or public
  network. These are unsafe and in many places illegal.
- Note the exact time of every partition and rejoin in the recording sheet.

## Cases

In the case steps below, the letters A–D name **devices**, not configurations: A = laptop L1, B = phone P1, C = phone P2, D = phone P3 or laptop L2. The Config column uses the configuration letters above.

| # | Config | Case | Steps | Pass criteria | Status |
| --- | --- | --- | --- | --- | --- |
| P1 | C, D | Basic delivery | C reports an SOS; time until it appears on A, B and D | All receive it within 10 s; same incident id. C shows "Saved here" until a peer holds it | NOT RUN |
| P2 | C, D | Partition | Split B and C from A and D (two hotspots, or Wi-Fi off). Report on both sides for 10 minutes, then rejoin | Every event on every device within 60 s of rejoining; matching `nexus verify` digests; no duplicates in the UI | NOT RUN |
| P3 | C, D | Concurrent booking | During P2, A approves boat B for incident X, while a coordinator on the other side approves it for Y | After merge: `contested` on both, nothing shown as confirmed; resolution recorded | NOT RUN |
| P4 | C, D | Owner acceptance | B accepts its assignment | `confirmed` on all devices | NOT RUN |
| P5 | C, D | Concurrent cancel and confirm | Partition A from B; A cancels B's booking while B accepts it; rejoin | `cancel_after_owner_accept` shown until a coordinator resolves it | NOT RUN |
| P6 | C, D | App restart | Force-stop the app on C during a burst of 50 reports, then restart | No loss; C catches up | NOT RUN |
| P7 | C, D | Power-off | Power off B mid-sync, then turn it on | Store opens cleanly; catches up | NOT RUN |
| P8 | C, D | Unauthorised device | Fifth phone with the app but no enrolment | Sees no group data; its events are not accepted | NOT RUN |
| P9 | C, D | Revocation | A revokes D; D keeps reporting | D's new events are refused once peers have the revocation; earlier events stay | NOT RUN |
| P10 | C, D | Clock skew | Set C's clock 2 h behind, then 2 h ahead | Reports accepted; skew visible; no expiry misfires | NOT RUN |
| P11 | C, D | Expired membership offline | Shorten a test member's validity, keep it offline past expiry, then let it report and reconnect | Its reports are kept but marked uncertain; its privileged actions are held for review (MEMBERSHIP_SECURITY_MODEL.md) | NOT RUN |
| P12 | F | Relay across networks | C on network 1, A on network 2, D on both | C's report reaches A only through D; record the delay | NOT RUN |
| P13 | A, C | Range | Walk B away until the link drops | Record distance and RSSI at drop-out (no target set) | NOT RUN |
| P14 | D | Battery and heat | 2 h in the mesh with the screen off, then 30 min of steady reporting | Record drain per hour and temperature (no target set) | NOT RUN |
| P15 | A, C | Dashboard security | From another laptop on the network, open `http://A:8080` with and without the token | Without the token: 401 or 403; with it: works | NOT RUN |
| P16 | E | Router-independent | PHONE-TEST-30-MIN.md, part 3 (Wi-Fi off, Bluetooth between paired phones) | Reports cross without Wi-Fi; links come back after a walk | NOT RUN |
| P17 | C, D, F | Controlled Chennai drill | `python scripts/chennai_drill.py --physical` prints the 9 steps; follow them with 5 devices | Each report's state is shown honestly at each step (saved / acknowledged / relayed / delivered / unverified / confirmed); a booking is never shown confirmed before its crew accepts; all devices agree at the end | NOT RUN |
| P18 | A | App launch checklist | ANDROID_DEVICE_TEST_GUIDE.md section 4, L1–L13 | All PASS | NOT RUN |
| P19 | A, D | Memory at scale | `snapshot` after the phone holds 1k, 10k and 100k synthetic events (generate on the laptop with `deliver --count`) | Record PSS; no crash; app start time | NOT RUN |

## Recording

For each case, record the start and end time, device logs, screenshots, and PASS or FAIL
with notes. At the end, attach `nexus verify` output from every laptop node and the app's
device screen from every phone.

## Known gaps this plan does not cover

No Wi-Fi Direct or LoRa (not implemented). No testing in water or rain, with
gloves, or at disaster-scale device counts.
