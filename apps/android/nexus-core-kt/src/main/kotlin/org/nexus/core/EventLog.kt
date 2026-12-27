package org.nexus.core

import java.io.BufferedInputStream
import java.io.ByteArrayOutputStream
import java.io.File
import java.io.FileInputStream
import java.io.FileOutputStream
import java.io.RandomAccessFile
import java.util.TreeMap

/**
 * Durable event log: an append-only journal of canonical JSON lines, replayed at start.
 * An own event is fsync'ed before it is ever transmitted (store-and-forward). The inventory
 * summary and "what does the peer lack" logic match storage/store.py exactly.
 *
 * Memory: with a journal file, only each event's header (ids, clocks, status, relay data) stays
 * in memory. The signed body and signature are read back from the journal by byte offset when
 * they are needed, so the heap grows by about 200 bytes per event rather than ~2 KB (Phase 3,
 * docs/MOBILE_MEMORY_REPORT.md). Nothing is deleted or rewritten: the journal is unchanged.
 */
class EventLog(private val file: File?) {
    private val byId = LinkedHashMap<String, Event>()
    private val byOrigin = HashMap<String, TreeMap<Long, String>>()
    private var ctrSeq = 0L
    private var ctrLamport = 0L
    private var maxLamport = 0L   // highest lamport ever indexed: O(1) clock reservation (was a full scan)
    private val acks = HashMap<String, MutableSet<String>>()
    private var out: FileOutputStream? = null
    private var outPos = 0L       // journal length: the byte offset the next line starts at
    private var reader: RandomAccessFile? = null
    private val lock = Any()
    private val bodies = BodySource { e -> readBody(e) }

    init {
        file?.let { f ->
            f.parentFile?.mkdirs()
            if (f.exists()) replayJournal(f)
            out = FileOutputStream(f, true)
            outPos = f.length()
            // A crash can leave a torn last line. Without this newline the next (fsync'ed) line would be
            // glued onto the fragment and lost at the next replay.
            if (outPos > 0 && lastByte(f) != '\n'.code) { out!!.write('\n'.code); out!!.flush(); outPos += 1 }
        }
    }

    private fun lastByte(f: File): Int = RandomAccessFile(f, "r").use { it.seek(it.length() - 1); it.read() }

    /** Replays every line, remembering where each "put" line starts so its body can be re-read later. */
    private fun replayJournal(f: File) {
        BufferedInputStream(FileInputStream(f), 1 shl 16).use { inp ->
            val line = ByteArrayOutputStream(2048)
            var pos = 0L; var start = 0L
            while (true) {
                val b = inp.read()
                if (b == -1 || b == '\n'.code) {
                    if (line.size() > 0) {
                        val bytes = line.toByteArray(); val len = bytes.size
                        runCatching { replay(Json.parse(String(bytes, Charsets.UTF_8)) as Map<*, *>, start, len) }
                        line.reset()
                    }
                    if (b == -1) break
                    pos += 1; start = pos
                } else { line.write(b); pos += 1 }
            }
        }
    }

    @Suppress("UNCHECKED_CAST")
    private fun replay(op: Map<*, *>, offset: Long = -1, length: Int = 0) {
        when (op["op"]) {
            "put" -> { val e = Event.fromWire(op["e"]); e.status = op["s"] as String; e.receivedAt = op["at"] as Long?
                       if (offset >= 0) { e.diskOffset = offset; e.diskLength = length; e.spill(bodies) }
                       index(e) }
            "status" -> byId[op["id"]]?.status = op["s"] as String
            "del" -> (op["id"] as String).let { id -> byId.remove(id)?.let { byOrigin[it.origin]?.remove(it.seq) } }
            "ctr" -> { ctrSeq = op["seq"] as Long; ctrLamport = op["lamport"] as Long }
            "ack" -> acks.getOrPut(op["id"] as String) { HashSet() }.add(op["peer"] as String)
        }
    }

    /** Reads an event's signed body back from its journal line. */
    @Suppress("UNCHECKED_CAST")
    private fun readBody(e: Event): Pair<Map<String, Any?>, String> = synchronized(lock) {
        val f = file ?: error("in-memory log has no journal")
        val r = reader ?: RandomAccessFile(f, "r").also { reader = it }
        val buf = ByteArray(e.diskLength)
        r.seek(e.diskOffset); r.readFully(buf)
        val w = (Json.parse(String(buf, Charsets.UTF_8)) as Map<*, *>)["e"] as Map<String, Any?>
        val body = w["body"] as Map<String, Any?>
        check(body["event_id"] == e.id) { "journal offset mismatch for ${e.id}" }
        body to (w["signature"] as String)
    }

