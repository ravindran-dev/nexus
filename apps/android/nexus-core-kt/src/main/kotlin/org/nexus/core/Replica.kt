package org.nexus.core

import java.util.concurrent.CopyOnWriteArrayList

/**
 * Validation + ingest pipeline (sync/replica.py):
 * structure -> content-hash id -> payload -> author membership -> Ed25519 signature
 * -> equivocation -> role permission -> durable insert -> retry pending.
 * Results: "new" | "duplicate" | "pending" | "rejected:<reason>".
 */
class Replica(val log: EventLog, val identity: Identity, val group: GroupConfig) {
    @Volatile var membership = Membership(group); private set
    val listeners = CopyOnWriteArrayList<(Event, String) -> Unit>()
    val stats = HashMap<String, Int>()
    private val lock = Any()

    init { rebuildMembership() }

    private fun rebuildMembership() {
        val m = Membership(group)
        for (e in log.events("applied", MEMBERSHIP)) applyMembership(m, e)
        membership = m
    }

    private fun applyMembership(m: Membership, e: Event): String? =
        if (e.type == "MEMBERSHIP_GRANTED") m.applyGrant(e.id, e.origin, e.payload) else m.applyRevocation(e.origin, e.payload)

    val nodeId get() = identity.nodeId
    val role get() = membership.roleOf(nodeId)

    fun create(type: String, payload: Map<String, Any?>, priority: Long = 1, refs: List<String> = emptyList(), hopLimit: Long = 8): Event = synchronized(lock) {
        val r = role ?: throw SecurityException("This device is not enrolled in the group yet")
        if (!Roles.canEmit(r, type)) throw SecurityException("Your role (${Roles.pretty(r)}) cannot do this")
        membership.expiresAt(nodeId)?.let { if (System.currentTimeMillis() > it) throw SecurityException("This device's membership has expired. Ask the administrator to renew it") }
        if (!Schemas.valid(type, payload)) throw IllegalArgumentException("invalid $type payload")
        val (seq, lamport) = log.nextLocalClocks(nodeId)
        val (body, sig) = Envelope.build(identity, type, payload, seq, lamport, priority, hopLimit, refs = refs)
        val e = Event(body, sig)
        log.insert(e, own = true) // durable before any transmission
        if (type in MEMBERSHIP) { applyMembership(membership, e); retryPending() }
        notify(e, "local"); e
    }

    fun ingest(raw: Any?, fromPeer: String?): String {
        val r = synchronized(lock) { doIngest(raw, fromPeer) }
        val k = if (r.startsWith("rejected:")) r else r
        stats[k] = (stats[k] ?: 0) + 1
        return r
    }

    private fun doIngest(raw: Any?, fromPeer: String?): String {
        val e = try { Event.fromWire(raw) } catch (x: Event.Companion.Bad) { return "rejected:${x.code}" } catch (x: Exception) { return "rejected:malformed" }
        if (log.has(e.id)) return "duplicate"
        if (!Schemas.valid(e.type, e.payload)) return "rejected:schema"
        val pub: String? = if (e.type in MEMBERSHIP) {
            if (e.origin == group.adminNodeId) group.adminPublicKey else return "rejected:unauthorized"
        } else membership.publicKey(e.origin)
        e.hops += 1; e.receivedFrom = fromPeer; e.receivedAt = System.currentTimeMillis()
        if (pub == null) return if (log.insert(e, "pending")) "pending" else "duplicate"
        if (!Envelope.verify(pub, e.body, e.signature)) return "rejected:bad_signature"
        val existing = log.eventAt(e.origin, e.seq)
        if (existing != null && existing != e.id) return "rejected:equivocation"
        if (e.type !in MEMBERSHIP) {
            membership.isValidAuthor(e.origin, e.seq, e.createdAt)?.let {
                // A renewal may still be on its way: hold the event as pending, as replica.py does.
                if (it == "certificate_expired") return if (log.insert(e, "pending")) "pending" else "duplicate"
                return "rejected:$it"
            }
            if (!Roles.canEmit(membership.roleOf(e.origin), e.type)) return "rejected:unauthorized"
        }
        if (!log.insert(e)) return "duplicate"
        if (e.type in MEMBERSHIP) {
            val why = applyMembership(membership, e)
            if (why != null) log.setStatus(e.id, "pending") else retryPending()
        }
        notify(e, fromPeer ?: "remote")
        return "new"
    }

    private fun retryPending() {
        for (p in log.events("pending")) {
            if (p.type !in MEMBERSHIP && membership.publicKey(p.origin) == null) continue
            log.delete(p.id)
            val raw = mapOf("body" to p.body, "signature" to p.signature,
                "relay" to mapOf("hops" to maxOf(0, p.hops - 1).toLong(), "received_from" to p.receivedFrom))
            doIngest(raw, p.receivedFrom)
        }
    }

    private fun notify(e: Event, source: String) { for (l in listeners) runCatching { l(e, source) } }

    companion object { val MEMBERSHIP = setOf("MEMBERSHIP_GRANTED", "MEMBERSHIP_REVOKED") }
}
