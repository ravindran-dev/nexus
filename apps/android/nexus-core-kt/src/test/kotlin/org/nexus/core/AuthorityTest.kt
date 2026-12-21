package org.nexus.core

import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFalse
import kotlin.test.assertNull
import kotlin.test.assertTrue

/** Kotlin twin of tests/test_authority.py and tests/test_membership_validity.py: certificate
 *  expiry decided from signed timestamps only, and expired-author handling. */
class AuthorityTest {
    private val day = 86_400_000L
    private val hour = 3_600_000L
    private val admin = Identity.generate()
    private val group = GroupConfig("g-test", "Test", admin.publicKeyHex)
    private var adminSeq = 0L
    private val now = System.currentTimeMillis()
    private val loc = Loc(13.0827, 80.2707, 10, "gps")

    private fun ev(id: Identity, type: String, payload: Map<String, Any?>, seq: Long, at: Long, refs: List<String> = emptyList()): Event {
        val (body, sig) = Envelope.build(id, type, payload, authorSeq = seq, logicalClock = if (id == admin) seq else 1_000 + seq,
            createdAt = at, refs = refs)
        assertNull(Envelope.validate(body))
        return Event(body, sig)
    }

    private fun grant(x: Identity, until: Long, role: String = "rescue_volunteer") = ev(admin, "MEMBERSHIP_GRANTED", mapOf(
        "group_id" to group.groupId, "node_id" to x.nodeId, "public_key" to x.publicKeyHex, "role" to role,
        "display_name" to "Field phone", "valid_from" to now - 30 * day, "valid_until" to until, "key_epoch" to 0L), ++adminSeq, now)

    private fun incident(x: Identity, seq: Long, at: Long, refs: List<String> = emptyList()) =
        ev(x, "INCIDENT_CREATED", Payloads.incident("flooding", "Water on road", "knee deep", loc, 3, null, emptyList()), seq, at, refs)

    private fun advert(at: Long, refs: List<String>) = ev(admin, "CAPABILITY_ADVERTISEMENT", mapOf("display_name" to "Admin",
        "platform" to "test", "transports" to listOf("none"), "agents" to emptyList<Any>(), "inference" to emptyList<Any>(),
        "battery_permille" to null), ++adminSeq, at, refs)

    @Test fun signedTimestampDecidesExpiry() {
        val x = Identity.generate(); val until = now - day
        val m = Membership(group)
        val g = grant(x, until)
        assertNull(m.applyGrant(g.id, g.origin, g.payload))
        assertNull(m.isValidAuthor(x.nodeId, 1, until + Membership.CLOCK_SKEW_MS - 1))
        assertEquals("certificate_expired", m.isValidAuthor(x.nodeId, 2, until + Membership.CLOCK_SKEW_MS + 1))
    }

    @Test fun validMemberIsUnaffected() {
        val x = Identity.generate()
        val evs = listOf(grant(x, now + day), incident(x, 1, now))
        assertTrue(Authority.classify(group, evs).isEmpty())
        assertEquals("valid", GraphState.build(group, evs).incidents[evs[1].id]!!.authority)
    }

    @Test fun unanchoredReportIsUncertainButKept() {
        val x = Identity.generate(); val until = now - day
        val e = incident(x, 1, until - hour)
        val st = GraphState.build(group, listOf(grant(x, until), e))
        assertEquals("uncertain", st.incidents[e.id]!!.authority)
    }

    @Test fun adminCheckpointBeforeExpiryAnchors() {
        val x = Identity.generate(); val until = now - day
        val e = incident(x, 1, until - 2 * hour)
        assertTrue(Authority.classify(group, listOf(grant(x, until), e, advert(until - hour, listOf(e.id)))).isEmpty())
        val late = advert(until + hour, listOf(e.id))
        assertEquals("uncertain", Authority.classify(group, listOf(grant(x, until), e, late))[e.id]!!.first)
    }

    @Test fun backdatedEventIsRejected() {
        val x = Identity.generate(); val until = now - day
        val later = advert(until + hour, emptyList())
        val e = incident(x, 1, until - hour, listOf(later.id))
        val st = GraphState.build(group, listOf(grant(x, until), later, e))
        assertFalse(e.id in st.incidents)
        assertTrue(st.rejected.contains(e.id to "backdated_after_expiry"))
    }

    @Test fun uncertainCoordinatorTombstoneIsHeld() {
        val x = Identity.generate(); val until = now - day
        val b = Identity.generate()
        val victim = incident(b, 1, now)
        val tomb = ev(x, "TOMBSTONE", mapOf("target_event_id" to victim.id, "reason" to "duplicate"), 1, until - hour)
        val st = GraphState.build(group, listOf(grant(x, until, "incident_coordinator"), grant(b, now + day), victim, tomb))
        assertTrue(victim.id in st.incidents)
        assertEquals("TOMBSTONE", st.authorityReview.single().type)
    }

    @Test fun classificationIsOrderIndependent() {
        val x = Identity.generate(); val b = Identity.generate(); val until = now - day
        val xs = (1L..5L).map { incident(x, it, until - (10 - it) * hour) }
        val evs = listOf(grant(x, until), grant(b, now + day)) + xs + incident(b, 1, until - 6 * hour, listOf(xs[2].id))
        val want = Authority.classify(group, evs)
        assertEquals(setOf(xs[3].id, xs[4].id), want.keys)
        val rnd = java.util.Random(7)
        repeat(5) { assertEquals(want, Authority.classify(group, evs.shuffled(rnd))) }
    }
}
