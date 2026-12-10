package org.nexus.core

import java.io.File
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFailsWith
import kotlin.test.assertFalse
import kotlin.test.assertNull
import kotlin.test.assertTrue

@Suppress("UNCHECKED_CAST")
class InteropTest {
    private val fixture = Json.parse(javaClass.getResource("/interop.json")!!.readText()) as Map<String, Any?>
    private val pub = fixture["public_key"] as String

    @Test fun pythonSignedEnvelopesVerifyInKotlin() {
        assertEquals(fixture["node_id"], Envelope.nodeIdFromPublicKey(pub))
        for (e in fixture["valid"] as List<Map<String, Any?>>) {
            val body = e["body"] as Map<String, Any?>
            assertNull(Envelope.validate(body), "structural validation")
            assertTrue(Envelope.verify(pub, body, e["signature"] as String), "signature must verify")
        }
    }

    @Test fun tamperedEnvelopesAreRejected() {
        for (t in fixture["tampered"] as List<Map<String, Any?>>) {
            val env = t["env"] as Map<String, Any?>
            val body = env["body"] as Map<String, Any?>
            val reason = Envelope.validate(body) ?: if (!Envelope.verify(pub, body, env["signature"] as String)) "bad_signature" else null
            assertEquals(t["reason"], reason)
        }
    }

    @Test fun canonicalFormMatchesPythonRules() {
        assertEquals("""{"a":[1,2,{"y":"ப","z":null}],"b":1}""", Json.canonical(Json.parse("""{ "b": 1, "a": [1, 2, {"z": null, "y": "ப"}] }""")))
        assertEquals("\"\\u0001\\t\\n\\\\\\\"/\"", Json.canonical("\u0001\t\n\\\"/"))
        assertFailsWith<JsonException> { Json.canonical(mapOf("x" to 1.5)) }
        assertFailsWith<JsonException> { Json.canonical(9007199254740993L) }
    }

    @Test fun kotlinSignedEnvelopeForPython() {
        val kp = Envelope.generateKeyPair()
        val (body, sig) = Envelope.build(kp, "SECURITY_ALERT",
            mapOf("kind" to "flooding", "subject_node_id" to null, "detail" to "signed on JVM · தமிழ்", "evidence_event_ids" to emptyList<String>()),
            authorSeq = 1, logicalClock = 1)
        assertNull(Envelope.validate(body))
        assertTrue(Envelope.verify(Envelope.rawPublicKeyHex(kp), body, sig))
        assertFalse(Envelope.verify(pub, body, sig))
        val out = System.getProperty("nexus.interopOut")
        if (out != null) File(out).apply { parentFile.mkdirs() }.writeText(
            Json.canonical(mapOf("public_key" to Envelope.rawPublicKeyHex(kp), "envelope" to mapOf("body" to body, "signature" to sig))))
    }
}
