package org.nexus.core

import java.io.File
import java.net.DatagramPacket
import java.net.InetAddress
import java.net.InetSocketAddress
import java.net.MulticastSocket
import java.net.NetworkInterface
import java.util.concurrent.ConcurrentHashMap
import java.util.concurrent.CopyOnWriteArrayList
import java.util.concurrent.Executors

data class NodeConfig(val displayName: String, val platform: String = "android", val requestedRole: String = "rescue_volunteer",
                      val port: Int = 47800, val discovery: Boolean = true)

/**
 * A full NEXUS node: durable log, ingest, encrypted links over any [Transport], anti-entropy sync, LAN discovery.
 * Wire-compatible with the Python node, so phones mesh with laptops and with each other.
 */
class Node(val identity: Identity, val group: GroupConfig, val config: NodeConfig, dataDir: File?, staticPeers: List<String> = emptyList()) {
    val log = EventLog(dataDir?.let { File(it, "events.jsonl") })
    val replica = Replica(log, identity, group)
    val nodeId get() = identity.nodeId
    private val sessions = ConcurrentHashMap<String, Session>()
    private val known = ConcurrentHashMap<String, String>()          // address -> node id (or "" when unknown)
    private val nextTry = ConcurrentHashMap<String, Long>()
    private val backoff = ConcurrentHashMap<String, Long>()
    private val dialing = ConcurrentHashMap.newKeySet<String>()
    private val blocked = ConcurrentHashMap<String, Long>()
    private val pool = Executors.newCachedThreadPool { r -> Thread(r, "nexus-io").apply { isDaemon = true } }
    private val listeners = CopyOnWriteArrayList<() -> Unit>()
    @Volatile var joinState: String = if (replica.role == null) "pending" else "approved"; private set
    @Volatile private var running = false
    @Volatile private var foreground = true
    @Volatile private var startedAt = 0L
    @Volatile private var lastTopologyChange = 0L
    /** Carriers this node listens and dials on: TCP always, others while switched on (docs/TRANSPORT_ARCHITECTURE.md). */
    private val transports = CopyOnWriteArrayList<Transport>(listOf(TcpTransport(config.port)))
    private val dialErrors = ConcurrentHashMap<String, String>()     // address -> why the last attempt failed
    private var mcast: MulticastSocket? = null
    @Volatile var lastError: String? = null; private set
    @Volatile private var graphCache: GraphState? = null
    private val version = java.util.concurrent.atomic.AtomicLong()
    /** Recent link failures (time, address/peer, reason) for the Devices screen and diagnostics. */
    val linkErrors = java.util.concurrent.ConcurrentLinkedDeque<String>()
    private fun noteError(where: String, why: String?) {
        lastError = "$where: $why"
        linkErrors.addFirst("${System.currentTimeMillis() % 100000} $where: $why"); while (linkErrors.size > 20) linkErrors.pollLast()
    }

    init {
        staticPeers.forEach { known[it] = "" }
        replica.listeners += { e, _ ->
            version.incrementAndGet(); graphCache = null
            // A new or changed membership can make a previously refused peer valid: redial at once.
            if (e.type.startsWith("MEMBERSHIP")) { nextTry.clear(); backoff.clear() }
            sessions.values.forEach { s -> s.push(e) }; changed()
        }
    }

    // ------------------------------------------------------------------ lifecycle
    fun start() {
        if (running) return
        running = true
        startedAt = System.currentTimeMillis(); lastTopologyChange = startedAt
        transports.forEach { t -> pool.execute { serve(t) } }
        pool.execute { dialLoop() }
        if (config.discovery) { pool.execute { beaconRx() }; pool.execute { beaconTx() } }
    }

    fun stop() {
        running = false
        sessions.values.forEach { it.close("node stopping") }
        transports.forEach { runCatching { it.close() } }; runCatching { mcast?.close() }
        pool.shutdownNow()
    }

