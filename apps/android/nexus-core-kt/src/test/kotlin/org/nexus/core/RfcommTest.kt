package org.nexus.core

import java.io.IOException
import java.io.InputStream
import java.io.OutputStream
import java.net.ServerSocket
import java.net.SocketTimeoutException
import java.util.concurrent.ConcurrentHashMap
import java.util.concurrent.CopyOnWriteArrayList
import java.util.concurrent.LinkedBlockingQueue
import java.util.concurrent.atomic.AtomicInteger
import kotlin.concurrent.thread
import kotlin.test.AfterTest
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFailsWith
import kotlin.test.assertNull
import kotlin.test.assertTrue

/**
 * Bluetooth as a carrier, with real nodes and the real handshake and sync, over in-memory pipes in place of a
 * radio. This proves the logic around the radio. It says nothing about range, speed or how a phone behaves.
 */
class RfcommTest {
    /** One direction of a link. Like a BluetoothSocket: no timeouts, a full buffer blocks the writer, close ends every wait. */
    private class Wire(private val bytesPerSecond: Int) {
        private val buf = ArrayDeque<Byte>()
        private var shut = false
        @Volatile var stalled = false
        private val lock = Object()
        fun shut() = synchronized(lock) { shut = true; lock.notifyAll() }
        val input = object : InputStream() {
            override fun read(): Int { val b = ByteArray(1); return if (read(b, 0, 1) < 0) -1 else b[0].toInt() and 0xff }
            override fun read(b: ByteArray, off: Int, len: Int): Int = synchronized(lock) {
                while (buf.isEmpty() || stalled) { if (shut) throw IOException("bt socket closed, read return: -1"); lock.wait(50) }
                val n = minOf(len, buf.size); for (i in 0 until n) b[off + i] = buf.removeFirst(); lock.notifyAll(); n
            }
        }
        val output = object : OutputStream() {
            override fun write(b: Int) = write(byteArrayOf(b.toByte()), 0, 1)
            override fun write(b: ByteArray, off: Int, len: Int) {
                if (bytesPerSecond > 0) Thread.sleep(len * 1000L / bytesPerSecond)
                synchronized(lock) {
                    for (i in 0 until len) { while (buf.size >= 16_384 || stalled) { if (shut) throw IOException("socket closed"); lock.wait(50) }
                        if (shut) throw IOException("socket closed"); buf.addLast(b[off + i]) }
                    lock.notifyAll()
                }
            }
        }
    }

    private class Plug(override val mac: String, private val rx: Wire, private val tx: Wire, private val dial: (Plug) -> Unit = {}) : BtSocket {
        @Volatile var shut = false
        override val input get() = rx.input
        override val output get() = tx.output
        override fun connect() = dial(this)
        override fun close() { shut = true; rx.shut(); tx.shut() }
    }

    /** The room the phones are in. */
    private inner class Air(private val bytesPerSecond: Int = 0) {
        val ears = ConcurrentHashMap<String, LinkedBlockingQueue<Plug>>()
        val wires = CopyOnWriteArrayList<Wire>()
        val calls = AtomicInteger()
        val calling = AtomicInteger(); val mostCallsAtOnce = AtomicInteger()
        val absent = ConcurrentHashMap.newKeySet<String>()       // paired, but its radio never answers
        val deaf = ConcurrentHashMap.newKeySet<String>()         // cannot listen at the moment

        fun phone(own: String) = object : BtRadio {
            override fun socketTo(mac: String): BtSocket {
                val there = Wire(bytesPerSecond); val back = Wire(bytesPerSecond)
                return Plug(mac, back, there) { me ->
                    calls.incrementAndGet(); mostCallsAtOnce.accumulateAndGet(calling.incrementAndGet(), ::maxOf)
                    try {
                        while (mac in absent) { if (me.shut) throw IOException("socket closed"); Thread.sleep(10) }
                        val ear = ears[mac] ?: throw IOException("out of range")
                        wires += there; wires += back
                        ear.put(Plug(own, there, back))
                    } finally { calling.decrementAndGet() }
                }
            }
            override fun listen(): BtListener {
                if (own in deaf) throw IOException("radio busy")
                val q = LinkedBlockingQueue<Plug>(); ears[own] = q
                return object : BtListener {
                    @Volatile var shut = false
                    override fun accept(): BtSocket { while (true) { if (shut) throw IOException("listener closed"); return q.poll(20, java.util.concurrent.TimeUnit.MILLISECONDS) ?: continue } }
                    override fun close() { shut = true; ears.remove(own, q) }
                }
            }
        }
    }

