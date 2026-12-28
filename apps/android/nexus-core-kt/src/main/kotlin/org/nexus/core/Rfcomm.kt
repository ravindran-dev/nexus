package org.nexus.core

import java.io.Closeable
import java.io.IOException
import java.io.InputStream
import java.io.OutputStream
import java.net.SocketTimeoutException
import java.util.concurrent.ConcurrentHashMap
import java.util.concurrent.ScheduledFuture
import java.util.concurrent.ScheduledThreadPoolExecutor
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicBoolean

/** Bluetooth peers are written "bt:" + MAC in capitals. One spelling only, so one phone is one address. */
object BtAddress {
    private val MAC = Regex("^([0-9A-F]{2}:){5}[0-9A-F]{2}$")
    fun of(mac: String): String = mac.uppercase().let { require(MAC.matches(it)) { "not a Bluetooth address" }; "bt:$it" }
    /** The MAC in [address], or null when it is not a Bluetooth address. */
    fun mac(address: String): String? = address.takeIf { it.startsWith("bt:") }?.substring(3)?.takeIf { MAC.matches(it) }
}

/** The little that [RfcommTransport] needs from a phone's Bluetooth, so everything else is tested without a radio. */
interface BtRadio {
    /** A socket to a paired phone, not connected yet. */
    fun socketTo(mac: String): BtSocket
    fun listen(): BtListener
}

/** [close] from another thread must end a blocked [connect], read or write (BluetoothSocket promises this). */
interface BtSocket : Closeable {
    val mac: String
    val input: InputStream
    val output: OutputStream
    fun connect()
}

interface BtListener : Closeable { fun accept(): BtSocket }

/**
 * A [Duplex] for carriers without timeouts, such as BluetoothSocket. One shared timer closes the carrier when
 *  - the handshake is not finished in the time given to [setReadTimeout] (the whole of it, so a peer that
 *    sends one byte now and then cannot hold a thread), or
 *  - a single read or write has been stuck for [idleMs]. Peers send a heartbeat about every 3 s, so on a
 *    living link no read waits that long.
 * Closing ends the blocked call with an exception, so no thread is left hanging on a dead link.
 */
class WatchdogDuplex(private val source: InputStream, private val sink: OutputStream, override val remote: String,
                     idleMs: Long, private val onClose: () -> Unit) : Duplex {
    private val idleNs = TimeUnit.MILLISECONDS.toNanos(idleMs)
    private val closed = AtomicBoolean()
    @Volatile private var phaseEnds: Long? = null
    @Volatile private var readSince: Long? = null
    @Volatile private var writeSince: Long? = null
    @Volatile private var closeReason: String? = null
    private var next: ScheduledFuture<*>? = null

    init { watch() }

    override val input: InputStream = object : InputStream() {
        override fun read(): Int { val b = ByteArray(1); return if (read(b, 0, 1) < 0) -1 else b[0].toInt() and 0xff }
        override fun read(b: ByteArray, off: Int, len: Int): Int {
            if (len == 0) return 0
            readSince = System.nanoTime()
            try { return explained { source.read(b, off, len) } } finally { readSince = null }
        }
        override fun available() = source.available()
    }

    override val output: OutputStream = object : OutputStream() {
        override fun write(b: Int) = write(byteArrayOf(b.toByte()), 0, 1)
        /** In small pieces: a large batch on a slow link then counts as progress, not as stuck. */
        override fun write(b: ByteArray, off: Int, len: Int) {
            var at = off
            while (at < off + len) { val n = minOf(WRITE_PIECE, off + len - at); guarded { sink.write(b, at, n) }; at += n }
        }
        override fun flush() = guarded { sink.flush() }
        private fun guarded(f: () -> Unit) {
            writeSince = System.nanoTime()
            try { explained(f) } finally { writeSince = null }
        }
    }

    private fun <T> explained(f: () -> T): T =
        try { f() } catch (e: IOException) { throw closeReason?.let { SocketTimeoutException(it) } ?: e }

    @Synchronized override fun setReadTimeout(ms: Int) {
        phaseEnds = if (ms > 0) System.nanoTime() + TimeUnit.MILLISECONDS.toNanos(ms.toLong()) else null
        watch()
    }

    @Synchronized private fun watch() {
        next?.cancel(false)
        if (closed.get()) return
        val now = System.nanoTime()
        val left = listOfNotNull(idleNs, phaseEnds?.let { it - now }, readSince?.let { it + idleNs - now }, writeSince?.let { it + idleNs - now }).min()
        if (left > 0) { next = TIMER.schedule(::watch, left, TimeUnit.NANOSECONDS); return }
        closeReason = if (phaseEnds?.let { it - now <= 0 } == true) "handshake not finished in time" else "link silent for ${idleNs / 1_000_000_000} s"
        close()
    }

    override fun close() { if (closed.compareAndSet(false, true)) runCatching(onClose) }

    companion object {
        private const val WRITE_PIECE = 4096
        /** One thread for all links; it ends by itself when no link is open. */
        internal val TIMER = ScheduledThreadPoolExecutor(1) { r -> Thread(r, "nexus-watchdog").apply { isDaemon = true } }
            .apply { removeOnCancelPolicy = true; setKeepAliveTime(30, TimeUnit.SECONDS); allowCoreThreadTimeOut(true) }
    }
}

