package org.nexus.app

import android.Manifest
import android.annotation.SuppressLint
import android.bluetooth.BluetoothAdapter
import android.bluetooth.BluetoothClass
import android.bluetooth.BluetoothDevice
import android.bluetooth.BluetoothManager
import android.bluetooth.BluetoothSocket
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.content.pm.PackageManager
import android.os.Build
import androidx.core.content.ContextCompat
import org.nexus.core.BtAddress
import org.nexus.core.BtListener
import org.nexus.core.BtRadio
import org.nexus.core.BtSocket
import org.nexus.core.BtStatus
import org.nexus.core.Node
import org.nexus.core.RfcommTransport
import java.io.IOException
import java.util.UUID

data class PairedPhone(val name: String, val address: String, val chosen: Boolean, val note: String?, val linked: Boolean)
data class BluetoothView(val status: BtStatus = BtStatus.OFF, val detail: String? = null, val phones: List<PairedPhone> = emptyList())

/**
 * Android's side of [RfcommTransport]: paired phones only, over an authenticated and encrypted RFCOMM channel.
 * Pairing keeps strangers away from the handshake and hides its greeting. It does not decide who belongs to the
 * group: that is the handshake's and the membership's work, as on Wi-Fi (docs/TRANSPORT_ARCHITECTURE.md).
 */
@SuppressLint("MissingPermission") // used only while BluetoothLink.permitted(); if it is taken away, the SecurityException ends the link
private class AndroidRadio(private val adapter: BluetoothAdapter) : BtRadio {
    override fun socketTo(mac: String): BtSocket {
        val d = adapter.getRemoteDevice(mac)
        if (d.bondState != BluetoothDevice.BOND_BONDED) throw IOException("not paired with this phone any more")
        return Socket(d.createRfcommSocketToServiceRecord(SERVICE))
    }

    override fun listen(): BtListener {
        val s = adapter.listenUsingRfcommWithServiceRecord("NEXUS", SERVICE)
        return object : BtListener {
            override fun accept(): BtSocket = Socket(s.accept())
            override fun close() = s.close()
        }
    }

    private class Socket(private val s: BluetoothSocket) : BtSocket {
        override val mac: String = s.remoteDevice.address
        override val input get() = s.inputStream
        override val output get() = s.outputStream
        /** Android gives the same unclear error for every cause, so the message names the likely ones. */
        override fun connect() = try { s.connect() } catch (e: IOException) { throw IOException("no answer: out of range, or Bluetooth is off in NEXUS there", e) }
        override fun close() = s.close()
    }

    companion object {
        /** Identifies NEXUS among a phone's Bluetooth services. Must be the same in every version. */
        val SERVICE: UUID = UUID.fromString("6d5f1c52-3f0e-4c57-9a43-2f1b7a0c9e11")
    }
}

/** Bluetooth as the person switches it: runs the transport only while it is wanted, allowed and the radio is on. */
class BluetoothLink(private val ctx: Context, private val onRadioChange: () -> Unit) {
    private val adapter: BluetoothAdapter? = ctx.getSystemService(BluetoothManager::class.java)?.adapter
    private var node: Node? = null
    private var chosen: Set<String> = emptySet()
    private var transport: RfcommTransport? = null
    private var receiver: BroadcastReceiver? = null

    fun permitted() = Build.VERSION.SDK_INT < 31 ||
        ContextCompat.checkSelfPermission(ctx, Manifest.permission.BLUETOOTH_CONNECT) == PackageManager.PERMISSION_GRANTED
    fun radioOff() = adapter != null && !adapter.isEnabled

    @Synchronized fun start(n: Node, peers: Collection<String>) {
        if (node !== n) stop()
        node = n; chosen = peers.toSet()
        if (receiver == null) {
            val r = object : BroadcastReceiver() { override fun onReceive(c: Context, i: Intent) = onRadioChange() }
            // Exported, because the sender is the Bluetooth app and not the system itself. Other apps cannot send this action.
            ContextCompat.registerReceiver(ctx, r, IntentFilter(BluetoothAdapter.ACTION_STATE_CHANGED), ContextCompat.RECEIVER_EXPORTED)
            receiver = r
        }
        update()
    }

    @Synchronized fun stop() {
        receiver?.let { runCatching { ctx.unregisterReceiver(it) } }; receiver = null
        transport?.let { node?.removeTransport(it) }; transport = null
        node = null; chosen = emptySet()
    }

    /** Matches the transport to the switch, the permission and the radio. Call when one of them may have changed. */
    @Synchronized fun update() {
        val n = node ?: return
        val ready = adapter != null && adapter.isEnabled && permitted()
        val t = transport
        if (!ready) { t?.let(n::removeTransport); transport = null; return }
        if (t == null) transport = RfcommTransport(AndroidRadio(adapter!!)).also(n::addTransport)
        peers().filter { it.second }.forEach { n.addPeer(BtAddress.of(it.first.address)) }   // also phones paired since the last time
    }

    @Synchronized fun connect(address: String) { chosen = chosen + address; node?.addPeer(address) }

    /** Paired phones and tablets, and whether to call them: chosen before, or known to offer NEXUS. */
    @SuppressLint("MissingPermission")
    private fun peers(): List<Pair<BluetoothDevice, Boolean>> = runCatching {
        adapter!!.bondedDevices.map { d -> d to (BtAddress.of(d.address) in chosen || d.uuids?.any { it.uuid == AndroidRadio.SERVICE } == true) }
            .filter { (d, use) -> use || d.bluetoothClass?.let { it.majorDeviceClass == BluetoothClass.Device.Major.PHONE || it.deviceClass == TABLET } == true }
    }.getOrDefault(emptyList())

    @SuppressLint("MissingPermission")
    @Synchronized fun view(): BluetoothView {
        val n = node; val t = transport
        val status = BtStatus.of(n != null, adapter != null, permitted(), !radioOff(), t?.listenError)
        if (n == null || t == null) return BluetoothView(status)
        val open = n.peers()
        return BluetoothView(status, t.listenError, peers().map { (d, use) ->
            val a = BtAddress.of(d.address)
            val here = open.any { it.link.remoteAddress == a }
            val elsewhere = !here && n.peerAt(a)?.let { id -> open.any { it.peerId == id } } == true
            PairedPhone(d.name ?: "Unnamed phone", a, use, linked = here || elsewhere, note = when {
                here -> "connected over Bluetooth"
                elsewhere -> "connected over Wi-Fi"
                !use -> null
                else -> n.dialError(a)?.let { "last try: $it" } ?: "connecting…"
            })
        }.sortedWith(compareBy({ !it.linked }, { !it.chosen }, { it.name.lowercase() })))
    }

    private companion object { const val TABLET = 0x011C } // "computer, tablet"; Android has no name for it
}
