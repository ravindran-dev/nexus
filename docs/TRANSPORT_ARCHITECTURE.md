# Transport architecture (Phase 3)

## 1. What exists today

| Carrier / mechanism | Python node | Android app | Status |
| --- | --- | --- | --- |
| TCP over any IP network (Wi-Fi router, phone hotspot, laptop hotspot, Ethernet) | `TcpTransport` | `TcpTransport` (`Transport.kt`) | **Implemented, tested on localhost only** |
| UDP multicast beacon discovery (239.255.77.77:47700) | `UdpBeaconDiscovery` (fixed 2 s) | `Node.beaconTx/Rx` (adaptive, see BATTERY_PERFORMANCE_REPORT.md) | **Implemented** |
| mDNS / zeroconf discovery | `MdnsDiscovery` (optional dependency) | — | Implemented on Python only |
| Static peers ("host:port" typed or scanned) | `add_static_peer` | Devices screen | **Implemented** |
| In-memory links (simulation only) | `MemoryTransport` | test-only pipes (`TransportTest`) | Implemented for tests; **not a network** |
| Wi-Fi Direct (P2P groups) | — | — | **Not implemented** |
| Wi-Fi Aware (NAN) | — | — | **Not implemented** |
| Bluetooth Classic (RFCOMM), paired phones only | — | `RfcommTransport` (`Rfcomm.kt`, `Bluetooth.kt`) | **Built, not yet tested between real phones** (section 6) |
| Bluetooth Low Energy | — | — | **Not implemented** |
| Google Nearby Connections | — | — | **Not implemented** (would add a Play Services dependency) |
| LoRa | — | — | **Not implemented**, and out of scope by instruction |

Every row marked "not implemented" is absent from the code. The app does not use these
radios, and nothing in the reports should be read as saying it does.

## 2. The common abstraction

Both nodes separate **carrying bytes** from **trusting peers**:

```
 carrier (TCP, RFCOMM, test pipe)  ->  Duplex / (reader, writer)
        -> SecureLink handshake: HELLO + Ed25519 proof + X25519 -> ChaCha20-Poly1305 frames
        -> authorize(peer): enrolled? key matches certificate? revoked? blocked?
        -> SyncSession: summaries, push, pull, acks (identical for every carrier)
```

- Python: `networking/transports.py` defines `Transport` (`start(on_link)`, `connect(address)`,
  `stop()`). Every adapter returns an authenticated `SecureLink`, so sync never knows which radio
  carried the bytes.
- Kotlin (new in Phase 3): `Transport.kt` defines `Duplex` (input, output, remote,
  read timeout) and `Transport` (`handles(address)`, `dial`, `serve`, `close`).
  `SecureLink.handshake` now accepts any `Duplex`, and `Node` dials through whichever
  transport claims an address. Before this change the handshake was tied to `java.net.Socket`.
  `TcpTransport.handles` only claims `host:port` / `[ipv6]:port`, so an address belonging to
  another carrier (e.g. `bt:00:11:…`) can never be dialled as TCP.

Evidence: `TransportTest` runs the real handshake and encrypted frames over in-memory pipes
(no socket), and shows that `authorize` still refuses an unenrolled peer on that carrier. The
live Python↔Kotlin interop test passes over the refactored TCP path. No carrier is trusted:
a beacon or a carrier address only suggests where a peer might be, and only the handshake
decides.

## 3. Options for router-independent links (evaluation)

Of these, the hotspot and Bluetooth RFCOMM exist in the code. The rest is evaluation only.

| Option | Router needed? | Multi-hop by itself? | Android support | Cost to add | Notes |
| --- | --- | --- | --- | --- | --- |
| **Phone hotspot** (works today) | The hotspot phone *is* the router | No: a star around one phone | All phones | None | Works without a router. If the hotspot phone leaves, the group splits |
| **Wi-Fi Direct** | No | **No.** One group owner with clients; a device is normally in one group at a time | API 14+, quirky across vendors; needs NEARBY_WIFI_DEVICES (13+) or location | Medium: group formation in the app, then the existing `TcpTransport` runs on the P2P interface | A Wi-Fi Direct group is a single-hop star. Reports cross groups only when a device moves between groups (store-and-forward), which the sync layer already handles |
| **Wi-Fi Aware (NAN)** | No | No (data paths are point-to-point) | API 26+, hardware-dependent (many phones lack it) | Medium | Gives an IP link per pair, so `TcpTransport` could run over it |
| **Bluetooth RFCOMM** (built) | No | No | Phones with Bluetooth Classic | Done, see section 6 | Much slower than Wi-Fi; speed and range not measured by us. Meant for reports, not photos |
| **BLE GATT** | No | No | All phones | High: needs framing and MTU handling | Very low throughput; good for discovery beacons |
| **Nearby Connections** | No | No (star or cluster per session) | Play Services only | Low–medium | Adds a proprietary dependency; not on de-Googled phones |

**Order:** Bluetooth RFCOMM came first. It works without any router, needs no new trust model,
and its streams map one-to-one onto `Duplex`. Both it and Wi-Fi Direct are single-hop radios.

**Why Wi-Fi Direct comes second and is not built:**

- It carries no bytes that `TcpTransport` could not carry. What is missing is forming the group:
  finding peers, choosing the group owner, and forming a new group when the owner walks away.
  All of that is new code with states that only real phones can show.
- It asks for more: `NEARBY_WIFI_DEVICES` on Android 13 and later, precise location before that,
  and Android's location switch must be on for its peer search. Bluetooth to paired phones needs
  one permission.
- Forming a group happens at the scene. Pairing over Bluetooth is done once, before the emergency.
- A group is a star around one phone, like the hotspot that already works. Its gain is that no
  one has to switch a hotspot on, and more speed and range than Bluetooth.