    /** Appends one line; returns (offset, length) of the line without its newline. */
    private fun write(op: Map<String, Any?>, sync: Boolean = false): Pair<Long, Int>? {
        val o = out ?: return null
        val bytes = Json.canonical(op).toByteArray(Charsets.UTF_8)
        o.write(bytes); o.write('\n'.code)
        o.flush()
        if (sync) o.fd.sync()
        val at = outPos
        outPos += bytes.size + 1
        return at to bytes.size
    }

    private fun index(e: Event) { byId[e.id] = e; byOrigin.getOrPut(e.origin) { TreeMap() }[e.seq] = e.id; if (e.lamport > maxLamport) maxLamport = e.lamport }

    fun nextLocalClocks(origin: String): Pair<Long, Long> = synchronized(lock) {
        ctrSeq = maxOf(ctrSeq, maxSeq(origin)) + 1
        ctrLamport = maxOf(ctrLamport, maxLamport) + 1
        write(mapOf("op" to "ctr", "seq" to ctrSeq, "lamport" to ctrLamport), sync = true)
        ctrSeq to ctrLamport
    }

    fun maxSeq(origin: String): Long = synchronized(lock) { byOrigin[origin]?.lastKey() ?: 0 }
    fun has(id: String) = synchronized(lock) { id in byId }
    fun get(id: String) = synchronized(lock) { byId[id] }
    fun eventAt(origin: String, seq: Long) = synchronized(lock) { byOrigin[origin]?.get(seq) }
    fun count(status: String = "applied") = synchronized(lock) { byId.values.count { it.status == status } }

    /** Insert durably; false if the id already exists (idempotent). */
    fun insert(e: Event, status: String = "applied", own: Boolean = false): Boolean = synchronized(lock) {
        if (e.id in byId) return false
        e.status = status
        if (e.receivedAt == null) e.receivedAt = System.currentTimeMillis()
        write(mapOf("op" to "put", "e" to e.wire(), "s" to status, "at" to e.receivedAt), sync = own)?.let { (off, len) ->
            e.diskOffset = off; e.diskLength = len; e.spill(bodies)
        }
        index(e); true
    }

    fun setStatus(id: String, s: String) = synchronized(lock) { byId[id]?.let { it.status = s; write(mapOf("op" to "status", "id" to id, "s" to s)) } }
    fun delete(id: String) = synchronized(lock) { byId.remove(id)?.let { byOrigin[it.origin]?.remove(it.seq); write(mapOf("op" to "del", "id" to id)) } }

    fun events(status: String? = "applied", types: Set<String>? = null): List<Event> = synchronized(lock) {
        byId.values.filter { (status == null || it.status == status) && (types == null || it.type in types) }
            .sortedWith(compareBy<Event> { it.lamport }.thenBy { it.id })
    }

    fun recordAcks(peer: String, ids: List<String>) = synchronized(lock) {
        for (id in ids) if (id in byId && acks.getOrPut(id) { HashSet() }.add(peer)) write(mapOf("op" to "ack", "id" to id, "peer" to peer))
    }
    fun ackedBy(id: String): Set<String> = synchronized(lock) { acks[id]?.toSet() ?: emptySet() }
    /** Own applied events no peer has acknowledged yet ("not sent yet"), without copying or sorting the log. */
    fun countUnacked(origin: String): Int = synchronized(lock) {
        byOrigin[origin]?.values?.count { id -> byId[id]?.status == "applied" && acks[id].isNullOrEmpty() } ?: 0
    }

    /** {vv: origin -> highest contiguous seq, extras: origin -> held seqs beyond it}. */
    fun summary(maxExtras: Int = MAX_EXTRAS): Map<String, Any?> = synchronized(lock) {
        val vv = LinkedHashMap<String, Long>(); val extras = LinkedHashMap<String, MutableList<Long>>()
        val truncated = ArrayList<String>()
        val ranges = LinkedHashMap<String, List<List<Long>>>(); val rangesTruncated = ArrayList<String>()
        for ((origin, seqs) in byOrigin.toSortedMap()) {
            if (seqs.isEmpty()) continue
            var c = 0L; val rest = ArrayList<Long>()
            for (s in seqs.keys) { if (s == c + 1 && rest.isEmpty()) c = s else if (s > c) rest.add(s) }
            // compact extras that became contiguous (same as store.py)
            var c2 = c; val rest2 = ArrayList<Long>()
            for (s in rest) { if (s == c2 + 1 && rest2.isEmpty()) c2 = s else rest2.add(s) }
            vv[origin] = c2
            if (rest2.isNotEmpty()) extras[origin] = rest2.take(maxExtras).toMutableList()
            if (rest2.size > maxExtras) truncated.add(origin)
            if (rest2.isNotEmpty()) {
                val runs = ArrayList<MutableList<Long>>()
                for (s in rest2) { val last = runs.lastOrNull(); if (last != null && s == last[1] + 1) last[1] = s else runs.add(mutableListOf(s, s)) }
                ranges[origin] = runs.take(MAX_RANGES)
                if (runs.size > MAX_RANGES) rangesTruncated.add(origin)
            }
        }
        // Same wire format as store.py summary(): ranges describe every held seq above vv.
        mapOf("vv" to vv, "extras" to extras, "truncated" to truncated, "ranges" to ranges, "ranges_truncated" to rangesTruncated)
    }