    private val macA = "AA:00:00:00:00:01"; private val macB = "BB:00:00:00:00:02"
    private val admin = Identity.generate()
    private val group = GroupConfig("g-bt", "Drill (SYNTHETIC)", admin.publicKeyHex, "Control room")
    private val now = System.currentTimeMillis()
    private val grants = ArrayList<Event>()
    private val nodes = ArrayList<Node>()
    private val loc = Loc(12.9776, 80.2210, 15, "gps")

    @AfterTest fun stopAll() { nodes.forEach { it.stop() } }

    private fun freePort() = ServerSocket(0).use { it.localPort }

    private fun node(name: String, enrolled: Boolean = true): Node {
        val n = Node(Identity.generate(), group, NodeConfig(name, port = freePort(), discovery = false), null)
        if (enrolled) {
            val seq = grants.size + 1L
            val (body, sig) = Envelope.build(admin, "MEMBERSHIP_GRANTED", mapOf("group_id" to group.groupId, "node_id" to n.nodeId,
                "public_key" to n.identity.publicKeyHex, "role" to "rescue_volunteer", "display_name" to name, "valid_from" to now - 86_400_000,
                "valid_until" to now + 86_400_000, "key_epoch" to 0L), authorSeq = seq, logicalClock = seq, createdAt = now)
            grants += Event(body, sig)
            assertEquals("new", n.replica.ingest(grants.last().wire(), null))   // each phone starts with its own certificate only
        }
        nodes += n
        return n
    }

    private fun Node.bluetooth(air: Air, mac: String, vararg peers: String, idleMs: Long = RfcommTransport.IDLE_MS, dialMs: Long = RfcommTransport.DIAL_MS) =
        RfcommTransport(air.phone(mac), idleMs, dialMs, relistenMs = 100).also { t -> addTransport(t); peers.forEach { addPeer(BtAddress.of(it)) } }

    private fun Node.sos(title: String) = report("stranded_people", title, "", loc, 5, 4, emptyList())
    private fun Node.titles() = graph().incidents.values.map { it.title }.toSet()
    private fun Node.link() = peers().single().link.remoteAddress

    private fun waitFor(what: String, timeoutMs: Long = 15_000, f: () -> Boolean) {
        val end = System.currentTimeMillis() + timeoutMs
        while (System.currentTimeMillis() < end) { if (runCatching(f).getOrDefault(false)) return; Thread.sleep(20) }
        throw AssertionError("timed out waiting for: $what\n" + nodes.joinToString("\n") { "${it.config.displayName}: ${it.linkErrors}" })
    }

    // ------------------------------------------------------------------ addresses
    @Test fun oneSpellingOfABluetoothAddress() {
        assertEquals("bt:$macA", BtAddress.of("aa:00:00:00:00:01"))
        assertEquals(macA, BtAddress.mac("bt:$macA"))
        for (bad in listOf("bt:aa:00:00:00:00:01", "bt:AA:00:00:00:00", "bt:AA:00:00:00:00:01:02", macA, "bt:", "BT:$macA", "bt:$macA ", "10.0.0.2:47800"))
            assertNull(BtAddress.mac(bad), bad)
        assertFailsWith<IllegalArgumentException> { BtAddress.of("not an address") }
        val bt = RfcommTransport(Air().phone(macA)); val tcp = TcpTransport(0)
        assertTrue(bt.handles("bt:$macB") && !tcp.handles("bt:$macB"))
        assertTrue(!bt.handles("192.168.43.1:47800") && tcp.handles("192.168.43.1:47800"))
    }

