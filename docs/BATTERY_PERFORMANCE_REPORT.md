# Battery and energy report (Phase 3)

**Battery drain has not been measured.** It needs real phones on battery, a fixed screen
state and hours of running. None of that was available. This report lists what the app does
that costs energy, what Phase 3 changed, and how to measure it.

## 1. Energy sources in the app, after Phase 3

| Activity | Before Phase 3 | After Phase 3 | Notes |
| --- | --- | --- | --- |
| Discovery beacon (UDP multicast send) | Every 2 s, always | **Adaptive** (`Pacing`): 2 s when no peer is connected or within 60 s of a topology change; then 15 s in the foreground and 30 s in the background; 5 s when alone in the background | `MobileEfficiencyTest` covers the schedule |
| Beacon receive | 3 s socket timeout loop | 10 s timeout (fewer wakeups of the receive thread) | Receiving still needs the Wi-Fi multicast lock (see 3) |
| Redial loop | Every 500 ms | Every 1,000 ms; per-address exponential backoff up to 15 s with jitter (unchanged) | |
| UI refresh | Every 3 s, even with the screen off | Every 3 s **only while an activity is visible** (`Engine.setVisible`) | State changes still trigger an immediate refresh |
| Sync heartbeat per link | 3 s ± 20% | **Unchanged** | Peers drop a link after 12 s of silence (Python and Kotlin). Slowing it on the phone alone would break links with unchanged peers. A negotiated interval is a protocol change, left for a versioned update |
| Writes | Own events fsync'd, received events flushed | Unchanged | Durability is kept on purpose |
| Clock reservation | Full log scan per own event | O(1) (tracked max Lamport clock) | CPU per report no longer grows with the log |
| "Not sent yet" counter | Copied and sorted the log every refresh | Counts the author's own index only | |
| Body reads | Whole log parsed in memory | Bodies read from disk only when sent or folded | Less memory pressure means less GC work |
| AI inference | None on the phone | None | The optional vision detector runs only on laptops |

## 2. Android background limits that matter

| Limit | Effect on NEXUS | What the app does |
| --- | --- | --- |
| Background execution limits (8.0+) | A background app cannot keep sockets alive | Runs a **foreground service** (`NodeService`, type `connectedDevice`) with a persistent notification |
| Foreground service start restrictions (12+) | The service cannot be started from the background | Started while the activity is visible. A refused start is caught and shown as a warning, and retried when the app returns to the foreground (`Engine.startService`) |
| FGS type permissions (14+) | `connectedDevice` needs a matching permission | `FOREGROUND_SERVICE_CONNECTED_DEVICE` and `CHANGE_WIFI_MULTICAST_STATE` declared |
| Doze and App Standby | Network and timers may be deferred when the screen is off and the phone is still | **Untested.** Whether the foreground service keeps its sockets through Doze on each vendor's Android must be measured (case P14) |
| Vendor battery managers (Samsung, Xiaomi, Oppo, Vivo …) | May kill foreground services or restrict Wi-Fi in the background | **Untested.** Operators may need to exempt the app from battery optimisation on test phones. Record it if so |
| Wi-Fi multicast filtering | Phones drop multicast unless a `MulticastLock` is held, and holding it costs power | The lock is held while the service runs. Static peers work without it |

## 3. What still costs energy, ranked (expected, not measured)

1. **Holding Wi-Fi awake** for the foreground service and the multicast lock. This is the
   main cost of being reachable at all.
2. Heartbeats: one small encrypted frame per link every ~3 s.
3. Beacons: now one every 15–30 s once the mesh is stable.
4. Bursts of sync after a partition heals (bounded batches, rate-limited per peer).

## 4. How to measure (case P14)

```
python scripts/device_harness.py snapshot --config D --notes "start, screen off, unplugged"
# ... 2 h idle in the mesh, screen off ...
python scripts/device_harness.py snapshot --config D --notes "after 2 h idle"
# ... 30 min with one synthetic report per minute ...
python scripts/device_harness.py snapshot --config D --notes "after 30 min reporting"
```

Each snapshot records the battery level, temperature, voltage, charger state, PSS memory, the event count and
the clock offset per phone. For a finer view: `adb shell dumpsys batterystats --reset`
before the run, then `adb bugreport` afterwards for Battery Historian. Compare against the
same phone with NEXUS stopped, over the same period. No target is set before the first
measurement.