    companion object {
        const val MAX_EXTRAS = 256
        const val MAX_RANGES = 512

        private fun runs(v: Any?): List<Pair<Long, Long>> = (v as? List<*>)?.mapNotNull { r ->
            val l = r as? List<*>; val a = l?.getOrNull(0) as? Long; val b = l?.getOrNull(1) as? Long
            if (l?.size == 2 && a != null && b != null) a to b else null } ?: emptyList()

        /** Per origin, the highest seq a cut-off summary describes completely (store.py: described_horizon). */
        fun describedHorizon(summary: Map<*, *>?): Map<String, Long> {
            val extras = summary?.get("extras") as? Map<*, *> ?: return emptyMap()
            val out = HashMap<String, Long>()
            val ranges = summary["ranges"] as? Map<*, *>
            if (ranges != null) {
                for (o in (summary["ranges_truncated"] as? List<*>).orEmpty()) {
                    if (o is String) runs(ranges[o]).maxOfOrNull { it.second }?.let { out[o] = it }
                }
                return out
            }
            val flagged = (summary["truncated"] as? List<*>)?.filterIsInstance<String>()?.toSet() ?: emptySet()
            for ((o, xs) in extras) {
                val seqs = (xs as? List<*>)?.filterIsInstance<Long>() ?: continue
                if (o is String && seqs.isNotEmpty() && (o in flagged || seqs.size >= MAX_EXTRAS)) out[o] = seqs.max()
            }
            return out
        }

        /** store.py summary_holds(): vv, then exact ranges when the peer sends them, else extras. */
        fun covers(summary: Map<*, *>?, origin: String, seq: Long): Boolean {
            val vv = summary?.get("vv") as? Map<*, *> ?: return false
            if (((vv[origin] as? Long) ?: 0L) >= seq) return true
            val ranges = summary["ranges"] as? Map<*, *>
            val extras = summary["extras"] as? Map<*, *>
            if (ranges != null && (ranges[origin] != null || extras?.containsKey(origin) != true))
                return runs(ranges[origin]).any { seq in it.first..it.second }
            return (extras?.get(origin) as? List<*>)?.contains(seq) == true
        }
    }

    /** Events we hold that the peer's summary lacks: membership first, then priority, then lamport. */
    /** [exclude]: ids the peer holds or has in flight; skipped so a stale summary causes no resends (store.py). */
    fun missingFor(peer: Map<*, *>, localOrigin: String, limit: Int = 200, maxBytes: Int = 256 * 1024,
                   exclude: Set<String> = emptySet()): List<Event> {
        val now = System.currentTimeMillis()
        val rows = synchronized(lock) {
            byId.values.filter { it.status == "applied" }.sortedWith(
                compareByDescending<Event> { it.type.startsWith("MEMBERSHIP") }.thenByDescending { it.priority }.thenBy { it.lamport })
        }
        val outList = ArrayList<Event>(); var size = 0
        val horizon = describedHorizon(peer)
        for (e in rows) {
            if (e.id in exclude || covers(peer, e.origin, e.seq)) continue
            // A truncated summary: fill the described gaps first (see store.py missing_for).
            val hz = horizon[e.origin]
            if (hz != null && e.seq > hz) continue
            if (e.origin != localOrigin) {
                if (e.hops >= e.hopLimit) continue
                val exp = e.expiresAt
                if (exp != null && now > exp && !e.type.startsWith("MEMBERSHIP")) continue
            }
            // Journal line length approximates the wire size without reading the body back.
            val sz = if (e.diskLength > 0) e.diskLength else Json.canonical(e.body).length + 140
            if (outList.isNotEmpty() && (outList.size >= limit || size + sz > maxBytes)) break
            outList.add(e); size += sz
        }
        return outList
    }
}
