package org.nexus.app

import android.app.Application
import android.content.Context
import android.content.Intent
import android.os.Build
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.launch
import org.nexus.core.GraphState
import org.nexus.core.GroupConfig
import org.nexus.core.Identity
import org.nexus.core.JoinCode
import org.nexus.core.Json
import org.nexus.core.Node
import org.nexus.core.NodeConfig
import java.io.File

data class PeerView(val id: String, val name: String, val address: String?)

/** Immutable snapshot for the UI, rebuilt (debounced) whenever the node changes. */
data class UiState(
    val group: GroupConfig? = null,
    val name: String = "",
    val nodeId: String = "",
    val fingerprint: String = "",
    val role: String? = null,
    val joinState: String = "",
    val peers: List<PeerView> = emptyList(),
    val graph: GraphState? = null,
    val events: Int = 0,
    val waitingToSend: Int = 0,
    val tick: Long = 0,
)

class NexusApp : Application() {
    override fun onCreate() { super.onCreate(); Engine.init(this) }
}

object Engine {
    private lateinit var ctx: Context
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Default)
    private val _state = MutableStateFlow(UiState())
    val state: StateFlow<UiState> = _state
    @Volatile var node: Node? = null; private set
    private lateinit var identity: Identity
    private var refreshJob: Job? = null
    private val cfgFile get() = File(ctx.filesDir, "node.json")

    fun init(app: Context) {
        ctx = app
        val cfg = readCfg()
        identity = (cfg["seed"] as? String)?.let { Identity.fromSeedHex(it) } ?: Identity.generate().also { writeCfg(cfg + ("seed" to it.seedHex())) }
        val g = (cfg["group"] as? Map<*, *>)?.let { GroupConfig.fromMap(it) }
        _state.value = UiState(group = g, name = cfg["name"] as? String ?: "", nodeId = identity.nodeId, fingerprint = identity.fingerprint)
        if (g != null) startNode(g, cfg["name"] as String, (cfg["peers"] as? List<*>).orEmpty().filterIsInstance<String>())
    }

    private fun readCfg(): Map<String, Any?> = runCatching { @Suppress("UNCHECKED_CAST") (Json.parse(cfgFile.readText()) as Map<String, Any?>) }.getOrDefault(emptyMap())
    private fun writeCfg(m: Map<String, Any?>) {
        val tmp = File(ctx.filesDir, "node.json.tmp"); tmp.writeText(Json.canonical(m)); tmp.renameTo(cfgFile)
    }

    /** Validate a join code and start this device's node; the admin then approves it. */
    fun join(code: String, name: String) {
        val (group, addrs) = JoinCode.parse(code)
        require(name.isNotBlank()) { "Enter a name for this device" }
        writeCfg(readCfg() + mapOf("group" to group.toMap(), "name" to name.trim().take(80), "peers" to addrs))
        File(ctx.filesDir, "data").deleteRecursively()
        startNode(group, name.trim().take(80), addrs)
    }

    private fun startNode(group: GroupConfig, name: String, peers: List<String>) {
        val n = Node(identity, group, NodeConfig(name, platform = "android", requestedRole = "rescue_volunteer"), File(ctx.filesDir, "data"), peers)
        node = n
        n.onChange { requestRefresh() }
        n.start()
        val i = Intent(ctx, NodeService::class.java)
        if (Build.VERSION.SDK_INT >= 26) ctx.startForegroundService(i) else ctx.startService(i)
        refresh()
        // Periodic refresh keeps "connected" and ages current even when nothing new arrives.
        scope.launch { while (node === n) { delay(3000); refresh() } }
    }

    /** Leave the group: stop the node and forget group data (the device identity is kept). */
    fun leave() {
        node?.stop(); node = null
        ctx.stopService(Intent(ctx, NodeService::class.java))
        writeCfg(readCfg() - setOf("group", "peers"))
        File(ctx.filesDir, "data").deleteRecursively()
        _state.value = UiState(name = _state.value.name, nodeId = identity.nodeId, fingerprint = identity.fingerprint)
    }

    fun addPeer(address: String) {
        val a = address.trim()
        require(Regex("^[0-9A-Za-z.\\-]+:[0-9]{2,5}$").matches(a)) { "Use host:port, e.g. 192.168.43.12:47800" }
        node?.addPeer(a)
        writeCfg(readCfg().let { it + ("peers" to ((it["peers"] as? List<*>).orEmpty() + a).distinct()) })
    }

    private fun requestRefresh() {
        if (refreshJob?.isActive == true) return
        refreshJob = scope.launch { delay(150); refresh() }
    }

    private fun refresh() {
        val n = node ?: return
        val g = n.graph()
        _state.value = UiState(
            group = n.group, name = n.config.displayName, nodeId = n.nodeId, fingerprint = identity.fingerprint,
            role = n.replica.role, joinState = n.joinState,
            peers = n.peers().map { PeerView(it.peerId, n.nameOf(it.peerId).let { nm -> if (nm == it.peerId.take(8)) it.peerName ?: nm else nm }, it.address) },
            graph = g, events = n.log.count(),
            waitingToSend = n.log.events("applied").count { it.origin == n.nodeId && n.deliveredTo(it) == 0 },
            tick = System.currentTimeMillis())
    }

    fun nameOf(id: String) = node?.nameOf(id) ?: id.take(8)

    /** Run a node action off the main thread; returns an error message or null. */
    suspend fun act(f: (Node) -> Unit): String? = kotlinx.coroutines.withContext(Dispatchers.IO) {
        val n = node ?: return@withContext "Not connected to a group"
        try { f(n); refresh(); null } catch (e: Exception) { e.message ?: e.javaClass.simpleName }
    }
}