    /** Starts using another carrier, for example Bluetooth when the person turns it on. */
    fun addTransport(t: Transport) { transports += t; if (running) pool.execute { serve(t) } }

    /** Stops using a carrier: its links are closed and its addresses forgotten. Other carriers go on. */
    fun removeTransport(t: Transport) {
        transports -= t
        t.close()
        for (a in known.keys.filter(t::handles)) { known.remove(a); nextTry.remove(a); backoff.remove(a); dialErrors.remove(a) }
    }

    private fun carrierOf(address: String) = transports.firstOrNull { it.handles(address) }

    fun onChange(f: () -> Unit) { listeners += f }
    fun changed() { listeners.forEach { runCatching { it() } } }
    fun setJoinState(s: String) { joinState = s; changed() }
    /** The app is on screen (true) or in the background (false): only changes discovery pacing. */
    fun setForeground(v: Boolean) { foreground = v; if (v) lastTopologyChange = System.currentTimeMillis() }
    fun sessionCount() = sessions.size
    fun peers(): List<Session> = sessions.values.sortedBy { it.started }
    fun block(peer: String, ms: Long) { blocked[peer] = System.currentTimeMillis() + ms }
    /** State fold, cached until the next event. A fold that raced with a new event is returned but not cached. */
    fun graph(): GraphState {
        graphCache?.let { return it }
        val v = version.get()
        val g = GraphState.build(group, log.events("applied"))
        if (version.get() == v) graphCache = g
        return g
    }

    fun ownCert(): Map<String, Any?>? = log.events("applied", setOf("MEMBERSHIP_GRANTED")).lastOrNull { it.payload["node_id"] == nodeId }?.wire()

    fun addPeer(address: String) { known.putIfAbsent(address.trim(), ""); nextTry.remove(address.trim()); backoff.remove(address.trim()) }
    /** Node id last seen at [address], or null while nobody has answered there. */
    fun peerAt(address: String): String? = known[address]?.ifEmpty { null }
    fun dialError(address: String): String? = dialErrors[address]

    fun sessionClosed(s: Session, reason: String) {
        sessions.remove(s.peerId, s)
        lastTopologyChange = System.currentTimeMillis()
        noteError(s.peerId.take(8), "closed: $reason")
        // The same peer may still be near on another carrier (Wi-Fi gone, Bluetooth in reach): try that one soon.
        val was = carrierOf(s.link.remoteAddress)
        for ((a, id) in known) if (id == s.peerId && carrierOf(a) !== was) { backoff.remove(a); nextTry[a] = lastTopologyChange + (2000 * Math.random()).toLong() }
        changed()
    }

    // ------------------------------------------------------------------ authorization
    private fun authorize(p: PeerInfo): String? {
        if ((blocked[p.nodeId] ?: 0) > System.currentTimeMillis()) return "blocked"
        if (sessions.containsKey(p.nodeId)) return "already connected"
        val m = replica.membership
        if (p.cert != null && m.publicKey(p.nodeId) == null) replica.ingest(p.cert, p.nodeId) // admin-signed cert carried in HELLO
        val pub = replica.membership.publicKey(p.nodeId) ?: return "not an enrolled member of this group"
        if (pub != p.publicKey) return "public key does not match enrolled certificate"
        if (p.nodeId in replica.membership.revoked) return "membership revoked"
        return null
    }

    private fun caps() = mapOf("name" to config.displayName, "platform" to config.platform, "v" to "android-1.0")

