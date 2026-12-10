package org.nexus.core

import java.security.KeyFactory
import java.security.KeyPair
import java.security.KeyPairGenerator
import java.security.MessageDigest
import java.security.Signature
import java.security.spec.X509EncodedKeySpec

/** NEXUS protocol 1.0 envelope: build, validate and verify (Kotlin/JVM, Android-compatible API level 33+ for Ed25519). */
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
    private val ED25519_X509_PREFIX = hex("302a300506032b6570032100")

    fun hex(s: String): ByteArray = ByteArray(s.length / 2) { s.substring(it * 2, it * 2 + 2).toInt(16).toByte() }
    fun ByteArray.toHex(): String = joinToString("") { "%02x".format(it) }
    fun sha256(b: ByteArray): ByteArray = MessageDigest.getInstance("SHA-256").digest(b)

    fun nodeIdFromPublicKey(pubHex: String): String = sha256(hex(pubHex)).toHex().substring(0, 32)

    fun computeEventId(body: Map<String, Any?>): String =
        sha256(Json.canonical(body - "event_id").toByteArray(Charsets.UTF_8)).toHex().substring(0, 32)

    /** Structural validation identical in intent to validate_body() in envelope.py. Returns null if ok, else a reason code. */
    fun validate(body: Map<String, Any?>): String? {
        if (body.keys != BODY_FIELDS) return "malformed"
        val pv = body["protocol_version"] as? String ?: return "malformed"
        if (pv.substringBefore('.') != "1") return "unsupported_version"
        if (body["event_type"] !in EVENT_TYPES) return "unknown_type"
        if ((body["origin_node_id"] as? String)?.length != 32) return "malformed"
        for (k in listOf("author_seq", "logical_clock", "created_at", "hop_limit", "priority"))
            if ((body[k] as? Long ?: return "malformed") < 0) return "malformed"
        if ((body["author_seq"] as Long) < 1 || (body["hop_limit"] as Long) > MAX_HOP || (body["priority"] as Long) > 3) return "malformed"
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
        val pub = KeyFactory.getInstance("Ed25519").generatePublic(X509EncodedKeySpec(ED25519_X509_PREFIX + hex(publicKeyHex)))
        Signature.getInstance("Ed25519").run {
            initVerify(pub); update(Json.canonical(body).toByteArray(Charsets.UTF_8)); verify(hex(signatureHex))
        }
    } catch (e: Exception) { false }

    fun generateKeyPair(): KeyPair = KeyPairGenerator.getInstance("Ed25519").generateKeyPair()

    fun rawPublicKeyHex(kp: KeyPair): String = kp.public.encoded.takeLast(32).toByteArray().toHex()

    fun build(kp: KeyPair, eventType: String, payload: Map<String, Any?>, authorSeq: Long, logicalClock: Long,
              priority: Long = 1, hopLimit: Long = 8, createdAt: Long = System.currentTimeMillis(),
              refs: List<String> = emptyList()): Pair<Map<String, Any?>, String> {
        val unsigned = mapOf("protocol_version" to PROTOCOL_VERSION, "origin_node_id" to nodeIdFromPublicKey(rawPublicKeyHex(kp)),
            "author_seq" to authorSeq, "event_type" to eventType, "created_at" to createdAt, "logical_clock" to logicalClock,
            "priority" to priority, "hop_limit" to hopLimit, "expires_at" to null, "refs" to refs.distinct().sorted(), "payload" to payload)
        val body = unsigned + ("event_id" to computeEventId(unsigned))
        val sig = Signature.getInstance("Ed25519").run {
            initSign(kp.private); update(Json.canonical(body).toByteArray(Charsets.UTF_8)); sign()
        }
        return body to sig.toHex()
    }
}
