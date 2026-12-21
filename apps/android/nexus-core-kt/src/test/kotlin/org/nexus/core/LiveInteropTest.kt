package org.nexus.core

import java.io.File
import java.net.ServerSocket
import java.net.URI
import java.net.http.HttpClient
import java.net.http.HttpRequest
import java.net.http.HttpResponse
import java.nio.file.Files
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertTrue

/**
 * End-to-end against a real Python node (`nexus up`), no mocks:
 * join request -> fingerprint check -> admin approval -> reports both ways -> road status,
 * then a second phone joins and the two phones keep syncing directly after the laptop is gone.
 */
class LiveInteropTest {
    private val repo = File(System.getProperty("nexus.repo") ?: ".")
    private val py = File(repo, ".venv/bin/nexus")
    private val http = HttpClient.newBuilder().version(HttpClient.Version.HTTP_1_1).build()

    private fun freePort() = ServerSocket(0).use { it.localPort }
    private fun get(url: String) = Json.parse(http.send(HttpRequest.newBuilder(URI(url)).build(), HttpResponse.BodyHandlers.ofString()).body())
    private fun post(url: String, body: Map<String, Any?> = emptyMap()) = postRaw(url, Json.canonical(body))
    private fun postRaw(url: String, json: String): Any? {
        val r = http.send(HttpRequest.newBuilder(URI(url)).header("Content-Type", "application/json")
            .POST(HttpRequest.BodyPublishers.ofString(json)).build(), HttpResponse.BodyHandlers.ofString())
        check(r.statusCode() in 200..299) { "POST $url -> ${r.statusCode()} ${r.body()}" }
        return Json.parse(r.body())
    }
    private var diag: () -> String = { "" }
    private fun waitFor(what: String, timeoutMs: Long = 20_000, f: () -> Boolean) {
        val end = System.currentTimeMillis() + timeoutMs
        while (System.currentTimeMillis() < end) { if (runCatching(f).getOrDefault(false)) return; Thread.sleep(200) }
        throw AssertionError("timed out waiting for: $what\n${diag()}")
    }

