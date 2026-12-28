package org.nexus.core

import java.io.Closeable
import java.io.InputStream
import java.io.OutputStream
import java.net.InetSocketAddress
import java.net.ServerSocket
import java.net.Socket

/**
 * A connected byte stream from any carrier. [SecureLink] authenticates the peer and encrypts every
 * frame on top of it, so a carrier is never trusted: it only moves bytes.
 * Mirrors the Transport contract of core/nexus/networking/transports.py.
 */
interface Duplex : Closeable {
    val input: InputStream
    val output: OutputStream
    /** Human-readable remote end, for diagnostics only (never used for trust decisions). */
    val remote: String
    /** Read timeout used during the handshake; 0 = none. A carrier without timeouts closes itself instead ([WatchdogDuplex]). */
    fun setReadTimeout(ms: Int)
}

/**
 * One way of reaching peers. Implemented: [TcpTransport] (Wi-Fi LAN, phone hotspot, and the IP link a
 * Wi-Fi Direct group provides once formed) and [RfcommTransport] (Bluetooth between paired phones). Not
 * implemented: Wi-Fi Direct groups, Wi-Fi Aware, Nearby Connections - each would yield a [Duplex] and reuse
 * the handshake and sync unchanged (docs/TRANSPORT_ARCHITECTURE.md).
 */
interface Transport {
    val name: String
    /** Longest pause between two attempts to reach an absent peer. */
    val maxBackoffMs: Long get() = 15_000L
    /** True if this transport can dial [address] (TCP: "host:port"). */
    fun handles(address: String): Boolean
    fun dial(address: String, timeoutMs: Int): Duplex
    /** Accepts inbound links until [close] is called, handing each to [onAccept]. Blocks. */
    fun serve(onAccept: (Duplex) -> Unit)
    fun close()
}

class SocketDuplex(val socket: Socket) : Duplex {
    init { runCatching { socket.tcpNoDelay = true } }
    override val input: InputStream get() = socket.getInputStream()
    override val output: OutputStream get() = socket.getOutputStream()
    override val remote: String get() = "${socket.inetAddress?.hostAddress}:${socket.port}"
    override fun setReadTimeout(ms: Int) { socket.soTimeout = ms }
    override fun close() = socket.close()
}

class TcpTransport(private val port: Int) : Transport {
    override val name = "tcp"
    @Volatile private var server: ServerSocket? = null
    @Volatile private var open = true

    /** "host:port" or "[ipv6]:port" only, so another carrier's address ("bt:00:11:...") is never dialled as TCP. */
    override fun handles(address: String): Boolean = HOST_PORT.matches(address)

    override fun dial(address: String, timeoutMs: Int): Duplex {
        val host = address.substringBeforeLast(':'); val p = address.substringAfterLast(':').toInt()
        val s = Socket()
        try { s.connect(InetSocketAddress(host, p), timeoutMs) } catch (e: Exception) { runCatching { s.close() }; throw e }
        return SocketDuplex(s)
    }

    override fun serve(onAccept: (Duplex) -> Unit) {
        val ss = ServerSocket().apply { reuseAddress = true; bind(InetSocketAddress(port)) }
        server = ss
        while (open) {
            val sock = try { ss.accept() } catch (e: Exception) { if (open) continue else return }
            onAccept(SocketDuplex(sock))
        }
    }

    override fun close() { open = false; runCatching { server?.close() } }

    companion object { private val HOST_PORT = Regex("^(\\[[0-9A-Fa-f:.]+]|[A-Za-z0-9.-]+):[0-9]{1,5}$") }
}