    // ------------------------------------------------------------------ a slow radio
    /** [reports] wait on phone A; the radio is cut [cuts] times on the way. Returns the seconds until B has them all. */
    private fun catchUp(bytesPerSecond: Int, reports: Int, cuts: Int): Double {
        val air = Air(bytesPerSecond); val a = synchronized(nodes) { node("A$bytesPerSecond") }; val b = synchronized(nodes) { node("B$bytesPerSecond") }
        a.bluetooth(air, macA, macB); b.bluetooth(air, macB)
        repeat(reports) { a.report("stranded_people", "Family $it on the terrace (SYNTHETIC)", "Water at the first floor, reachable by boat from the temple side", loc, 4, 4, emptyList()) }
        val t0 = System.nanoTime(); b.start(); a.start()
        repeat(cuts) {
            val before = b.log.count()
            waitFor("progress after cut $it at $bytesPerSecond B/s", 60_000) { b.log.count() > before + 40 }   // what came before is kept
            air.wires.forEach { w -> w.shut() }
        }
        waitFor("all $reports reports at $bytesPerSecond B/s", 150_000) { b.graph().incidents.size == reports }
        return (System.nanoTime() - t0) / 1e9
    }

    /** A full batch of 200 reports needs 18 s at 10 KB/s and 37 s at 5 KB/s; a peer that hears nothing hangs up after 12 s. */
    @Test fun waitingReportsCatchUpOverASlowRadioThatIsCutSeveralTimes() {
        val results = listOf(Triple(10_000, 400, 4), Triple(5_000, 220, 3)).map { (speed, reports, cuts) ->
            java.util.concurrent.CompletableFuture.supplyAsync { "$reports reports at $speed B/s, $cuts cuts: %.0f s".format(catchUp(speed, reports, cuts)) }
        }.map { it.get() }
        println(results)
    }

    // ------------------------------------------------------------------ two phones
    @Test fun reportsCrossOverBluetoothAlone() {
        val air = Air(); val a = node("Phone A"); val b = node("Phone B")
        a.bluetooth(air, macA, macB); b.bluetooth(air, macB)
        a.sos("Family on rooftop (SYNTHETIC)"); b.sos("Bus stuck in underpass (SYNTHETIC)")
        a.start(); b.start()
        waitFor("both reports on both phones") { a.titles().size == 2 && a.titles() == b.titles() }
        waitFor("both acknowledged") { a.log.countUnacked(a.nodeId) == 0 && b.log.countUnacked(b.nodeId) == 0 }
        assertEquals("bt:$macB", a.link()); assertEquals("bt:$macA", b.link())
        assertEquals(b.nodeId, a.peerAt("bt:$macB")); assertNull(a.dialError("bt:$macB"))
    }

    @Test fun aPhoneThatIsNotEnrolledIsRefused() {
        val air = Air(); val member = node("Phone A"); val stranger = node("Stranger", enrolled = false)
        member.bluetooth(air, macA); stranger.bluetooth(air, macB, macA)
        member.sos("Members only (SYNTHETIC)")
        member.start(); stranger.start()
        waitFor("refusal") { member.linkErrors.any { "not an enrolled member" in it } }
        Thread.sleep(3000)
        assertEquals(0, member.sessionCount())
        // The greeting carries the member's certificate (as on every carrier). Nothing else gets out.
        assertEquals(setOf("MEMBERSHIP_GRANTED"), stranger.log.events("applied").map { it.type }.toSet())
    }

    @Test fun onlyOneLinkWhenWifiAndBluetoothBothReachThePeer() {
        val air = Air(); val a = node("Phone A"); val b = node("Phone B")
        a.bluetooth(air, macA, macB); b.bluetooth(air, macB, macA)
        a.addPeer("127.0.0.1:${b.config.port}"); b.addPeer("127.0.0.1:${a.config.port}")
        a.start(); b.start()
        waitFor("a link") { a.sessionCount() == 1 && b.sessionCount() == 1 }
        // Give both carriers time to be tried from both sides, then nothing may move any more.
        waitFor("a stable single link") {
            val s = a.peers().single(); val c = air.calls.get(); Thread.sleep(6000)
            a.peers().single() === s && b.sessionCount() == 1 && air.calls.get() == c
        }
        a.sos("One copy (SYNTHETIC)")
        waitFor("report arrives") { "One copy (SYNTHETIC)" in b.titles() }
    }