    @Test fun phoneJoinsLaptopAndMeshesWithAnotherPhone() {
        if (!py.canExecute()) { println("SKIP: ${py.path} not found"); return }
        val tmp = Files.createTempDirectory("nexus-live").toFile()
        val meshPort = freePort(); val apiPort = freePort()
        val api = "http://127.0.0.1:$apiPort"
        val laptop = ProcessBuilder(py.path, "up", "--data", File(tmp, "laptop").path, "--name", "Control Room",
            "--group", "Velachery Flood Response", "--port", "$meshPort", "--api-port", "$apiPort")
            .redirectErrorStream(true).redirectOutput(File(tmp, "laptop.log")).start()
        val phones = ArrayList<Node>()
        try {
            waitFor("python node API") { get("$api/api/status") is Map<*, *> }
            val code = (get("$api/api/join") as Map<*, *>)["code"] as String
            val (group, _) = JoinCode.parse(code)
            assertEquals("Control Room", group.adminName)

            // Phone A joins with the code (localhost instead of LAN addresses in the test).
            val a = Node(Identity.generate(), group, NodeConfig("Phone A", port = freePort(), discovery = false), File(tmp, "a"), listOf("127.0.0.1:$meshPort"))
            phones += a; a.start()
            diag = { "A peers=${a.peers().map { it.peerId.take(8) + "@" + it.address }} role=${a.replica.role} err=${a.lastError} stats=${a.replica.stats} events=${a.log.count()} pending=${a.log.count("pending")}\n" +
                "A summary=${a.log.summary()}\nlaptop sync=${runCatching { Json.canonical(get("$api/api/sync")) }.getOrElse { it.toString() }.take(1500)}\n" +
                "laptop sessions=${runCatching { Json.canonical(get("$api/api/peers")) }.getOrElse { it.toString() }.take(800)}\nlaptop log:\n" + File(tmp, "laptop.log").readText().takeLast(2500) }
            // The request appears at the handshake; name and platform follow in the phone's JOIN_REQUEST message.
            waitFor("join request on laptop") { ((get("$api/api/join") as Map<*, *>)["requests"] as List<*>).any { (it as Map<*, *>)["node_id"] == a.nodeId && it["platform"] == "android" } }
            val req = ((get("$api/api/join") as Map<*, *>)["requests"] as List<*>).map { it as Map<*, *> }.first { it["node_id"] == a.nodeId }
            assertEquals(a.identity.fingerprint, req["fingerprint"], "fingerprint shown to the admin must match the phone")
            assertEquals("android", req["platform"])
            assertEquals(null, a.replica.role, "nothing before approval")
            assertEquals(0, a.graph().incidents.size)

            post("$api/api/join/${a.nodeId}/approve", mapOf("role" to "rescue_volunteer", "display_name" to "Phone A"))
            waitFor("phone A enrolled") { a.replica.role == "rescue_volunteer" }

            // Phone -> laptop: a signed report is accepted by the Python validator and reducer.
            a.report("stranded_people", "Family of 4 on terrace, Vijaya Nagar", "Water at first floor", Loc(12.97921, 80.21913, 25, "gps"), 5, 4, listOf(Need("boat", 1)))
            waitFor("laptop sees phone report") { (get("$api/api/incidents") as List<*>).any { (it as Map<*, *>)["title"] == "Family of 4 on terrace, Vijaya Nagar" } }

            // Laptop -> phone.
            postRaw("$api/api/reports", """{"title":"Medical camp needs insulin","category":"medical","description":"","severity":4,"lat":12.9802,"lon":80.2201,"accuracy_m":30,"people_affected":null,"needs":[]}""")
            waitFor("phone sees laptop report") { a.graph().incidents.values.any { it.title == "Medical camp needs insulin" } }
            val laptopIncident = a.graph().incidents.values.first { it.title == "Medical camp needs insulin" }
            assertEquals("Control Room", a.nameOf(laptopIncident.createdBy))

            // Road status from the phone, with causal refs, reaches the laptop map.
            val seg = ((get("$api/api/map") as Map<*, *>)["graph"] as Map<*, *>)["segments"].let { (it as List<*>)[100] as Map<*, *> }["id"] as String
            a.reportRoad(seg, "flooded")
            waitFor("laptop map shows flooded road") { ((get("$api/api/map?graph=false") as Map<*, *>)["roads"] as Map<*, *>)[seg] == "flooded" }
            a.reportRoad(seg, "passable")
            waitFor("road updated without conflict") { ((get("$api/api/map?graph=false") as Map<*, *>)["roads"] as Map<*, *>)[seg] == "passable" }
            assertTrue((get("$api/api/conflicts") as List<*>).isEmpty(), "sequential updates must not conflict")

            // Phone status update and observation are accepted.
            a.observe(laptopIncident, "Saw the camp, 30 people waiting", "supports")
            a.setIncidentStatus(laptopIncident.id, "under_review")
            waitFor("laptop sees status") { ((get("$api/api/incidents/${laptopIncident.id}") as Map<*, *>)["incident"] as Map<*, *>).let { (it["status"] as Map<*, *>)["value"] == "under_review" } }

            // Phone B joins; then the laptop goes away and A <-> B keep syncing directly.
            val b = Node(Identity.generate(), group, NodeConfig("Phone B", port = freePort(), discovery = false), File(tmp, "b"),
                listOf("127.0.0.1:$meshPort", "127.0.0.1:${a.config.port}"))
            phones += b; b.start()
            waitFor("join request B") { ((get("$api/api/join") as Map<*, *>)["requests"] as List<*>).any { (it as Map<*, *>)["node_id"] == b.nodeId } }
            post("$api/api/join/${b.nodeId}/approve", mapOf("role" to "civilian_reporter", "display_name" to "Phone B"))
            waitFor("phone B enrolled and caught up") { b.replica.role == "civilian_reporter" && b.graph().incidents.size == 2 }
            try { waitFor("A and B linked directly", 30_000) { a.peers().any { it.peerId == b.nodeId } } }
            catch (e: AssertionError) { throw AssertionError("${e.message}\nA errors: ${a.linkErrors}\nB errors: ${b.linkErrors}\nA knows B: ${a.replica.membership.publicKey(b.nodeId) != null}; B knows A: ${b.replica.membership.publicKey(a.nodeId) != null}\nB peers: ${b.peers().map { it.peerId.take(8) }}") }

            laptop.destroy(); laptop.waitFor()
            waitFor("laptop gone") { a.peers().none { it.peerId == group.adminNodeId } }
            b.report("flooding", "Underpass flooded near station", "", Loc(12.98112, 80.21802, 40, "manual"), 3, null, emptyList())
            waitFor("phone A gets B's report with no laptop") { a.graph().incidents.values.any { it.title == "Underpass flooded near station" } }
            assertEquals(a.log.summary(), b.log.summary(), "both phones converge on the same event set")
            println("LIVE INTEROP OK: ${a.log.count()} events on each phone; A=${a.identity.fingerprint} B=${b.identity.fingerprint}")
        } finally {
            phones.forEach { it.stop() }
            laptop.destroy()
        }
    }

    @Test fun restartKeepsEventsAndIdentity() {
        val tmp = Files.createTempDirectory("nexus-log").toFile()
        val admin = Identity.generate()
        val group = GroupConfig("g1", "G", admin.publicKeyHex, "Admin")
        val n1 = Node(admin, group, NodeConfig("Admin", discovery = false), tmp)
        n1.report("fire", "Transformer fire", "", Loc(12.98, 80.22, 20, "gps"), 4, null, emptyList())
        val before = n1.log.summary()
        val n2 = Node(admin, group, NodeConfig("Admin", discovery = false), tmp)
        assertEquals(before, n2.log.summary())
        assertEquals("Transformer fire", n2.graph().incidents.values.single().title)
        val e = n2.report("fire", "Second", "", Loc(12.98, 80.22, 20, "gps"), 2, null, emptyList())
        assertEquals(2L, e.seq, "author_seq continues after restart")
    }
}
