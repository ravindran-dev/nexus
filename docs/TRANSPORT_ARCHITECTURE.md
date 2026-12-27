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
| Bluetooth Classic RFCOMM / BLE | — | — | **Not implemented** |
| Google Nearby Connections | — | — | **Not implemented** (would add a Play Services dependency) |
| LoRa | — | — | **Not implemented**, and out of scope by instruction |

Every row marked "not implemented" is absent from the code. The app does not use these
radios, and nothing in the reports should be read as saying it does.

## 2. The common abstraction

Both nodes separate **carrying bytes** from **trusting peers**:

```
 carrier (TCP, pipe, future RFCOMM ...)  ->  Duplex / (reader, writer)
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

## 3. Options for router-independent links (evaluation, not implementation)

| Option | Router needed? | Multi-hop by itself? | Android support | Cost to add | Notes |
| --- | --- | --- | --- | --- | --- |
| **Phone hotspot** (works today) | The hotspot phone *is* the router | No: a star around one phone | All phones | None | The only router-independent setup available now. If the hotspot phone leaves, the group splits |
| **Wi-Fi Direct** | No | **No.** One group owner with clients; a device is normally in one group at a time | API 14+, quirky across vendors; needs NEARBY_WIFI_DEVICES (13+) or location | Medium: group formation in the app, then the existing `TcpTransport` runs on the P2P interface | A Wi-Fi Direct group is a single-hop star. Reports cross groups only when a device moves between groups (store-and-forward), which the sync layer already handles |
| **Wi-Fi Aware (NAN)** | No | No (data paths are point-to-point) | API 26+, hardware-dependent (many phones lack it) | Medium | Gives an IP link per pair, so `TcpTransport` could run over it |
| **Bluetooth RFCOMM** | No | No | All phones | Medium: `BluetoothSocket` streams fit `Duplex` directly | Low throughput (~1–2 Mbit/s in practice); fine for reports, not photos |
| **BLE GATT** | No | No | All phones | High: needs framing and MTU handling | Very low throughput; good for discovery beacons |
| **Nearby Connections** | No | No (star or cluster per session) | Play Services only | Low–medium | Adds a proprietary dependency; not on de-Googled phones |

**Recommendation:** add Bluetooth RFCOMM first as a second `Transport`. It works without any
router, needs no new trust model, and its streams map one-to-one onto `Duplex`. Wi-Fi Direct
should come second, as group formation only, reusing `TcpTransport`. Both are single-hop
radios.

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

The protocol, frame format, handshake, and the Python transport API are unchanged. The Kotlin
change is internal: the wire bytes are identical, and the live interop test proves it.
