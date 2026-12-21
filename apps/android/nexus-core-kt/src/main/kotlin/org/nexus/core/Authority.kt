package org.nexus.core

/** Authority of events whose author's certificate has expired; same rules as
 *  core/nexus/security/authority.py. Trusted time is the newest administrator signature in the
 *  log, never this phone's clock, so replicas holding the same events agree.
 *
 *  - backdated: the author referenced an administrator event signed after its own expiry, so its
 *    claimed timestamp is false. Rejected.
 *  - uncertain: trusted time is past the author's expiry and no other member referenced this event
 *    (or a later one by the same author) before the expiry. Kept for review; privileged effects are
 *    held, never applied. */
object Authority {
    val PRIVILEGED = setOf("ASSIGNMENT_APPROVED", "ASSIGNMENT_CANCELLED", "CONFLICT_RESOLVED", "TOMBSTONE", "OBSERVATION_UNLINKED")
    private val MEMBERSHIP = setOf("MEMBERSHIP_GRANTED", "MEMBERSHIP_REVOKED")

    fun classify(group: GroupConfig, events: List<Event>, skewMs: Long = Membership.CLOCK_SKEW_MS): Map<String, Pair<String, String>> {
        val members = Membership(group)
        for (e in events.sortedWith(compareBy<Event>({ it.lamport }, { it.id }))) {
            try {
                if (e.type == "MEMBERSHIP_GRANTED") members.applyGrant(e.id, e.origin, e.payload)
                else if (e.type == "MEMBERSHIP_REVOKED") members.applyRevocation(e.origin, e.payload)
            } catch (x: Exception) { }
        }
        val admin = group.adminNodeId
        val byId = events.associateBy { it.id }
        val trustedNow = events.filter { it.origin == admin }.maxOfOrNull { it.createdAt }
        val expiry = members.certs.mapValues { it.value.validUntil + skewMs }
        val anchors = HashMap<String, Long>()
        for (x in events) for (r in x.refs) {
            val ref = byId[r] ?: continue
            val exp = expiry[ref.origin] ?: continue
            if (ref.origin != x.origin && x.createdAt <= exp && ref.seq > (anchors[ref.origin] ?: 0L)) anchors[ref.origin] = ref.seq
        }
        val out = HashMap<String, Pair<String, String>>()
        for ((origin, chain) in events.filter { it.type !in MEMBERSHIP && it.origin != admin }.groupBy { it.origin }) {
            val exp = expiry[origin] ?: continue
            val anchor = anchors[origin] ?: 0L
            var floor = 0L
            var latest: Long? = null
            for (e in chain.sortedBy { it.seq }) {
                for (r in e.refs) byId[r]?.let { if (it.origin == admin) floor = maxOf(floor, it.createdAt) }
                val t = e.createdAt
                when {
                    floor > exp -> out[e.id] = "backdated" to "references an administrator event signed after this author's certificate expired"
                    latest != null && t < latest - skewMs -> out[e.id] = "uncertain" to "timestamp runs backwards against the author's earlier events"
                    trustedNow != null && trustedNow > exp && e.seq > anchor ->
                        out[e.id] = "uncertain" to "author's certificate has expired and nothing signed before the expiry vouches for this event"
                }
                latest = if (latest == null) t else maxOf(latest, t)
            }
        }
        return out
    }
}