- Bluetooth has to be shown working between real phones first (PHONE-TEST-30-MIN.md).
  Two untested radios would be harder to debug than one.

## 4. Multi-hop: what it means here

NEXUS multi-hop is **application-layer store-and-forward**. Each device that receives an
event stores it durably and offers it to every other peer it meets, while
`hops < hop_limit` (8 by default, 16 for membership certificates). It is not packet routing:
no device holds a route to another, and a report crosses a gap only when some device
physically carries it across (a "data mule") or when a device is in two networks at once.

- Wi-Fi Direct, hotspot or Bluetooth groups do **not** form a multi-hop mesh by themselves.
- Delivery is **never guaranteed without a path**: if no device ever connects the two
  sides, the report stays "saved" or "acknowledged" on its side. The app and dashboard say
  exactly that (MESH_NETWORK_TEST_REPORT.md, section 4).
- Duplicate suppression is by event id at every hop. Loops cannot amplify traffic, because a
  device that already holds an id neither stores nor forwards it again.

## 5. What was not changed

The protocol, frame format, handshake and the Python transport API are unchanged, also with
Bluetooth. The sync session sends the same messages as before, but limits them by bytes so that slow
links work (PROTOCOL_SPECIFICATION.md, section 7). The live interop test covers TCP.

## 6. Bluetooth between paired phones

**Status: built, not yet tested between real phones.** The logic around the radio is tested on the
JVM with real nodes over in-memory pipes (`RfcommTest`). No byte has crossed a real Bluetooth link.

| Part | Where |
| --- | --- |
| `RfcommTransport`, `WatchdogDuplex`, `BtAddress`, `BtStatus` (no Android code) | `nexus-core-kt/.../Rfcomm.kt` |
| Android's sockets, paired phones, the switch | `app/.../Bluetooth.kt` |
| Bluetooth part of the Devices screen; asks for the permission | `app/.../MainActivity.kt` (`BluetoothCard`) |

**Addresses** are `bt:` plus the MAC in capitals. `BtAddress` accepts exactly one spelling, and TCP
and Bluetooth never claim each other's addresses.

**Paired (secure) or insecure RFCOMM: paired.** NEXUS uses `listenUsingRfcommWithServiceRecord` and
`createRfcommSocketToServiceRecord` with a fixed service UUID, and calls only bonded phones.

- Trust does not depend on this. The NEXUS handshake proves the peer's key and the membership
  decides, exactly as on Wi-Fi. A paired phone that is not enrolled is refused (tested).
- It is still better than the insecure variant. The first handshake message is readable by
  whoever carries it (display name, node id, certificate); a paired link encrypts it. And a
  stranger near by cannot send bytes to our parser or hold its threads.
- It costs nothing extra here: without searching for devices, phones have to be paired anyway.
- The price: each pair of phones must be paired once by hand, in advance.

**Permissions.** Android 12 and later: `BLUETOOTH_CONNECT`, asked for only when the person taps
*Turn on Bluetooth*. Android 11 and older: `BLUETOOTH` (granted at install, `maxSdkVersion=30`).
`BLUETOOTH_SCAN` and `BLUETOOTH_ADVERTISE` are not requested, because NEXUS neither searches nor
makes the phone visible; Android's own Bluetooth settings do both while pairing. So no location
permission is involved, and `neverForLocation` has nothing to apply to. One consequence: NEXUS
cannot cancel a search that another app or the settings page is running, which slows connecting.

**No timeouts in `BluetoothSocket`.** Android offers none, but promises that `close()` ends a blocked
call. `WatchdogDuplex` uses that: one shared timer thread closes the link when the handshake is not
finished after 10 s in total, or when one read or write has been stuck for 20 s. The sync session
gives up earlier by itself: it ends 12 s after the last byte from the peer, even while a write is
stuck. Writing cannot block two living peers either, because each side goes on reading while it
writes, however small the pipe (tested with 2 KB). So the 20 s are a second safety net. A write only gets there when
less than 4 KB leave in 20 s, which is too slow for NEXUS anyway. When nothing arrives and nothing
can be sent, reader, writer and heartbeat thread all end (tested).
Connecting is cut off after 12 s and phones are called one at a time. An absent phone is called less and less often, down to about once a
minute, so a link can take up to 90 s to come back.

**One link per peer.** The first link wins, whichever carrier it uses. A second one to the same node
is refused in the handshake, and the node remembers who answered at that address, so it is not
called again while the peer is linked. When the link ends, the other carrier is tried within
seconds. A link does **not** move from Bluetooth to Wi-Fi while it works.

**When something is missing** the app says which: no Bluetooth in the phone, permission refused,
Bluetooth off, or listening failed (tried again every 5 s). Wi-Fi is not affected by any of them.

**Limits**

- Phone to phone only. The Python node has no Bluetooth, so laptops still need an IP network.
- A new phone still joins through the administrator's laptop on Wi-Fi or a hotspot. Bluetooth
  helps phones that are already approved.
- Slow links: messages get shorter on a slow link, so a long backlog arrives in pieces that are
  kept when the link breaks. Tested over in-memory pipes at 10 and 5 KB/s with several cuts
  (`RfcommTest`), not over a radio.
- Battery use, range, speed, behaviour with the screen off, and how many phones can be linked at
  once are not measured.

Sources: Android reference for
[BluetoothSocket](https://developer.android.com/reference/android/bluetooth/BluetoothSocket),
[Bluetooth permissions](https://developer.android.com/develop/connectivity/bluetooth/bt-permissions),
[Wi-Fi Direct](https://developer.android.com/develop/connectivity/wifi/wifi-direct).
