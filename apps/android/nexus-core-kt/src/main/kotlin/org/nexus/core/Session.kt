package org.nexus.core

import java.util.concurrent.CopyOnWriteArrayList
import java.util.concurrent.LinkedBlockingQueue
import java.util.concurrent.Semaphore
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicBoolean

/** Anti-entropy sync over one secure link (sync/session.py): summary exchange, event batches, ACKs, heartbeats.
 *  Flow control as in Python: [SendWindow] limits unacknowledged events in number and in bytes; in-flight and
 *  acknowledged ids are never re-sent from a stale summary; unacknowledged ones become eligible again after a while. */
class Session(private val node: Node, val link: SecureLink, val address: String?) {
    val peerId = link.peer.nodeId
    val started = System.currentTimeMillis()
    @Volatile var lastRx = System.nanoTime()
    @Volatile var peerSummary: Map<*, *>? = null
    @Volatile var peerName: String? = null
    var eventsIn = 0; var eventsOut = 0; private var invalid = 0
    private val queue = LinkedBlockingQueue<Event>(PUSH_MAX)
    private val ending = AtomicBoolean()
    val closed: Boolean get() = ending.get()
    private val threads = CopyOnWriteArrayList<Thread>()               // the first may close the session while start() adds the others
    private val window = SendWindow()                                   // events on their way to the peer
    private val fresh = ArrayDeque<Event>()                             // writer only: new events, most urgent first
    private val backlog = ArrayDeque<Event>()                           // writer only: what the peer's summary lacks
    private val acks = LinkedHashSet<String>()                          // received and stored, not acknowledged yet (guarded by itself)
    internal val waitingAcks: Int get() = synchronized(acks) { acks.size }
    private val work = Semaphore(0)                                     // wakes the writer
    private val known = object : LinkedHashMap<String, Boolean>() {     // ids the peer holds (bounded)
        override fun removeEldestEntry(e: MutableMap.MutableEntry<String, Boolean>) = size > KNOWN_MAX
    }
    @Volatile private var lacks = false                                 // the peer may lack more than it was sent
    @Volatile private var ask = true                                    // say what we have and ask for the rest: at first, and after a full batch
    @Volatile private var beatDue = false
    private var beatSent = false                                        // writer only: the last message was a heartbeat

    /** Reading comes first and never waits for writing: two peers that greet each other over a small pipe both get through. */
    fun start() {
        threads += thread("rx") { reader() }
        threads += thread("tx") { writer() }
        threads += thread("hb") { heartbeat() }
    }

    private fun thread(n: String, f: () -> Unit) = Thread({
        try { f() } catch (e: Exception) { close("${e.javaClass.simpleName}: ${e.message?.take(100)}") }
    }, "nexus-$n-${peerId.take(6)}").apply { isDaemon = true; start() }

    private fun send(m: Map<String, Any?>) = link.send(m)

    fun close(reason: String) {
        if (!ending.compareAndSet(false, true)) return
        // A goodbye is a courtesy: a peer that does not read must not hold us here.
        runCatching { Thread({ runCatching { send(mapOf("t" to "BYE", "reason" to reason)) } }, "nexus-bye").apply { isDaemon = true; start() }.join(BYE_MS) }
        link.close()
        threads.forEach { if (it !== Thread.currentThread()) it.interrupt() }
        node.sessionClosed(this, reason)
    }

    fun push(e: Event) {
        if (closed || !wanted(e)) return
        if (e.receivedFrom == peerId) return
        if (e.origin != node.nodeId && e.hops >= e.hopLimit) return
        queue.offer(e) // when full, the next heartbeat pull repairs it
        work.release()
    }

    /** False when the peer has it, or it is on its way there. */
    private fun wanted(e: Event) = !EventLog.covers(peerSummary, e.origin, e.seq) && !window.holds(e.id) && !isKnown(e.id)

    /**
     * The only one that sends. The reader and the heartbeat never do: writing can take seconds on a slow link and
     * for ever to a peer that is gone. Two peers that write while neither reads would wait for each other.
     */
    private fun writer() {
        if (node.replica.role == null) send(mapOf("t" to "JOIN_REQUEST", "display_name" to node.config.displayName.take(80),
            "platform" to node.config.platform, "requested_role" to node.config.requestedRole))
        while (!closed) if (!sendNext()) { work.tryAcquire(1, TimeUnit.SECONDS); work.drainPermits() }
    }

    /** One message: signs of life and acknowledgements first, so the peer can go on; then events. False when there is nothing to send now. */
    private fun sendNext(): Boolean {
        // Never two in a row while something else waits: on a slow link a long summary takes longer than the beat.
        if (beatDue && !beatSent) {
            beatDue = false; beatSent = true
            send(mapOf("t" to "HEARTBEAT", "summary" to node.log.summary(), "status" to mapOf(
                "display_name" to node.config.displayName, "events" to node.log.count().toLong(), "peers" to node.sessionCount().toLong())))
            return true
        }
        beatSent = false
        val ids = synchronized(acks) { acks.take(BATCH).also { acks.removeAll(it.toSet()) } }
        if (ids.isNotEmpty()) { send(mapOf("t" to "ACK", "ids" to ids)); return true }
        if (ask) { ask = false; send(mapOf("t" to "SYNC_REQUEST", "summary" to node.log.summary())); return true }
        val events = nextEvents()
        if (events.isEmpty()) return false
        send(mapOf("t" to "SYNC_RESPONSE", "events" to events.values.toList()))
        window.written(events.keys)
        eventsOut += events.size
        return true
    }

