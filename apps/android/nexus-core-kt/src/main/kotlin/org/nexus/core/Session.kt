package org.nexus.core

import java.util.concurrent.LinkedBlockingQueue
import java.util.concurrent.TimeUnit

/** Anti-entropy sync over one secure link (sync/session.py): summary exchange, event batches, ACKs, heartbeats. */
class Session(private val node: Node, val link: SecureLink, val address: String?) {
    val peerId = link.peer.nodeId
    val started = System.currentTimeMillis()
    @Volatile var lastRx = System.nanoTime()
    @Volatile var peerSummary: Map<*, *>? = null
    @Volatile var peerName: String? = null
    var eventsIn = 0; var eventsOut = 0; private var invalid = 0
    private val queue = LinkedBlockingQueue<Event>(5000)
    @Volatile var closed = false; private set
    private val threads = ArrayList<Thread>()

    fun start() {
        try {
            if (node.replica.role == null) send(mapOf("t" to "JOIN_REQUEST", "display_name" to node.config.displayName.take(80),
                "platform" to node.config.platform, "requested_role" to node.config.requestedRole))
            send(mapOf("t" to "SYNC_REQUEST", "summary" to node.log.summary()))
        } catch (e: Exception) {
            // The peer may refuse us after its AUTH (authorization runs last): drop the session so we redial later.
            close("start failed: ${e.message}"); return
        }
        threads += thread("rx") { reader() }
        threads += thread("tx") { pusher() }
        threads += thread("hb") { heartbeat() }
    }

    private fun thread(n: String, f: () -> Unit) = Thread({
        try { f() } catch (e: Exception) { close("${e.javaClass.simpleName}: ${e.message?.take(100)}") }
    }, "nexus-$n-${peerId.take(6)}").apply { isDaemon = true; start() }

    private fun send(m: Map<String, Any?>) = link.send(m)

    fun close(reason: String) {
        if (closed) return
        closed = true
        runCatching { send(mapOf("t" to "BYE", "reason" to reason)) }
        link.close()
        threads.forEach { if (it !== Thread.currentThread()) it.interrupt() }
        node.sessionClosed(this, reason)
    }

    fun push(e: Event) {
        if (closed) return
        if (EventLog.covers(peerSummary, e.origin, e.seq)) return
        if (e.receivedFrom == peerId) return
        if (e.origin != node.nodeId && e.hops >= e.hopLimit) return
        queue.offer(e) // when full, the next heartbeat pull repairs it
    }

    private fun pusher() {
        while (!closed) {
            val first = queue.poll(1, TimeUnit.SECONDS) ?: continue
            val batch = arrayListOf(first)
            while (batch.size < BATCH) batch.add(queue.poll() ?: break)
            batch.sortByDescending { it.priority }
            sendEvents(batch)
        }
    }

    private fun sendEvents(list: List<Event>) {
        if (list.isEmpty()) return
        send(mapOf("t" to "SYNC_RESPONSE", "events" to list.map { it.wire() }))
        eventsOut += list.size
    }

    private fun heartbeat() {
        while (!closed) {
            Thread.sleep((HEARTBEAT_MS * (0.8 + 0.4 * Math.random())).toLong())
            if (System.nanoTime() - lastRx > TIMEOUT_NS) { close("peer timed out"); return }
            send(mapOf("t" to "HEARTBEAT", "summary" to node.log.summary(), "status" to mapOf(
                "display_name" to node.config.displayName, "events" to node.log.count().toLong(), "peers" to node.sessionCount().toLong())))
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
                "ACK" -> node.log.recordAcks(peerId, (msg["ids"] as? List<*>).orEmpty().filterIsInstance<String>().take(BATCH * 2))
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
        val missing = node.log.missingFor(s, node.nodeId, BATCH)
        if (missing.isNotEmpty()) sendEvents(missing)
        node.changed()
    }

    private fun onEvents(msg: Map<*, *>) {
        val events = msg["events"] as? List<*>
        if (events == null || events.size > BATCH * 2) { invalid++; return }
        val acks = ArrayList<String>()
        for (raw in events) {
            val r = node.replica.ingest(raw, peerId)
            eventsIn++
            if (r == "new" || r == "duplicate" || r == "pending") runCatching { acks += ((raw as Map<*, *>)["body"] as Map<*, *>)["event_id"] as String }
            if (r.startsWith("rejected")) invalid++
        }
        if (acks.isNotEmpty()) send(mapOf("t" to "ACK", "ids" to acks))
        if (events.size >= BATCH) send(mapOf("t" to "SYNC_REQUEST", "summary" to node.log.summary()))
    }

    companion object {
        const val BATCH = 200
        const val HEARTBEAT_MS = 3000.0
        const val TIMEOUT_NS = 12_000_000_000L
        const val MAX_INVALID = 20
    }
}
