package org.nexus.core

import java.io.File
import java.io.FileOutputStream
import java.util.TreeMap

/**
 * Durable event log: an append-only journal of canonical JSON lines, replayed into memory at start.
 * An own event is fsync'ed before it is ever transmitted (store-and-forward). The inventory
 * summary and "what does the peer lack" logic match storage/store.py exactly.
 */
class EventLog(private val file: File?) {
    private val byId = LinkedHashMap<String, Event>()
    private val byOrigin = HashMap<String, TreeMap<Long, String>>()
    private var ctrSeq = 0L
    private var ctrLamport = 0L
    private val acks = HashMap<String, MutableSet<String>>()
    private var out: FileOutputStream? = null
    private val lock = Any()

    init {
        file?.let { f ->
            f.parentFile?.mkdirs()
            if (f.exists()) f.forEachLine { line -> if (line.isNotBlank()) runCatching { replay(Json.parse(line) as Map<*, *>) } }
            out = FileOutputStream(f, true)
        }
    }

    @Suppress("UNCHECKED_CAST")
    private fun replay(op: Map<*, *>) {
        when (op["op"]) {
            "put" -> { val e = Event.fromWire(op["e"]); e.status = op["s"] as String; e.receivedAt = op["at"] as Long?; index(e) }
            "status" -> byId[op["id"]]?.status = op["s"] as String
            "del" -> (op["id"] as String).let { id -> byId.remove(id)?.let { byOrigin[it.origin]?.remove(it.seq) } }
            "ctr" -> { ctrSeq = op["seq"] as Long; ctrLamport = op["lamport"] as Long }
            "ack" -> acks.getOrPut(op["id"] as String) { HashSet() }.add(op["peer"] as String)
        }
    }

    private fun write(op: Map<String, Any?>, sync: Boolean = false) {
        val o = out ?: return
        o.write((Json.canonical(op) + "\n").toByteArray(Charsets.UTF_8))
        o.flush()
        if (sync) o.fd.sync()
    }

    private fun index(e: Event) { byId[e.id] = e; byOrigin.getOrPut(e.origin) { TreeMap() }[e.seq] = e.id }

    fun nextLocalClocks(origin: String): Pair<Long, Long> = synchronized(lock) {
        ctrSeq = maxOf(ctrSeq, maxSeq(origin)) + 1
        ctrLamport = maxOf(ctrLamport, byId.values.maxOfOrNull { it.lamport } ?: 0) + 1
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
        write(mapOf("op" to "put", "e" to e.wire(), "s" to status, "at" to e.receivedAt), sync = own)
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

    /** {vv: origin -> highest contiguous seq, extras: origin -> held seqs beyond it}. */
    fun summary(maxExtras: Int = 256): Map<String, Any?> = synchronized(lock) {
        val vv = LinkedHashMap<String, Long>(); val extras = LinkedHashMap<String, MutableList<Long>>()
        for ((origin, seqs) in byOrigin.toSortedMap()) {
            if (seqs.isEmpty()) continue
            var c = 0L; val rest = ArrayList<Long>()
            for (s in seqs.keys) { if (s == c + 1 && rest.isEmpty()) c = s else if (s > c) rest.add(s) }
            // compact extras that became contiguous (same as store.py)
            var c2 = c; val rest2 = ArrayList<Long>()
            for (s in rest) { if (s == c2 + 1 && rest2.isEmpty()) c2 = s else rest2.add(s) }
            vv[origin] = c2
            if (rest2.isNotEmpty()) extras[origin] = rest2.take(maxExtras).toMutableList()
        }
        mapOf("vv" to vv, "extras" to extras)
    }

    companion object {
        fun covers(summary: Map<*, *>?, origin: String, seq: Long): Boolean {
            val vv = summary?.get("vv") as? Map<*, *> ?: return false
            if (((vv[origin] as? Long) ?: 0L) >= seq) return true
            return ((summary["extras"] as? Map<*, *>)?.get(origin) as? List<*>)?.contains(seq) == true
        }
    }

    /** Events we hold that the peer's summary lacks: membership first, then priority, then lamport. */
    fun missingFor(peer: Map<*, *>, localOrigin: String, limit: Int = 200, maxBytes: Int = 256 * 1024): List<Event> {
        val now = System.currentTimeMillis()
        val rows = synchronized(lock) {
            byId.values.filter { it.status == "applied" }.sortedWith(
                compareByDescending<Event> { it.type.startsWith("MEMBERSHIP") }.thenByDescending { it.priority }.thenBy { it.lamport })
        }
        val outList = ArrayList<Event>(); var size = 0
        for (e in rows) {
            if (covers(peer, e.origin, e.seq)) continue
            if (e.origin != localOrigin) {
                if (e.hops >= e.hopLimit) continue
                val exp = e.expiresAt
                if (exp != null && now > exp && !e.type.startsWith("MEMBERSHIP")) continue
            }
            val sz = Json.canonical(e.body).length + 140
            if (outList.isNotEmpty() && (outList.size >= limit || size + sz > maxBytes)) break
            outList.add(e); size += sz
        }
        return outList
    }
}