    /** The next message of events, id -> wire form: new ones first, then what the peer's summary lacks. Limited in
     *  number and in bytes ([SendWindow]). */
    private fun nextEvents(): Map<String, Map<String, Any?>> {
        val room = minOf(BATCH, window.room())
        if (room < 1) return emptyMap()
        if (queue.isNotEmpty() && fresh.size < PUSH_MAX) {
            queue.drainTo(fresh, PUSH_MAX - fresh.size); fresh.sortByDescending { it.priority }
        }
        if (fresh.isEmpty() && backlog.isEmpty()) findMissing()
        val out = LinkedHashMap<String, Map<String, Any?>>(); var size = 0; val most = window.messageBytes
        while (out.size < room) {
            val from = if (fresh.isNotEmpty()) fresh else backlog
            val next = from.firstOrNull() ?: break
            if (!wanted(next)) { from.removeFirst(); continue }
            val bytes = next.wireSize
            if (out.isNotEmpty() && size + bytes > most) break
            from.removeFirst(); window.sending(next.id, bytes); out[next.id] = next.wire(); size += bytes
        }
        return out
    }

    /** Looks up the next events the peer lacks, until there are none. Scans the log once per [BATCH] events. */
    private fun findMissing() {
        if (!lacks) return
        lacks = false
        val s = peerSummary ?: return
        val exclude = HashSet(window.ids()).apply { synchronized(known) { addAll(known.keys) } }
        backlog.addAll(node.log.missingFor(s, node.nodeId, BATCH, exclude = exclude))
        if (backlog.isNotEmpty()) lacks = true
    }

    private fun isKnown(id: String) = synchronized(known) { known.containsKey(id) }

    private fun markKnown(ids: List<String>) {
        window.acked(ids)
        synchronized(known) { for (id in ids) known[id] = true }
        work.release()
    }

    private fun heartbeat() {
        while (!closed) {
            Thread.sleep((HEARTBEAT_MS * (0.8 + 0.4 * Math.random())).toLong())
            // A large message on a slow link counts as life while its bytes arrive, but not for ever.
            if (System.nanoTime() - maxOf(lastRx, link.lastHeard) > TIMEOUT_NS || link.messageAgeNs() > MESSAGE_MAX_NS) { close("peer timed out"); return }
            beatDue = true; work.release()
        }
    }

    private fun reader() {
        while (!closed) {
            val msg = link.recv()
            lastRx = System.nanoTime()
            when (msg["t"]) {
                "JOIN_STATUS" -> node.setJoinState((msg["state"] as? String ?: "").take(20))
                "JOIN_REQUEST" -> {} // this device never admits new members
                "SYNC_REQUEST", "HEARTBEAT" -> onSummary(msg)
                "SYNC_RESPONSE" -> onEvents(msg)
                "ACK" -> {
                    val ids = (msg["ids"] as? List<*>).orEmpty().filterIsInstance<String>().take(BATCH * 2)
                    node.log.recordAcks(peerId, ids)
                    markKnown(ids)
                }
                "BYE" -> { close("peer said bye"); return }
                else -> invalid++
            }
            if (invalid > MAX_INVALID) { node.block(peerId, 300_000); close("too many invalid messages"); return }
        }
    }

    private fun onSummary(msg: Map<*, *>) {
        val s = msg["summary"] as? Map<*, *> ?: run { if (msg["t"] != "HEARTBEAT") invalid++; return }
        peerSummary = s
        (msg["status"] as? Map<*, *>)?.get("display_name")?.let { peerName = (it as? String)?.take(80) }
        lacks = true; work.release()
        node.changed()
    }

    private fun onEvents(msg: Map<*, *>) {
        val events = msg["events"] as? List<*>
        if (events == null || events.size > BATCH * 2) { invalid++; return }
        val stored = ArrayList<String>()
        for (raw in events) {
            val r = node.replica.ingest(raw, peerId)
            eventsIn++
            if (r == "new" || r == "duplicate" || r == "pending") runCatching { stored += ((raw as Map<*, *>)["body"] as Map<*, *>)["event_id"] as String }
            if (r.startsWith("rejected")) invalid++
        }
        if (events.size >= BATCH) ask = true
        // An honest sender stops long before this: it has at most a few hundred events on their way.
        if (synchronized(acks) { acks.addAll(stored); acks.size } > ACKS_MAX) { close("peer does not read"); return }
        markKnown(stored)   // the peer holds what it sent; this also wakes the writer
    }

    companion object {
        const val BATCH = 200
        const val HEARTBEAT_MS = 3000.0
        const val TIMEOUT_NS = 12_000_000_000L
        const val MAX_INVALID = 20
        const val BYE_MS = 500L
        /** The largest message (512 KiB) needs 105 s at 5 KB/s. */
        const val MESSAGE_MAX_NS = 120_000_000_000L
        const val ACKS_MAX = 5000           // acknowledgements waiting for one peer (bounded memory)
        const val PUSH_MAX = 5000           // new events waiting for one peer (bounded memory)
        const val KNOWN_MAX = 200_000
    }
}