    private fun attach(carrier: Duplex, initiator: Boolean, address: String?) {
        val link = try {
            SecureLink.handshake(carrier, identity, group.groupId, initiator, ownCert(), caps()) { p ->
                // The key is proven here. Remember who answers at this address even when the link is refused as
                // "already connected": then a peer linked over Wi-Fi is not called over Bluetooth again and again.
                address?.let { known.replace(it, p.nodeId) }
                authorize(p)
            }
        } catch (e: Exception) { runCatching { carrier.close() }; noteError(address ?: "inbound ${carrier.remote}", e.message); throw e }
        val s = Session(this, link, address)
        if (sessions.putIfAbsent(s.peerId, s) != null) { noteError(s.peerId.take(8), "duplicate link dropped"); link.close(); return }
        lastTopologyChange = System.currentTimeMillis()
        noteError(s.peerId.take(8), "linked (${if (initiator) "out" else "in"})")
        address?.let { known[it] = s.peerId; backoff.remove(it); dialErrors.remove(it) } // inbound ports are ephemeral: never redial them
        s.start()
        changed()
    }

    private fun serve(t: Transport) {
        try { t.serve { carrier -> pool.execute { runCatching { attach(carrier, initiator = false, address = null) } } } }
        catch (e: Exception) { if (running) noteError("${t.name} listen", e.message) }
    }

    fun connect(address: String): Boolean {
        if (!dialing.add(address)) return false
        try {
            val t = carrierOf(address) ?: throw IllegalArgumentException("no transport for $address")
            attach(t.dial(address, 4000), initiator = true, address = address)
            return true
        } catch (e: Exception) {
            noteError(address, e.message)
            if (sessions[peerAt(address) ?: ""] == null) dialErrors[address] = e.message ?: e.javaClass.simpleName   // refused because already linked is no failure
            return false
        } finally { dialing.remove(address) }
    }

    /** Reconnect to every known address with exponential backoff + jitter. */
    private fun dialLoop() {
        while (running) {
            try { Thread.sleep(1000) } catch (e: InterruptedException) { return }
            val now = System.currentTimeMillis()
            val connectedIds = sessions.keys
            for ((addr, pid) in known) {
                if (pid.isNotEmpty() && (pid in connectedIds || (blocked[pid] ?: 0) > now)) continue
                if (now < (nextTry[addr] ?: 0)) continue
                val t = carrierOf(addr) ?: continue
                val b = backoff[addr] ?: 1000L
                nextTry[addr] = now + (b * (0.7 + 0.6 * Math.random())).toLong()
                backoff[addr] = minOf(t.maxBackoffMs, b * 2)
                pool.execute { connect(addr) }
            }
        }
    }

    // ------------------------------------------------------------------ discovery
    private fun beaconTx() {
        val msg = Json.canonical(mapOf("g" to group.groupId, "n" to nodeId, "p" to config.port.toLong())).toByteArray()
        val grp = InetAddress.getByName(MCAST_GRP)
        MulticastSocket().use { s ->
            s.timeToLive = 2
            while (running) {
                for (ni in lanInterfaces()) runCatching { s.networkInterface = ni; s.send(DatagramPacket(msg, msg.size, grp, MCAST_PORT)) }
                val wait = Pacing.beaconIntervalMs(sessions.size, System.currentTimeMillis() - lastTopologyChange, foreground)
                runCatching { Thread.sleep(wait) }.onFailure { return }
            }
        }
    }

    private fun beaconRx() {
        val s = MulticastSocket(MCAST_PORT).apply { reuseAddress = true; soTimeout = 10_000 }
        mcast = s
        val grp = InetSocketAddress(InetAddress.getByName(MCAST_GRP), MCAST_PORT)
        val joined = HashSet<String>()
        val buf = ByteArray(1500)
        while (running) {
            for (ni in lanInterfaces()) if (joined.add(ni.name)) runCatching { s.joinGroup(grp, ni) }.onFailure { joined.remove(ni.name) }
            val pkt = DatagramPacket(buf, buf.size)
            try { s.receive(pkt) } catch (e: Exception) { if (running) continue else return }
            runCatching {
                val b = Json.parse(String(pkt.data, 0, pkt.length, Charsets.UTF_8)) as Map<*, *>
                val n = b["n"] as String; val p = b["p"] as Long
                if (b["g"] == group.groupId && n != nodeId && p in 1..65535) {
                    val addr = "${pkt.address.hostAddress}:$p"
                    if (known.put(addr, n) == null) nextTry.remove(addr)
                }
            }
        }
    }