    @Test fun bluetoothTakesOverWhenWifiEnds() {
        val air = Air(); val a = node("Phone A"); val b = node("Phone B"); val far = "127.0.0.1:${b.config.port}"
        a.addPeer(far); a.start(); b.start()
        waitFor("the Wi-Fi link") { a.link() == far }
        a.bluetooth(air, macA, macB); b.bluetooth(air, macB)
        waitFor("the peer is recognised over Bluetooth") { a.peerAt("bt:$macB") == b.nodeId }
        assertEquals(far, a.link(), "the first link stays")
        // Wi-Fi is gone: B's TCP side closes, and so does the open link.
        val port = b.config.port; val s = b.peers().single(); b.stopTcp(); s.link.close()
        waitFor("a link over Bluetooth") { a.link() == "bt:$macB" }
        assertFailsWith<IOException> { java.net.Socket("127.0.0.1", port) }
        b.sos("Sent after Wi-Fi ended (SYNTHETIC)")
        waitFor("report over Bluetooth") { a.titles().isNotEmpty() }
    }

    private fun Node.stopTcp() {
        @Suppress("UNCHECKED_CAST") val list = Node::class.java.getDeclaredField("transports").apply { isAccessible = true }.get(this) as List<Transport>
        removeTransport(list.first { it is TcpTransport })
    }

    // ------------------------------------------------------------------ poor links
    @Test fun aSlowLinkStillDeliversWithoutDropping() {
        val air = Air(bytesPerSecond = 20_000); val a = node("Phone A"); val b = node("Phone B")
        repeat(80) { a.sos("Report $it (SYNTHETIC)") }
        a.bluetooth(air, macA, macB, idleMs = 2000); b.bluetooth(air, macB, idleMs = 2000)
        // One batch is far longer than idleMs here, so this also shows that slow progress is not taken for silence.
        a.start(); b.start()
        waitFor("a link") { b.sessionCount() == 1 }
        waitFor("all reports", 40_000) { b.titles().size == 80 }
    }

    @Test fun aBrokenLinkIsDroppedAndComesBack() {
        val air = Air(); val a = node("Phone A"); val b = node("Phone B")
        a.bluetooth(air, macA, macB); b.bluetooth(air, macB)
        a.start(); b.start()
        waitFor("a link") { a.sessionCount() == 1 && b.sessionCount() == 1 }
        val first = a.peers().single()
        a.sos("Before (SYNTHETIC)")
        air.wires.forEach { it.shut() }
        waitFor("the old link is dropped") { first.closed }
        a.sos("While apart (SYNTHETIC)")
        waitFor("a new link brings both") { a.peers().single() !== first && b.titles().size == 2 }
    }

    /** The case BluetoothSocket has no timeout for: the link looks open, but nothing moves in either direction. */
    @Test fun aSilentLinkLeavesNoThreadBehind() {
        val air = Air(); val a = node("Phone A"); val b = node("Phone B")
        a.bluetooth(air, macA, macB, idleMs = 4500); b.bluetooth(air, macB, idleMs = 4500)
        a.start(); b.start()
        waitFor("a link") { a.sessionCount() == 1 && b.sessionCount() == 1 }
        val s = listOf(a.peers().single(), b.peers().single())
        fun left() = Thread.getAllStackTraces().keys.filter { t -> t.isAlive && Regex("nexus-(rx|tx|hb)-.*").matches(t.name) }
        waitFor("three threads on each side") { left().count { t -> s.any { t.name.endsWith(it.peerId.take(6)) } } == 6 }
        ears(air); air.wires.forEach { it.stalled = true }
        repeat(40) { a.sos("Stuck $it (SYNTHETIC)") }                    // fills the buffer, so a writer hangs as well
        waitFor("both sides give up") { s.all { it.closed } }
        waitFor("no reader, writer or heartbeat thread is left") { left().none { t -> s.any { t.name.endsWith(it.peerId.take(6)) } } }
    }

    private fun ears(air: Air) = air.ears.clear()   // nobody can link again

