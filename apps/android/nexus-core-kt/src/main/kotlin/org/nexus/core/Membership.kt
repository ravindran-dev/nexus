package org.nexus.core

object Roles {
    const val ADMIN = "administrator"
    val ALL = listOf("civilian_reporter", "rescue_volunteer", "authorized_responder", "incident_coordinator", "observer", ADMIN)
    private val REPORT = setOf("INCIDENT_CREATED", "INCIDENT_OBSERVATION", "CAPABILITY_ADVERTISEMENT", "SECURITY_ALERT", "ROAD_STATUS")
    private val FIELD = REPORT + setOf("RESOURCE_ADVERTISEMENT", "RESOURCE_UPDATED", "INCIDENT_UPDATED", "OBSERVATION_LINKED")
    private val RESPONDER = FIELD + setOf("ASSIGNMENT_PROPOSED", "OBSERVATION_UNLINKED")
    private val COORD = RESPONDER + setOf("ASSIGNMENT_APPROVED", "ASSIGNMENT_CANCELLED", "CONFLICT_RESOLVED", "TOMBSTONE")
    private val PERMS = mapOf(
        "observer" to setOf("CAPABILITY_ADVERTISEMENT", "SECURITY_ALERT"), "civilian_reporter" to REPORT,
        "rescue_volunteer" to FIELD, "authorized_responder" to RESPONDER, "incident_coordinator" to COORD,
        ADMIN to COORD + setOf("MEMBERSHIP_GRANTED", "MEMBERSHIP_REVOKED"))
    private val RESTRICTED_STATUSES = setOf("resolved", "assigned", "corroborated", "disputed")
    val COORD_ROLES = setOf("incident_coordinator", ADMIN)

    fun canEmit(role: String?, type: String) = role != null && type in (PERMS[role] ?: emptySet())
    fun canSetStatus(role: String?, status: String) =
        status !in RESTRICTED_STATUSES || role in setOf("authorized_responder", "incident_coordinator", ADMIN)
    fun pretty(role: String?) = role?.replace('_', ' ') ?: "not enrolled"
}

data class Cert(val nodeId: String, val publicKey: String, val role: String, val displayName: String,
                val validFrom: Long, val validUntil: Long, val grantEventId: String)

/** Who belongs to the group, derived from admin-signed membership events (membership.py). */
class Membership(val group: GroupConfig) {
    val certs = LinkedHashMap<String, Cert>()
    val revoked = HashMap<String, Long>()
    init {
        certs[group.adminNodeId] = Cert(group.adminNodeId, group.adminPublicKey, Roles.ADMIN, group.adminName, 0, Json.MAX_SAFE, "genesis")
    }
    fun publicKey(nodeId: String) = certs[nodeId]?.publicKey
    fun roleOf(nodeId: String) = certs[nodeId]?.role
    fun nameOf(nodeId: String) = certs[nodeId]?.displayName

    /** Same rule as membership.py: [createdAt] is the event's signed timestamp, so every replica
     *  agrees. Only expiry is checked; valid_from is not, so a phone whose clock runs behind
     *  keeps its reports. */
    fun isValidAuthor(nodeId: String, seq: Long, createdAt: Long): String? {
        val c = certs[nodeId] ?: return "unknown_author"
        revoked[nodeId]?.let { if (seq > it) return "revoked_author" }
        if (createdAt > c.validUntil + CLOCK_SKEW_MS) return "certificate_expired"
        return null
    }

    fun expiresAt(nodeId: String) = certs[nodeId]?.validUntil

    companion object { const val CLOCK_SKEW_MS = 300_000L }

    fun applyGrant(eventId: String, origin: String, p: Map<String, Any?>): String? {
        if (origin != group.adminNodeId) return "grant_not_from_admin"
        if (p["group_id"] != group.groupId) return "wrong_group"
        val pub = p["public_key"] as String; val nid = p["node_id"] as String
        if (Identity.nodeIdOf(pub) != nid) return "node_id_key_mismatch"
        val existing = certs[nid]
        if (existing != null && existing.publicKey != pub) return "conflicting_key"
        if (existing?.grantEventId == "genesis") return "cannot_regrant_admin"
        certs[nid] = Cert(nid, pub, p["role"] as String, p["display_name"] as String, p["valid_from"] as Long, p["valid_until"] as Long, eventId)
        return null
    }

    fun applyRevocation(origin: String, p: Map<String, Any?>): String? {
        if (origin != group.adminNodeId) return "revocation_not_from_admin"
        val nid = p["node_id"] as String
        if (nid == group.adminNodeId) return "cannot_revoke_admin"
        val max = p["max_valid_seq"] as Long
        revoked[nid] = revoked[nid]?.let { minOf(it, max) } ?: max
        return null
    }
}

/** Payload checks for the fields this node relies on. Laptops run the full pydantic schema;
 *  here a malformed payload must never crash ingest or the reducer. */
object Schemas {
    private fun Map<String, Any?>.str(k: String, max: Int = 2000, min: Int = 0) = (this[k] as? String)?.let { it.length in min..max } == true
    private fun Map<String, Any?>.int(k: String) = this[k] is Long
    private fun loc(v: Any?) = (v as? Map<*, *>)?.let { it["lat_e7"] is Long && it["lon_e7"] is Long && it["accuracy_m"] is Long && it["source"] is String } == true

    fun valid(type: String, p: Map<String, Any?>): Boolean = try {
        when (type) {
            "MEMBERSHIP_GRANTED" -> p.str("group_id", 64, 1) && p.str("node_id", 32, 32) && p.str("public_key", 64, 64) &&
                p["role"] in Roles.ALL && p.str("display_name", 120) && p.int("valid_from") && p.int("valid_until")
            "MEMBERSHIP_REVOKED" -> p.str("group_id", 64, 1) && p.str("node_id", 32, 32) && p.int("max_valid_seq")
            "INCIDENT_CREATED" -> p.str("category", 40, 1) && p.str("title", 120, 1) && p.str("description") && loc(p["location"]) &&
                (p["severity"] as? Long)?.let { it in 1..5 } == true && p.int("observed_at") && p["needs"] is List<*>
            "INCIDENT_UPDATED" -> p.str("incident_id", 32, 32)
            "INCIDENT_OBSERVATION" -> p.str("category", 40, 1) && p.str("description") && loc(p["location"]) && p.int("observed_at")
            "RESOURCE_ADVERTISEMENT" -> p.str("resource_id", 64, 1) && p.str("resource_type", 40, 1) && p.str("name", 120) &&
                p.int("capacity") && p["available"] is Boolean && loc(p["location"])
            "RESOURCE_UPDATED" -> p.str("resource_id", 64, 1) && (p["location"] == null || loc(p["location"]))
            "ROAD_STATUS" -> p.str("segment_id", 64, 1) && p["status"] in setOf("blocked", "flooded", "passable", "unknown") && p.int("observed_at")
            "ASSIGNMENT_APPROVED" -> p.str("assignment_id", 64, 1) && p.str("incident_id", 32, 32) && p.str("resource_id", 64, 1) && p.int("units")
            "ASSIGNMENT_CANCELLED" -> p.str("assignment_id", 64, 1)
            else -> true
        }
    } catch (e: Exception) { false }
}