    // ------------------------------------------------------------------ authoring helpers
    fun create(type: String, payload: Map<String, Any?>, priority: Long = 1, refs: List<String> = emptyList()) = replica.create(type, payload, priority, refs)

    fun report(category: String, title: String, description: String, loc: Loc, severity: Int, people: Int?, needs: List<Need>) =
        create("INCIDENT_CREATED", Payloads.incident(category, title, description, loc, severity, people, needs), if (severity >= 5) 3 else 2)

    fun observe(incident: Incident, text: String, stance: String) =
        create("INCIDENT_OBSERVATION", Payloads.observation(incident.id, incident.category, text, incident.loc.copy(accuracyM = 50, source = "manual"), incident.sev, stance), 2)

    fun setIncidentStatus(id: String, status: String) =
        create("INCIDENT_UPDATED", Payloads.incidentUpdate(id, status), 2, graph().incidents[id]?.status?.heads?.keys?.sorted().orEmpty())

    fun reportRoad(segmentId: String, status: String) =
        create("ROAD_STATUS", Payloads.road(segmentId, status), 2, graph().roads[segmentId]?.status?.heads?.keys?.sorted().orEmpty())

    fun addResource(type: String, name: String, capacity: Int, loc: Loc): Event {
        val slug = name.lowercase().replace(Regex("[^a-z0-9]+"), "-").trim('-').take(24).ifEmpty { type }
        return create("RESOURCE_ADVERTISEMENT", Payloads.resource("$slug-${java.lang.Long.toString(System.currentTimeMillis(), 36).takeLast(4)}", type, name, capacity, loc), 2)
    }

    fun setResourceAvailable(id: String, available: Boolean) =
        create("RESOURCE_UPDATED", Payloads.resourceUpdate(id, available), 2, graph().resources[id]?.available?.heads?.keys?.sorted().orEmpty())

    /** Delivery state of an own event: waiting to send, or acknowledged by N devices. */
    fun deliveredTo(e: Event): Int = log.ackedBy(e.id).size

    fun nameOf(id: String): String = if (id == nodeId) "this device" else replica.membership.nameOf(id) ?: sessions[id]?.peerName ?: id.take(8)

    companion object {
        const val MCAST_GRP = "239.255.77.77"
        const val MCAST_PORT = 47700
        fun lanInterfaces(): List<NetworkInterface> = runCatching {
            NetworkInterface.getNetworkInterfaces().toList().filter { ni ->
                ni.isUp && !ni.isLoopback && ni.supportsMulticast() && ni.inetAddresses.toList().any { it is java.net.Inet4Address } &&
                    listOf("docker", "veth", "br-", "virbr", "tun", "tailscale", "rmnet", "dummy").none { ni.name.startsWith(it) }
            }
        }.getOrDefault(emptyList())
    }
}

/**
 * Discovery pacing. A beacon every 2 s is right while devices are arriving, but wasteful once
 * the mesh is stable: each send wakes the radio. Beacons stay fast for a minute after any
 * change (start, link up or down, app opened) and while no peer is connected, then slow down.
 * Sync itself is not paced: events still flow immediately over open links.
 */
object Pacing {
    const val FAST_MS = 2_000L
    const val STABLE_MS = 15_000L
    const val BACKGROUND_STABLE_MS = 30_000L
    const val SETTLE_MS = 60_000L
    fun beaconIntervalMs(connected: Int, msSinceChange: Long, foreground: Boolean): Long = when {
        connected == 0 -> if (foreground) FAST_MS else 5_000L     // looking for anyone: stay discoverable
        msSinceChange < SETTLE_MS -> FAST_MS                       // topology just changed
        foreground -> STABLE_MS
        else -> BACKGROUND_STABLE_MS
    }
}
