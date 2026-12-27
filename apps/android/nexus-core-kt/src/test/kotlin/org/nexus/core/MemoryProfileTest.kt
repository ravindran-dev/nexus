package org.nexus.core

import java.io.File
import java.nio.file.Files
import kotlin.test.Test
import kotlin.test.assertEquals

/**
 * Heap cost of the phone's event log and state fold at 1k / 10k / 100k events.
 *
 * Runs only when NEXUS_MEM_PROFILE is set (e.g. "1000,10000,100000"), because 100k signatures
 * take a while. Measured on the JVM, not ART: object layouts differ, so treat the numbers as an
 * estimate of the shape (bytes per event, growth), not a phone measurement. Results are written
 * to build/memory_profile_kotlin.json.
 */
class MemoryProfileTest {
    private fun usedMb(): Double {
        val rt = Runtime.getRuntime()
        repeat(4) { System.gc(); Thread.sleep(60) }
        return (rt.totalMemory() - rt.freeMemory()) / 1048576.0
    }

    private fun r1(x: Double) = Math.round(x * 10) / 10.0
    private fun r3(x: Double) = Math.round(x * 1000) / 1000.0

    private fun generate(f: File, n: Int, admin: Identity, group: GroupConfig) {
        val r = Replica(EventLog(f), admin, group)
        val loc = Loc(13.04, 80.23, 15, "gps")
        repeat(n) { r.create("INCIDENT_CREATED", Payloads.incident("flooding", "SYNTHETIC $it", "load test", loc, 3, 2, listOf(Need("boat", 1)))) }
    }

    @Test fun profile() {
        val sizes = System.getenv("NEXUS_MEM_PROFILE")?.split(",")?.mapNotNull { it.trim().toIntOrNull() }.orEmpty()
        if (sizes.isEmpty()) return
        val rows = ArrayList<Map<String, Any?>>()
        for (n in sizes) {
            val dir = Files.createTempDirectory("nexus-mem").toFile()
            try {
                val admin = Identity.generate()
                val group = GroupConfig("g-mem", "Memory profile (SYNTHETIC)", admin.publicKeyHex)
                val f = File(dir, "events.jsonl")
                generate(f, n, admin, group)          // own frame: nothing from it is reachable afterwards
                val base = usedMb()
                var t = System.nanoTime()
                val log = EventLog(f)                                  // what a phone does at app start
                val replayS = (System.nanoTime() - t) / 1e9
                val afterLog = usedMb()
                t = System.nanoTime()
                val g = GraphState.build(group, log.events("applied"))
                val foldS = (System.nanoTime() - t) / 1e9
                val afterFold = usedMb()
                assertEquals(n, g.incidents.size)
                t = System.nanoTime()
                val batch = log.missingFor(mapOf("vv" to emptyMap<String, Long>(), "extras" to emptyMap<String, Any>()), admin.nodeId)
                val missingS = (System.nanoTime() - t) / 1e9
                rows += mapOf(
                    "events" to n, "journal_bytes" to f.length(),
                    "heap_log_mb" to r1(afterLog - base), "heap_log_bytes_per_event" to Math.round((afterLog - base) * 1048576 / n),
                    "heap_state_mb" to r1(afterFold - afterLog), "replay_s" to r3(replayS), "fold_s" to r3(foldS),
                    "missing_for_first_batch_s" to r3(missingS), "first_batch" to batch.size)
                println("KOTLIN MEMORY ${rows.last()}")
                g.hashCode(); log.hashCode()
            } finally { dir.deleteRecursively() }
        }
        val out = File("build/memory_profile_kotlin.json")
        out.parentFile.mkdirs()
        // Plain JSON by hand: canonical (signed-content) JSON refuses floats on purpose.
        fun v(x: Any?) = if (x is String) "\"$x\"" else x.toString()
        val runs = rows.joinToString(",\n  ") { r -> r.entries.joinToString(", ", "{", "}") { "\"${it.key}\": ${v(it.value)}" } }
        out.writeText("{\"kind\": \"measured-local-jvm\", \"jvm\": \"${System.getProperty("java.version")}\", " +
            "\"max_heap_mb\": ${Runtime.getRuntime().maxMemory() / 1048576},\n \"runs\": [\n  $runs]}\n")
    }
}
