package org.nexus.core

import java.io.File
import java.nio.file.Files
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertTrue

/** Phase 3: discovery pacing and constant-cost log bookkeeping on phones. */
class MobileEfficiencyTest {
    @Test fun discoveryIsFastWhileAloneOrAfterAChange() {
        assertEquals(Pacing.FAST_MS, Pacing.beaconIntervalMs(connected = 0, msSinceChange = 10 * 60_000, foreground = true))
        assertEquals(Pacing.FAST_MS, Pacing.beaconIntervalMs(connected = 2, msSinceChange = 5_000, foreground = false))
    }

    @Test fun discoverySlowsDownOnceTheMeshIsStable() {
        assertEquals(Pacing.STABLE_MS, Pacing.beaconIntervalMs(connected = 2, msSinceChange = 2 * 60_000, foreground = true))
        assertEquals(Pacing.BACKGROUND_STABLE_MS, Pacing.beaconIntervalMs(connected = 2, msSinceChange = 2 * 60_000, foreground = false))
        // Alone in the background: still discoverable, but not every 2 s.
        assertTrue(Pacing.beaconIntervalMs(connected = 0, msSinceChange = 2 * 60_000, foreground = false) in 3_000..10_000)
    }

    @Test fun clocksAndUnsentCountSurviveARestart() {
        val dir = Files.createTempDirectory("nexus-mobile").toFile()
        try {
            val admin = Identity.generate()
            val group = GroupConfig("g-mobile", "Mobile", admin.publicKeyHex)
            val f = File(dir, "events.jsonl")
            val log = EventLog(f)
            val r = Replica(log, admin, group)
            val loc = Loc(12.98, 80.22, 10, "gps")
            repeat(50) { r.create("INCIDENT_CREATED", Payloads.incident("flooding", "SYNTHETIC $it", "", loc, 3, null, emptyList())) }
            assertEquals(50, log.countUnacked(admin.nodeId))
            val ids = log.events("applied").map { it.id }
            log.recordAcks("peer-1", ids.take(20))
            assertEquals(30, log.countUnacked(admin.nodeId))
            val lastLamport = log.events("applied").maxOf { it.lamport }

            val reopened = EventLog(f)                        // replay from disk
            assertEquals(30, reopened.countUnacked(admin.nodeId))
            val (seq, lamport) = reopened.nextLocalClocks(admin.nodeId)
            assertEquals(51L, seq)
            assertTrue(lamport > lastLamport, "Lamport clock continues after restart without scanning the log")
        } finally { dir.deleteRecursively() }
    }

    @Test fun bodiesLiveOnDiskAndStillVerify() {
        val dir = Files.createTempDirectory("nexus-spill").toFile()
        try {
            val admin = Identity.generate()
            val group = GroupConfig("g-spill", "Spill", admin.publicKeyHex)
            val f = File(dir, "events.jsonl")
            val r = Replica(EventLog(f), admin, group)
            val loc = Loc(13.0, 80.2, 10, "gps")
            val made = (1..30).map { r.create("INCIDENT_CREATED", Payloads.incident("flooding", "SYNTHETIC $it", "", loc, 2, null, emptyList())) }
            val reopened = EventLog(f)
            for (e in made) {
                val back = reopened.get(e.id)!!
                assertEquals(e.lamport, back.lamport)
                assertEquals("SYNTHETIC ${made.indexOf(e) + 1}", back.payload["title"])
                assertTrue(Envelope.verify(admin.publicKeyHex, back.body, back.signature), "body re-read from the journal still verifies")
            }
            // The fold reads bodies back on demand and sees every incident.
            assertEquals(30, GraphState.build(group, reopened.events("applied")).incidents.size)
        } finally { dir.deleteRecursively() }
    }

    @Test fun tornLastLineDoesNotSwallowTheNextOwnEvent() {
        val dir = Files.createTempDirectory("nexus-torn").toFile()
        try {
            val admin = Identity.generate()
            val group = GroupConfig("g-torn", "Torn", admin.publicKeyHex)
            val f = File(dir, "events.jsonl")
            val loc = Loc(13.0, 80.2, 10, "gps")
            Replica(EventLog(f), admin, group).create("INCIDENT_CREATED", Payloads.incident("flooding", "SYNTHETIC before", "", loc, 2, null, emptyList()))
            f.appendText("{\"op\":\"put\",\"e\":{\"body\":{\"event_id\"")   // crash mid-write of a received event
            val after = Replica(EventLog(f), admin, group)
                .create("INCIDENT_CREATED", Payloads.incident("flooding", "SYNTHETIC after", "", loc, 2, null, emptyList()))
            val replayed = EventLog(f)
            assertTrue(replayed.has(after.id), "own event written after a torn line survives the next restart")
            assertEquals(2, replayed.count())
        } finally { dir.deleteRecursively() }
    }
}
