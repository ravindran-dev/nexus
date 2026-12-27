package org.nexus.core

import java.io.PipedInputStream
import java.io.PipedOutputStream
import java.util.concurrent.Executors
import java.util.concurrent.TimeUnit
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFailsWith
import kotlin.test.assertTrue

/** The handshake and encrypted framing run over any [Duplex], not only TCP sockets. */
class TransportTest {
    private class PipeDuplex(override val input: PipedInputStream, override val output: PipedOutputStream, override val remote: String) : Duplex {
        override fun setReadTimeout(ms: Int) {}
        override fun close() { runCatching { input.close() }; runCatching { output.close() } }
    }

    private fun pair(): Pair<Duplex, Duplex> {
        val aIn = PipedInputStream(1 shl 16); val bIn = PipedInputStream(1 shl 16)
        val aOut = PipedOutputStream(bIn); val bOut = PipedOutputStream(aIn)
        return PipeDuplex(aIn, aOut, "pipe:b") to PipeDuplex(bIn, bOut, "pipe:a")
    }

    @Test fun handshakeAndFramesWorkOverANonSocketCarrier() {
        val a = Identity.generate(); val b = Identity.generate()
        val (da, db) = pair()
        val pool = Executors.newFixedThreadPool(1)
        val responder = pool.submit<SecureLink> { SecureLink.handshake(db, b, "g-pipe", false, null, emptyMap(), { null }) }
        val la = SecureLink.handshake(da, a, "g-pipe", true, null, emptyMap(), { null })
        val lb = responder.get(10, TimeUnit.SECONDS)
        assertEquals(b.nodeId, la.peer.nodeId); assertEquals(a.nodeId, lb.peer.nodeId)
        la.send(mapOf("t" to "PING", "n" to 7L))
        assertEquals(7L, lb.recv()["n"])
        assertEquals("pipe:b", la.remoteAddress)
        la.close(); lb.close(); pool.shutdownNow()
    }

    @Test fun authorizationStillAppliesOnEveryCarrier() {
        val a = Identity.generate(); val b = Identity.generate()
        val (da, db) = pair()
        val pool = Executors.newFixedThreadPool(1)
        val responder = pool.submit<String> {
            // Node.attach closes the carrier when the handshake is refused; do the same here.
            runCatching { SecureLink.handshake(db, b, "g-pipe", false, null, emptyMap(), { "not an enrolled member of this group" }) }
                .exceptionOrNull()?.also { db.close() }?.message ?: "accepted"
        }
        assertFailsWith<Exception> { SecureLink.handshake(da, a, "g-pipe", true, null, emptyMap(), { null }).recv() }
        assertTrue(responder.get(10, TimeUnit.SECONDS).contains("not authorized"))
        pool.shutdownNow()
    }

    @Test fun tcpTransportOnlyClaimsHostPortAddresses() {
        val t = TcpTransport(0)
        assertTrue(t.handles("192.168.43.1:47800"))
        assertTrue(t.handles("[fe80::1]:47800") && t.handles("nexus-laptop.local:47800"))
        assertTrue(!t.handles("bt:00:11:22:33:44:55") && !t.handles("tcp://10.0.0.2:47800") && !t.handles("10.0.0.2"))
    }
}
