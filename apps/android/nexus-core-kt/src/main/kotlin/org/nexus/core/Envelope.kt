package org.nexus.core

import org.nexus.core.Crypto.toHex

/** NEXUS protocol 1.0 envelope: build, validate and verify. Mirrors core/nexus/protocol/envelope.py. */
object Envelope {
    const val PROTOCOL_VERSION = "1.0"
    const val MAX_PAYLOAD = 16 * 1024
    const val MAX_ENVELOPE = 24 * 1024
    const val MAX_HOP = 16
    val BODY_FIELDS = setOf("protocol_version", "event_id", "origin_node_id", "author_seq", "event_type", "created_at",
        "logical_clock", "priority", "hop_limit", "expires_at", "refs", "payload")
    val EVENT_TYPES = setOf("MEMBERSHIP_GRANTED", "MEMBERSHIP_REVOKED", "CAPABILITY_ADVERTISEMENT", "INCIDENT_CREATED",
        "INCIDENT_UPDATED", "INCIDENT_OBSERVATION", "OBSERVATION_LINKED", "OBSERVATION_UNLINKED", "RESOURCE_ADVERTISEMENT",
        "RESOURCE_UPDATED", "ROAD_STATUS", "ASSIGNMENT_PROPOSED", "ASSIGNMENT_APPROVED", "ASSIGNMENT_CANCELLED",
        "CONFLICT_RESOLVED", "TOMBSTONE", "SECURITY_ALERT")

    fun nodeIdFromPublicKey(pubHex: String): String = Identity.nodeIdOf(pubHex)

    fun computeEventId(body: Map<String, Any?>): String =
        Crypto.sha256(Json.canonical(body - "event_id").toByteArray(Charsets.UTF_8)).toHex().substring(0, 32)

    /** Structural validation identical to validate_body() in envelope.py. Returns null if ok, else the reason code. */
    fun validate(body: Map<String, Any?>): String? {
        if (body.keys != BODY_FIELDS) return "malformed"
        val pv = body["protocol_version"] as? String ?: return "unsupported_version"
        if (pv.substringBefore('.') != "1") return "unsupported_version"
        if (body["event_type"] !in EVENT_TYPES) return "unknown_type"
        if ((body["origin_node_id"] as? String)?.length != 32) return "malformed"
        for (k in listOf("author_seq", "logical_clock", "created_at", "hop_limit", "priority"))
            if ((body[k] as? Long ?: return "malformed") < 0) return "malformed"
        if ((body["author_seq"] as Long) < 1 || (body["hop_limit"] as Long) > MAX_HOP || (body["priority"] as Long) > 3) return "malformed"
        val exp = body["expires_at"]
        if (exp != null && (exp !is Long || exp < body["created_at"] as Long)) return "malformed"
        val refs = body["refs"] as? List<*> ?: return "malformed"
        if (refs.size > 32 || refs.any { (it as? String)?.length != 32 }) return "malformed"
        val payload = body["payload"] as? Map<*, *> ?: return "malformed"
        try {
            if (Json.canonical(payload).toByteArray().size > MAX_PAYLOAD) return "oversized"
            if (Json.canonical(body).toByteArray().size > MAX_ENVELOPE) return "oversized"
        } catch (e: JsonException) { return "malformed" }
        if (computeEventId(body) != body["event_id"]) return "bad_event_id"
        return null
    }

    fun verify(publicKeyHex: String, body: Map<String, Any?>, signatureHex: String): Boolean = try {
        Crypto.verify(publicKeyHex, Json.canonical(body).toByteArray(Charsets.UTF_8), signatureHex)
    } catch (e: JsonException) { false }

    fun generateKeyPair(): Identity = Identity.generate()
    fun rawPublicKeyHex(id: Identity): String = id.publicKeyHex

    fun build(id: Identity, eventType: String, payload: Map<String, Any?>, authorSeq: Long, logicalClock: Long,
              priority: Long = 1, hopLimit: Long = 8, createdAt: Long = System.currentTimeMillis(),
              refs: List<String> = emptyList()): Pair<Map<String, Any?>, String> {
        val unsigned = mapOf("protocol_version" to PROTOCOL_VERSION, "origin_node_id" to id.nodeId,
            "author_seq" to authorSeq, "event_type" to eventType, "created_at" to createdAt, "logical_clock" to logicalClock,
            "priority" to priority, "hop_limit" to hopLimit, "expires_at" to null, "refs" to refs.distinct().sorted(), "payload" to payload)
        val body = unsigned + ("event_id" to computeEventId(unsigned))
        validate(body)?.let { throw IllegalArgumentException("invalid envelope: $it") }
        return body to id.sign(Json.canonical(body).toByteArray(Charsets.UTF_8)).toHex()
    }
}

/** A stored/relayed event: signed body + per-hop relay metadata (never signed). */
class Event(val body: Map<String, Any?>, val signature: String, var hops: Int = 0, var receivedFrom: String? = null,
            var receivedAt: Long? = null, var status: String = "applied") {
    val id get() = body["event_id"] as String
    val origin get() = body["origin_node_id"] as String
    val seq get() = body["author_seq"] as Long
    val type get() = body["event_type"] as String
    val lamport get() = body["logical_clock"] as Long
    val priority get() = body["priority"] as Long
    val hopLimit get() = body["hop_limit"] as Long
    val createdAt get() = body["created_at"] as Long
    val expiresAt get() = body["expires_at"] as Long?
    @Suppress("UNCHECKED_CAST") val payload get() = body["payload"] as Map<String, Any?>
    @Suppress("UNCHECKED_CAST") val refs get() = body["refs"] as List<String>

    fun wire(): Map<String, Any?> = mapOf("body" to body, "signature" to signature,
        "relay" to mapOf("hops" to hops.toLong(), "received_from" to receivedFrom, "received_at" to receivedAt))

    companion object {
        class Bad(val code: String) : Exception(code)
        private val SIG = Regex("^[0-9a-f]{128}$")
        /** Parse and structurally validate an untrusted envelope (Envelope.from_dict). Signature is NOT checked here. */
        @Suppress("UNCHECKED_CAST")
        fun fromWire(d: Any?): Event {
            val m = d as? Map<String, Any?> ?: throw Bad("malformed")
            val body = m["body"] as? Map<String, Any?> ?: throw Bad("malformed")
            val sig = m["signature"] as? String ?: throw Bad("malformed")
            if (!SIG.matches(sig)) throw Bad("malformed")
            val relay = m["relay"] as? Map<String, Any?>
            val hops = (relay?.get("hops") ?: 0L) as? Long ?: throw Bad("bad_relay")
            if (hops < 0 || hops > 255) throw Bad("bad_relay")
            Envelope.validate(body)?.let { throw Bad(it) }
            return Event(body, sig, hops.toInt(), relay?.get("received_from") as? String, relay?.get("received_at") as? Long)
        }
    }
}
