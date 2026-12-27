package org.nexus.core

import java.io.IOException
import java.io.InputStream
import java.io.OutputStream
import java.util.concurrent.CompletableFuture
import java.util.concurrent.CopyOnWriteArrayList
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicInteger
import kotlin.test.AfterTest
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertTrue

/** How one session behaves when the peer is gone, silent or hostile, over in-memory pipes. */
class SessionTest {
    /** One direction of a link: a full pipe blocks the writer, [end] ends every wait. */
    private class Pipe(private val capacity: Int, private val bytesPerSecond: Int = 0) {
        private val buf = java.util.ArrayDeque<ByteArray>()
        private var held = 0
        private var at = 0
        private var ended = false
        private val lock = Object()
        fun end() = synchronized(lock) { ended = true; lock.notifyAll() }
        val input = object : InputStream() {
            override fun read(): Int { val b = ByteArray(1); return if (read(b, 0, 1) < 0) -1 else b[0].toInt() and 0xff }
            override fun read(b: ByteArray, off: Int, len: Int): Int = synchronized(lock) {
                while (buf.isEmpty()) { if (ended) return -1; lock.wait() }
                val first = buf.first; val n = minOf(len, first.size - at)
                System.arraycopy(first, at, b, off, n); at += n; held -= n
                if (at == first.size) { buf.removeFirst(); at = 0 }
                lock.notifyAll(); n
            }
        }
        val output = object : OutputStream() {
            override fun write(b: Int) = write(byteArrayOf(b.toByte()), 0, 1)
            override fun write(b: ByteArray, off: Int, len: Int): Unit = synchronized(lock) {
                var i = off
                while (i < off + len) {
                    while (held >= capacity && !ended) lock.wait()
                    if (ended) throw IOException("pipe closed")
                    val n = minOf(capacity - held, off + len - i)
                    if (bytesPerSecond > 0) Thread.sleep(n * 1000L / bytesPerSecond)
                    buf.addLast(b.copyOfRange(i, i + n)); held += n; i += n; lock.notifyAll()
                }
            }
        }
    }

    private class End(private val rx: Pipe, private val tx: Pipe) : Duplex {
        override val input get() = rx.input
        override val output get() = tx.output
        override val remote = "pipe"
        override fun setReadTimeout(ms: Int) {}
        override fun close() { rx.end(); tx.end() }
    }

    private val admin = Identity.generate()
    private val group = GroupConfig("g-session", "Drill (SYNTHETIC)", admin.publicKeyHex, "Control room")
    private val sessions = ArrayList<Session>()

    @AfterTest fun closeAll() = sessions.forEach { s -> runCatching { CompletableFuture.runAsync { s.close("test over") }.get(5, TimeUnit.SECONDS) } }

    private fun node(who: Identity = Identity.generate()) = Node(who, group, NodeConfig("Phone", discovery = false), null)

    /** Two ends of one secure link, and the pipe that carries bytes to the first. */
    private fun link(a: Identity, b: Identity, capacity: Int = 1 shl 16, bytesPerSecond: Int = 0): Triple<SecureLink, SecureLink, Pipe> {
        val toA = Pipe(capacity, bytesPerSecond); val toB = Pipe(capacity, bytesPerSecond)
        val other = CompletableFuture.supplyAsync { SecureLink.handshake(End(toB, toA), b, group.groupId, false, null, emptyMap<String, Any?>()) { null } }
        val la = SecureLink.handshake(End(toA, toB), a, group.groupId, true, null, emptyMap<String, Any?>()) { null }
        return Triple(la, other.get(), toA)
    }

    private fun waitFor(what: String, timeoutMs: Long = 10_000, f: () -> Boolean) {
        val end = System.currentTimeMillis() + timeoutMs
        while (System.currentTimeMillis() < end) { if (f()) return; Thread.sleep(10) }
        throw AssertionError("timed out waiting for: $what")
    }

    /** On Android an exception that leaves a thread ends the app; the node must also hear about every lost link. */
    @Test fun aPeerThatHangsUpWhileTheSessionStartsIsForgotten() {
        val node = node(); val peer = Identity.generate(); val rounds = 1500
        val ended = AtomicInteger(); val escaped = CopyOnWriteArrayList<Throwable>()
        node.onChange { ended.incrementAndGet() }
        val before = Thread.getDefaultUncaughtExceptionHandler()
        Thread.setDefaultUncaughtExceptionHandler { _, e -> escaped += e }
        try {
            repeat(rounds) {
                val (mine, _, toMe) = link(node.identity, peer)
                toMe.end()                                  // the peer is gone, but writing to it still works
                Session(node, mine, null).start()
            }
            runCatching { waitFor("the end of every session") { ended.get() == rounds } }
        } finally { Thread.setDefaultUncaughtExceptionHandler(before) }
        assertEquals(emptyList(), escaped.map { it.toString() }.distinct(), "exceptions that left a session thread")
        assertEquals(rounds, ended.get(), "sessions reported as ended, once each")
    }