    // ------------------------------------------------------------------ time limits
    private fun duplex(rx: Wire, tx: Wire, idleMs: Long) = WatchdogDuplex(rx.input, tx.output, "bt:$macB", idleMs) { rx.shut(); tx.shut() }

    @Test fun theHandshakeHasATimeLimitEvenForADrip() {
        val rx = Wire(0); val d = duplex(rx, Wire(0), 60_000)
        val drip = thread { runCatching { while (true) { rx.output.write(1); Thread.sleep(50) } } }
        d.setReadTimeout(600)
        val t0 = System.nanoTime()
        val e = assertFailsWith<SocketTimeoutException> { while (true) d.input.read() }
        assertEquals("handshake not finished in time", e.message)
        assertTrue((System.nanoTime() - t0) / 1_000_000 in 400..3000)
        drip.join(2000)
    }

    @Test fun aStuckReadAndAStuckWriteEnd() {
        val read = duplex(Wire(0), Wire(0), 300)
        assertFailsWith<SocketTimeoutException> { read.input.read() }
        val write = duplex(Wire(0), Wire(0), 300)
        assertFailsWith<SocketTimeoutException> { write.output.write(ByteArray(64_000)) }
    }

    @Test fun waitingBetweenReadsIsNotSilence() {
        val rx = Wire(0); val d = duplex(rx, Wire(0), 300)
        d.setReadTimeout(5000); d.setReadTimeout(0)
        repeat(3) { Thread.sleep(400); rx.output.write(it + 1); assertEquals(it + 1, d.input.read()) }  // busy elsewhere, not stuck
        d.close()
    }

    @Test fun aPhoneThatNeverAnswersIsGivenUpAndCallsDoNotOverlap() {
        val air = Air(); air.absent += macB; air.absent += "CC:00:00:00:00:03"
        val t = RfcommTransport(air.phone(macA), dialMs = 400)
        val errors = listOf(macB, "CC:00:00:00:00:03").map { m -> LinkedBlockingQueue<Throwable>().also { q -> thread { q.put(runCatching { t.dial("bt:$m", 100) }.exceptionOrNull()!!) } } }
        errors.forEach { assertTrue(it.poll(5, java.util.concurrent.TimeUnit.SECONDS) is SocketTimeoutException) }
        assertEquals(1, air.mostCallsAtOnce.get())
    }

    // ------------------------------------------------------------------ switching
    @Test fun turningBluetoothOffClosesItsLinksAndOnBringsThemBack() {
        val air = Air(); val a = node("Phone A"); val b = node("Phone B")
        val t = a.bluetooth(air, macA, macB); b.bluetooth(air, macB)
        a.start(); b.start()
        waitFor("a link") { a.sessionCount() == 1 }
        a.removeTransport(t)
        waitFor("no link") { a.sessionCount() == 0 && b.sessionCount() == 0 }
        val calls = air.calls.get(); Thread.sleep(2500)
        assertEquals(calls, air.calls.get(), "nothing is called while it is off"); assertNull(air.ears[macA])
        a.bluetooth(air, macA, macB)
        waitFor("a link again") { a.sessionCount() == 1 && b.sessionCount() == 1 }
    }

    @Test fun listeningIsTriedAgainAfterAFailure() {
        val air = Air(); air.deaf += macA
        val a = node("Phone A"); val t = a.bluetooth(air, macA); a.start()
        waitFor("the failure is reported") { t.listenError == "radio busy" }
        air.deaf.clear()
        waitFor("listening") { t.listenError == null && air.ears[macA] != null }
    }

    @Test fun statusSaysWhatIsMissing() {
        fun of(wanted: Boolean = true, radio: Boolean = true, permitted: Boolean = true, on: Boolean = true, err: String? = null) = BtStatus.of(wanted, radio, permitted, on, err)
        assertEquals(BtStatus.NO_RADIO, of(radio = false)); assertEquals(BtStatus.OFF, of(wanted = false, permitted = false))
        assertEquals(BtStatus.NO_PERMISSION, of(permitted = false, on = false)); assertEquals(BtStatus.RADIO_OFF, of(on = false))
        assertEquals(BtStatus.FAILED, of(err = "x")); assertEquals(BtStatus.ON, of())
    }
}