/**
 * Bluetooth Classic (RFCOMM) as a second carrier beside TCP. Like every carrier it is not trusted: pairing only
 * lets two phones exchange bytes, and [SecureLink] plus the group's membership decide who is let in.
 */
class RfcommTransport(private val radio: BtRadio, private val idleMs: Long = IDLE_MS, private val dialMs: Long = DIAL_MS,
                      private val relistenMs: Long = 5_000) : Transport {
    override val name = "bluetooth"
    /** Calling a phone that is not there keeps the radio busy for seconds, so retry less often than over Wi-Fi. */
    override val maxBackoffMs get() = 60_000L
    private val sockets = ConcurrentHashMap.newKeySet<BtSocket>()
    private val oneDial = Any()
    @Volatile private var listener: BtListener? = null
    @Volatile private var open = true
    /** Why this phone cannot be reached at the moment, or null while it is listening. */
    @Volatile var listenError: String? = null; private set

    override fun handles(address: String) = BtAddress.mac(address) != null

    /** Connecting has no timeout of its own and a radio calls one phone at a time, so calls queue and a slow one is
     *  cut off. The larger of [timeoutMs] and [dialMs] applies: Bluetooth alone needs about 5 s to give up. */
    override fun dial(address: String, timeoutMs: Int): Duplex {
        val mac = requireNotNull(BtAddress.mac(address)) { "not a Bluetooth address" }
        val limit = maxOf(timeoutMs.toLong(), dialMs)
        synchronized(oneDial) {
            val s = track(radio.socketTo(mac))
            val late = AtomicBoolean()
            val alarm = WatchdogDuplex.TIMER.schedule({ late.set(true); drop(s) }, limit, TimeUnit.MILLISECONDS)
            try { s.connect(); return duplex(s) }
            catch (e: Exception) { drop(s); throw if (late.get()) SocketTimeoutException("no answer within ${limit / 1000} s") else e }
            finally { alarm.cancel(false) }
        }
    }

    /** Listens until [close]. If the radio stops listening by itself, tries again every [relistenMs]. */
    override fun serve(onAccept: (Duplex) -> Unit) {
        while (open) {
            try {
                radio.listen().use { l ->
                    listener = l
                    if (open) listenError = null
                    while (open) { val s = l.accept(); onAccept(duplex(track(s))) }
                }
            } catch (e: Exception) { if (!open) return; listenError = e.message ?: e.javaClass.simpleName }
            try { Thread.sleep(relistenMs) } catch (e: InterruptedException) { return }
        }
    }

    override fun close() {
        open = false
        runCatching { listener?.close() }
        sockets.forEach(::drop)
    }

    private fun duplex(s: BtSocket) = WatchdogDuplex(s.input, s.output, BtAddress.of(s.mac), idleMs) { drop(s) }
    private fun drop(s: BtSocket) { sockets.remove(s); runCatching { s.close() } }
    /** Adds first and checks after, so a socket opened while [close] runs is closed too. */
    private fun track(s: BtSocket): BtSocket { sockets += s; if (!open) { drop(s); throw IOException("Bluetooth is turned off in NEXUS") }; return s }

    companion object {
        /** Longer than the 12 s after which the sync session itself gives up on a silent peer. */
        const val IDLE_MS = 20_000L
        const val DIAL_MS = 12_000L
    }
}

/** What the Bluetooth part of the app has to say. Decided in one place, so it can be tested without a phone. */
enum class BtStatus {
    OFF, NO_RADIO, NO_PERMISSION, RADIO_OFF, FAILED, ON;

    companion object {
        fun of(wanted: Boolean, hasRadio: Boolean, permitted: Boolean, radioOn: Boolean, listenError: String?): BtStatus = when {
            !hasRadio -> NO_RADIO
            !wanted -> OFF
            !permitted -> NO_PERMISSION
            !radioOn -> RADIO_OFF
            listenError != null -> FAILED
            else -> ON
        }
    }
}