    /** Every second number is missing, so the summary lists each report: [reports] make it about 14 bytes longer each. */
    private fun Node.withALongSummary(reports: Int) = apply {
        for (k in 1..reports) {
            val (body, sig) = Envelope.build(admin, "INCIDENT_CREATED", Payloads.incident("flooding", "Report $k (SYNTHETIC)", "", Loc(12.97, 80.22, 15, "gps"), 3, null, emptyList()),
                authorSeq = 2L * k, logicalClock = 2L * k, createdAt = System.currentTimeMillis())
            assertEquals("new", replica.ingest(Event(body, sig).wire(), null))
        }
    }

    /** Both sides greet with a summary that does not fit into the pipe. If both wrote before reading, both would wait for ever. */
    @Test fun twoPeersWithSummariesLargerThanThePipeStillSync() {
        val a = node().withALongSummary(400); val b = node().withALongSummary(400)
        val (la, lb, _) = link(a.identity, b.identity, capacity = 2048)
        val sa = Session(a, la, null).also { sessions += it }; val sb = Session(b, lb, null).also { sessions += it }
        val starting = listOf(sa, sb).map { CompletableFuture.runAsync { it.start() } }
        waitFor("both summaries") { sa.peerSummary != null && sb.peerSummary != null }
        starting.forEach { it.get() }
    }

    /** Writing to it blocks for ever. That must not keep the session from noticing the silence, or from ending. */
    @Test fun aPeerThatNeitherReadsNorSpeaksIsDropped() {
        val node = node().withALongSummary(400)
        val (mine, _, _) = link(node.identity, Identity.generate(), capacity = 2048)
        val s = Session(node, mine, null).also { sessions += it }
        CompletableFuture.runAsync { s.start() }
        waitFor("the end of the session", 20_000) { s.closed && node.linkErrors.any { "peer timed out" in it } }
    }

    /** Acknowledgements for a peer that sends and never reads must not pile up. */
    @Test fun acknowledgementsForAPeerThatNeverReadsStayFew() {
        val node = node(admin)
        val own = (1..5_600).map { node.create("INCIDENT_CREATED", Payloads.incident("flooding", "Own $it (SYNTHETIC)", "", Loc(12.97, 80.22, 15, "gps"), 3, null, emptyList())).wire() }
        val (mine, hostile, _) = link(node.identity, Identity.generate(), capacity = 2048)
        val s = Session(node, mine, null).also { sessions += it }
        CompletableFuture.runAsync { s.start() }
        val batch = List(200) { own[0] }
        repeat(100) { hostile.send(mapOf("t" to "SYNC_RESPONSE", "events" to batch)) }
        waitFor("20 000 duplicates") { s.eventsIn == 20_000 }
        assertTrue(s.waitingAcks <= 1, "one report sent 20 000 times is acknowledged once, not ${s.waitingAcks} times")
        assertTrue(!s.closed)
        runCatching { for (events in own.chunked(200)) hostile.send(mapOf("t" to "SYNC_RESPONSE", "events" to events)) }
        waitFor("the end of the session") { s.closed && node.linkErrors.any { "peer does not read" in it } }
        assertTrue(s.waitingAcks <= Session.ACKS_MAX + Session.BATCH * 2)
    }

    /** At 5 KB/s a summary of 19 KB takes longer than the time between two heartbeats. Reports must still get their turn. */
    @Test fun reportsCrossASlowLinkWithLongSummariesOnBothSides() {
        val a = node(admin); val b = node(); val third = Identity.generate(); val now = System.currentTimeMillis()
        fun grant(who: Identity) = a.create("MEMBERSHIP_GRANTED", mapOf("group_id" to group.groupId, "node_id" to who.nodeId, "public_key" to who.publicKeyHex,
            "role" to "rescue_volunteer", "display_name" to "Phone", "valid_from" to now - 86_400_000, "valid_until" to now + 86_400_000, "key_epoch" to 0L)).wire()
        for (g in listOf(grant(b.identity), grant(third))) assertEquals("new", b.replica.ingest(g, null))
        for (k in 1..520L) {      // every second number is missing, so each one is listed
            val (body, sig) = Envelope.build(third, "INCIDENT_CREATED", Payloads.incident("flooding", "Third $k (SYNTHETIC)", "", Loc(12.97, 80.22, 15, "gps"), 3, null, emptyList()),
                authorSeq = 1_000_000_000_000 + 2 * k, logicalClock = 1000 + k, createdAt = now)
            for (n in listOf(a, b)) assertEquals("new", n.replica.ingest(Event(body, sig).wire(), null))
        }
        assertTrue(Json.canonical(a.log.summary()).length > 19_000)
        val own = listOf(a, b).flatMap { n -> List(10) { n.report("flooding", "Own $it (SYNTHETIC)", "", Loc(12.97, 80.22, 15, "gps"), 3, null, emptyList()).id } }
        val (la, lb, _) = link(a.identity, b.identity, capacity = 1024, bytesPerSecond = 5_000)
        listOf(Session(a, la, null), Session(b, lb, null)).forEach { sessions += it; it.start() }
        waitFor("every report on both sides", 90_000) { own.all { a.log.has(it) && b.log.has(it) } }
        waitFor("every acknowledgement", 90_000) { own.all { a.log.ackedBy(it).isNotEmpty() || b.log.ackedBy(it).isNotEmpty() } }
    }
}
