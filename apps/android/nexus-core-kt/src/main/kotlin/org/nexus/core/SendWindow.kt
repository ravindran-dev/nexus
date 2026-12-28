package org.nexus.core

/**
 * How much may be on its way to one peer before it acknowledges (the twin of SendWindow in sync/session.py).
 *
 * A peer hangs up when it hears no complete message for 12 s, and an event counts as delivered only when its
 * message has arrived in full. So on a slow link messages must be small, or the same batch is started again after
 * every hang-up and nothing ever arrives. On a fast link they should be large. The link itself tells which it is:
 * the limit grows while acknowledgements come back quickly and shrinks when they take long. Every session starts
 * small, so after a cut the next message is short again.
 */
internal class SendWindow(private val nowMs: () -> Long = { System.nanoTime() / 1_000_000 }) {
    private class Flight(val bytes: Int, val start: Long, var written: Long)
    private val flights = HashMap<String, Flight>()
    private var used = 0
    private var limit = START_BYTES
    private var lastShrink = nowMs() - 60_000

    /** Most bytes for the next message. A single event larger than this still goes, alone. */
    @get:Synchronized val messageBytes: Int get() = limit / 2

    /** How many events may still be sent now; 0 = wait for acknowledgements. */
    @Synchronized fun room(): Int {
        val now = nowMs()
        // Never acknowledged: lost on the way. Such events may be sent again.
        val lost = flights.filterValues { now - it.written > INFLIGHT_TTL_MS }.keys
        if (lost.isNotEmpty()) { lost.forEach(::take); shrink(now) }
        return if (flights.isEmpty()) WINDOW else if (used + limit / 2 > limit) 0 else WINDOW - flights.size
    }

    @Synchronized fun holds(id: String) = id in flights
    @Synchronized fun ids(): Set<String> = HashSet(flights.keys)
    @Synchronized fun sending(id: String, bytes: Int) { take(id); val t = nowMs(); flights[id] = Flight(bytes, t, t); used += bytes }
    /** The message has left: the time until it counts as lost starts now, because writing alone can take seconds. */
    @Synchronized fun written(ids: Collection<String>) { val t = nowMs(); ids.forEach { flights[it]?.written = t } }

    @Synchronized fun acked(ids: Collection<String>) {
        val got = ids.mapNotNull(::take); if (got.isEmpty()) return
        val now = nowMs(); val took = now - got.minOf { it.start }
        if (took < QUICK_MS) limit = minOf(MAX_BYTES, limit + got.sumOf { it.bytes })
        else if (took > SLOW_MS && now - lastShrink > took) shrink(now)
    }

    private fun take(id: String): Flight? = flights.remove(id)?.also { used -= it.bytes }
    private fun shrink(now: Long) { limit = maxOf(MIN_BYTES, limit / 2); lastShrink = now }

    companion object {
        const val WINDOW = 400              // events
        const val START_BYTES = 32 * 1024   // two messages of 16 KiB: about 3 s each at 5 KB/s
        const val MIN_BYTES = 16 * 1024
        const val MAX_BYTES = 512 * 1024    // two messages of 256 KiB, the old fixed size
        const val QUICK_MS = 2_000L
        const val SLOW_MS = 5_000L
        const val INFLIGHT_TTL_MS = 10_000L
    }
}
