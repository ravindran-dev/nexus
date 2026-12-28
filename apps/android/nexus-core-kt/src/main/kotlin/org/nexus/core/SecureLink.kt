package org.nexus.core

import org.nexus.core.Crypto.toHex
import java.io.DataInputStream
import java.io.DataOutputStream
import java.io.FilterInputStream
import java.io.InputStream
import java.net.Socket

class HandshakeException(msg: String) : Exception(msg)

data class PeerInfo(val nodeId: String, val publicKey: String, val caps: Map<*, *>, val cert: Any?)

/**
 * Authenticated, encrypted link - byte-compatible with networking/secure_channel.py:
 *   HELLO both ways (canonical JSON, 4-byte big-endian length frames)
 *   T = SHA-256(canonical(HELLO_I) || canonical(HELLO_R))
 *   AUTH sig = Ed25519("nexus-auth-v1|" + I|R + "|" + T)
 *   HKDF-SHA256(X25519, salt=T, info="nexus-link-v1") -> k_i2r || k_r2i
 *   frames: ChaCha20-Poly1305, nonce = 0^4 || counter_be64, carrying JSON objects.
 */
class SecureLink private constructor(private val carrier: Duplex, private val heard: Heard, private val inp: DataInputStream, private val out: DataOutputStream,
                                     sendKey: ByteArray, recvKey: ByteArray, val peer: PeerInfo, val initiator: Boolean) {
    private val tx = Crypto.Aead(sendKey)
    private val rx = Crypto.Aead(recvKey)
    private var txCtr = 0L
    private var rxCtr = 0L
    @Volatile var closed = false; private set
    val remoteAddress: String get() = carrier.remote
    /** When the last byte arrived (System.nanoTime), also in the middle of a message. */
    val lastHeard: Long get() = heard.at
    @Volatile private var messageSince: Long? = null
    /** How long the message that is arriving now has been under way; 0 between messages. */
    fun messageAgeNs(): Long = messageSince?.let { System.nanoTime() - it } ?: 0

    fun send(obj: Map<String, Any?>) {
        val data = Json.canonical(obj).toByteArray(Charsets.UTF_8)
        synchronized(out) {
            val ct = tx.seal(txCtr++, data)
            writeFrame(out, ct)
        }
    }

    fun recv(): Map<*, *> {
        val n = frameSize(inp)
        messageSince = System.nanoTime()
        val ct = ByteArray(n)
        try { inp.readFully(ct) } finally { messageSince = null }
        val pt = rx.open(rxCtr++, ct)
        return Json.parse(String(pt, Charsets.UTF_8)) as? Map<*, *> ?: throw HandshakeException("link message must be an object")
    }

    fun close() { if (!closed) { closed = true; runCatching { carrier.close() } } }

    /** Notes when bytes arrive. */
    private class Heard(source: InputStream) : FilterInputStream(source) {
        @Volatile var at = System.nanoTime(); private set
        override fun read(): Int = super.read().also { if (it >= 0) at = System.nanoTime() }
        override fun read(b: ByteArray, off: Int, len: Int): Int = super.read(b, off, len).also { if (it > 0) at = System.nanoTime() }
    }

    companion object {
        const val MAX_FRAME = 512 * 1024
        const val TIMEOUT_MS = 10_000

        fun writeFrame(out: DataOutputStream, data: ByteArray) {
            require(data.size <= MAX_FRAME) { "frame too large" }
            out.writeInt(data.size); out.write(data); out.flush()
        }

        private fun frameSize(inp: DataInputStream): Int =
            inp.readInt().also { if (it <= 0 || it > MAX_FRAME) throw HandshakeException("frame size $it out of range") }

        fun readFrame(inp: DataInputStream): ByteArray = ByteArray(frameSize(inp)).also { inp.readFully(it) }

        fun handshake(socket: Socket, identity: Identity, groupId: String, initiator: Boolean, cert: Any?,
                      caps: Map<String, Any?>, authorize: (PeerInfo) -> String?): SecureLink =
            handshake(SocketDuplex(socket), identity, groupId, initiator, cert, caps, authorize)

        /** Runs the handshake on any connected carrier. `authorize` returns null to accept or a reason to refuse. */
        fun handshake(link: Duplex, identity: Identity, groupId: String, initiator: Boolean, cert: Any?,
                      caps: Map<String, Any?>, authorize: (PeerInfo) -> String?): SecureLink {
            link.setReadTimeout(TIMEOUT_MS)
            val heard = Heard(link.input)
            val inp = DataInputStream(heard.buffered())
            val out = DataOutputStream(link.output.buffered())
            val eph = Crypto.X25519Key()
            val hello = mapOf("type" to "HELLO", "protocol_version" to Envelope.PROTOCOL_VERSION, "group_id" to groupId,
                "node_id" to identity.nodeId, "public_key" to identity.publicKeyHex, "eph" to eph.publicHex,
                "nonce" to Crypto.randomBytes(16).toHex(), "caps" to caps, "cert" to cert)
            val helloBytes = Json.canonical(hello).toByteArray(Charsets.UTF_8)
            writeFrame(out, helloBytes)
            val peerHello = try { Json.parse(String(readFrame(inp), Charsets.UTF_8)) as Map<*, *> } catch (e: Exception) { throw HandshakeException("malformed HELLO") }
            val peerPub = peerHello["public_key"] as? String ?: throw HandshakeException("malformed HELLO")
            val peerEph = try { Crypto.hex(peerHello["eph"] as String) } catch (e: Exception) { throw HandshakeException("malformed HELLO") }
            if (peerHello["type"] != "HELLO" || Crypto.hex(peerPub).size != 32 || peerEph.size != 32) throw HandshakeException("malformed HELLO")
            if ((peerHello["protocol_version"] as? String)?.substringBefore('.') != "1") throw HandshakeException("incompatible protocol version")
            if (peerHello["group_id"] != groupId) throw HandshakeException("different group")
            if (Identity.nodeIdOf(peerPub) != peerHello["node_id"]) throw HandshakeException("node id does not match public key")
            if (peerHello["node_id"] == identity.nodeId) throw HandshakeException("connected to self")

            // Transcript over the canonical form of each HELLO (the peer's re-encoded canonically, as Python does).
            val peerBytes = Json.canonical(peerHello).toByteArray(Charsets.UTF_8)
            val transcript = Crypto.sha256(if (initiator) helloBytes + peerBytes else peerBytes + helloBytes)
            val (myTag, peerTag) = if (initiator) "I" to "R" else "R" to "I"
            val sig = identity.sign("nexus-auth-v1|$myTag|".toByteArray() + transcript).toHex()
            writeFrame(out, Json.canonical(mapOf("type" to "AUTH", "sig" to sig)).toByteArray())
            val auth = Json.parse(String(readFrame(inp), Charsets.UTF_8)) as? Map<*, *>
            if (auth == null || !Crypto.verify(peerPub, "nexus-auth-v1|$peerTag|".toByteArray() + transcript, auth["sig"] as? String ?: ""))
                throw HandshakeException("peer failed to prove key possession")

            val peer = PeerInfo(peerHello["node_id"] as String, peerPub, peerHello["caps"] as? Map<*, *> ?: emptyMap<String, Any>(), peerHello["cert"])
            authorize(peer)?.let { throw HandshakeException("peer not authorized: $it") }
            val okm = Crypto.hkdf(eph.agree(peerEph), transcript, "nexus-link-v1".toByteArray(), 64)
            val kI2R = okm.copyOfRange(0, 32); val kR2I = okm.copyOfRange(32, 64)
            link.setReadTimeout(0)
            return if (initiator) SecureLink(link, heard, inp, out, kI2R, kR2I, peer, true) else SecureLink(link, heard, inp, out, kR2I, kI2R, peer, false)
        }
    }
}
