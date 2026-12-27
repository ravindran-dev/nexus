@file:OptIn(androidx.compose.foundation.layout.ExperimentalLayoutApi::class)

package org.nexus.app

import androidx.compose.ui.res.painterResource
import androidx.compose.foundation.Image
import android.Manifest
import android.annotation.SuppressLint
import android.content.Context
import android.content.pm.PackageManager
import android.location.Location
import android.location.LocationManager
import android.os.Build
import android.os.Bundle
import android.os.CancellationSignal
import androidx.activity.ComponentActivity
import androidx.activity.compose.BackHandler
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.outlined.Devices
import androidx.compose.material.icons.outlined.List
import androidx.compose.material.icons.outlined.Map
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalClipboardManager
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.core.content.ContextCompat
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import com.journeyapps.barcodescanner.ScanContract
import com.journeyapps.barcodescanner.ScanOptions
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import org.nexus.core.BtStatus
import org.nexus.core.Incident
import org.nexus.core.Loc
import org.nexus.core.Need
import org.nexus.core.Roles

// ---------------------------------------------------------------- theme
object C {
    val bg = Color(0xFF070B14); val surface = Color(0xFF0E1524); val surface2 = Color(0xFF131C2E); val border = Color(0xFF1E2A40)
    val text = Color(0xFFE6EDF7); val text2 = Color(0xFFB4C0D3); val muted = Color(0xFF8B97AD)
    val teal = Color(0xFF2EE6C5); val red = Color(0xFFFF5A67); val amber = Color(0xFFFFB547); val blue = Color(0xFF5AA9FF); val green = Color(0xFF3DDC84)
}
private val scheme = darkColorScheme(primary = C.teal, onPrimary = Color(0xFF04201B), background = C.bg, surface = C.surface,
    onSurface = C.text, onBackground = C.text, surfaceVariant = C.surface2, outline = C.border, error = C.red)

val CATS = listOf("stranded_people" to "Stranded people", "flooding" to "Flooding", "medical" to "Medical", "blocked_road" to "Blocked road",
    "shelter_need" to "Shelter need", "supply_need" to "Supply need", "structural_damage" to "Structural damage", "fire" to "Fire",
    "power_outage" to "Power outage", "other" to "Other")
val RTYPES = listOf("boat", "vehicle", "rescue_team", "medical_team", "first_aid_kit", "shelter", "food_water", "generator", "comm_equipment")
val SEV = mapOf(5 to "Critical", 4 to "High", 3 to "Moderate", 2 to "Low", 1 to "Minimal")
fun pretty(s: String?) = s?.replace('_', ' ') ?: ""
fun age(ms: Long): String { val s = (System.currentTimeMillis() - ms) / 1000
    return when { s < 60 -> "just now"; s < 3600 -> "${s / 60} min ago"; s < 86400 -> "${s / 3600} h ago"; else -> "${s / 86400} d ago" } }

/** Status line feedback (no toasts, no dialogs). */
class Flash { var msg by mutableStateOf<String?>(null); var err by mutableStateOf(false); var at by mutableLongStateOf(0L)
    fun ok(m: String) { msg = m; err = false; at = System.currentTimeMillis() }
    fun fail(m: String) { msg = m; err = true; at = System.currentTimeMillis() } }

/** A join code shared into the app (Share from a chat app, or a nexus: link). Pre-fills the join form only. */
object Incoming { var code by mutableStateOf<String?>(null) }

class MainActivity : ComponentActivity() {
    private fun take(i: android.content.Intent?) {
        val t = (i?.getStringExtra(android.content.Intent.EXTRA_TEXT) ?: i?.dataString) ?: return
        Regex("NEXUS1:[A-Za-z0-9_\\-]+").find(t.replace("\\s".toRegex(), ""))?.let { Incoming.code = it.value }
    }
    override fun onNewIntent(intent: android.content.Intent) { super.onNewIntent(intent); take(intent) }
    override fun onStart() { super.onStart(); Engine.setVisible(true) }
    override fun onStop() { Engine.setVisible(false); super.onStop() }
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        take(intent)
        enableEdgeToEdge(androidx.activity.SystemBarStyle.dark(android.graphics.Color.TRANSPARENT), androidx.activity.SystemBarStyle.dark(android.graphics.Color.TRANSPARENT))
        setContent { MaterialTheme(colorScheme = scheme) { Surface(color = C.bg, modifier = Modifier.fillMaxSize()) { Root() } } }
    }
}

@Composable
fun Root() {
    val s by Engine.state.collectAsStateWithLifecycle()
    val ctx = LocalContext.current
    val notif = rememberLauncherForActivityResult(ActivityResultContracts.RequestPermission()) {}
    LaunchedEffect(Unit) { if (Build.VERSION.SDK_INT >= 33) notif.launch(Manifest.permission.POST_NOTIFICATIONS) }
    Box(Modifier.fillMaxSize().systemBarsPadding().imePadding()) {
        when {
            s.group == null -> Onboarding()
            s.role == null -> Waiting(s)
            else -> Main(s)
        }
    }
}

// ---------------------------------------------------------------- building blocks
@Composable fun Card(modifier: Modifier = Modifier, content: @Composable ColumnScope.() -> Unit) =
    Column(modifier.fillMaxWidth().clip(RoundedCornerShape(14.dp)).background(C.surface).border(1.dp, C.border, RoundedCornerShape(14.dp)).padding(16.dp), content = content)
@Composable fun H(t: String) = Text(t.uppercase(), color = C.muted, fontSize = 11.sp, fontWeight = FontWeight.Bold, letterSpacing = 1.sp, modifier = Modifier.padding(bottom = 8.dp))
@Composable fun Muted(t: String, size: Int = 13) = Text(t, color = C.muted, fontSize = size.sp)
@Composable fun Fp(t: String, size: Int = 18) = Text(t, color = C.teal, fontFamily = FontFamily.Monospace, fontWeight = FontWeight.Bold, fontSize = size.sp)
@Composable fun Badge(t: String, c: Color) = Text(t, color = c, fontSize = 12.sp, fontWeight = FontWeight.SemiBold,
    modifier = Modifier.clip(RoundedCornerShape(50)).background(c.copy(alpha = .14f)).border(1.dp, c.copy(alpha = .35f), RoundedCornerShape(50)).padding(horizontal = 9.dp, vertical = 3.dp))
@Composable fun Field(v: String, label: String, onChange: (String) -> Unit, modifier: Modifier = Modifier, lines: Int = 1, number: Boolean = false, placeholder: String = "") =
    OutlinedTextField(v, onChange, modifier.fillMaxWidth(), label = { Text(label) }, placeholder = { Text(placeholder, color = C.muted) }, singleLine = lines == 1, minLines = lines,
        keyboardOptions = if (number) KeyboardOptions(keyboardType = KeyboardType.Number) else KeyboardOptions.Default, shape = RoundedCornerShape(10.dp))
@Composable fun ErrorText(t: String?) { if (!t.isNullOrEmpty()) Text(t, color = C.red, fontSize = 13.sp, modifier = Modifier.padding(vertical = 4.dp)) }

/** Two-step confirm: first tap arms, second tap within 4 s runs. */
@Composable fun ArmButton(label: String, modifier: Modifier = Modifier, armedLabel: String = "Tap again to confirm", onConfirm: () -> Unit) {
    var armed by remember { mutableStateOf(false) }
    LaunchedEffect(armed) { if (armed) { delay(4000); armed = false } }
    OutlinedButton({ if (armed) { armed = false; onConfirm() } else armed = true }, modifier,
        border = BorderStroke(1.dp, if (armed) C.red else C.red.copy(alpha = .5f)),
        colors = ButtonDefaults.outlinedButtonColors(containerColor = if (armed) C.red.copy(alpha = .15f) else Color.Transparent, contentColor = C.red)) { Text(if (armed) armedLabel else label) }
}

@Composable fun <T> Chips(options: List<Pair<T, String>>, selected: T, onSelect: (T) -> Unit) =
    FlowRow(horizontalArrangement = Arrangement.spacedBy(6.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
        options.forEach { (v, l) -> FilterChip(v == selected, { onSelect(v) }, { Text(l, fontSize = 13.sp) },
            colors = FilterChipDefaults.filterChipColors(selectedContainerColor = C.teal.copy(alpha = .18f), selectedLabelColor = C.teal)) }
    }

// ---------------------------------------------------------------- onboarding
@Composable
fun Onboarding() {
    var name by rememberSaveable { mutableStateOf(Engine.state.value.name) }
    var code by rememberSaveable { mutableStateOf("") }
    var err by remember { mutableStateOf<String?>(null) }
    LaunchedEffect(Incoming.code) { Incoming.code?.let { code = it; Incoming.code = null } }
    val scope = rememberCoroutineScope()
    fun join(c: String) { err = null; scope.launch { err = withContext(Dispatchers.IO) { runCatching { Engine.join(c, name) }.exceptionOrNull()?.message } } }
    val scan = rememberLauncherForActivityResult(ScanContract()) { r -> r.contents?.let { code = it; if (name.isNotBlank()) join(it) } }
    Column(Modifier.fillMaxSize().verticalScroll(rememberScrollState()).padding(20.dp), verticalArrangement = Arrangement.spacedBy(14.dp)) {
        Spacer(Modifier.height(20.dp))
        Row(verticalAlignment = Alignment.CenterVertically) {
            Image(painterResource(R.drawable.ic_logo), contentDescription = null, modifier = Modifier.size(52.dp))
            Spacer(Modifier.width(14.dp))
            Column {
                Text("NEXUS", fontSize = 28.sp, fontWeight = FontWeight.Black, letterSpacing = 6.sp, color = C.text)
                Text("Offline disaster coordination", fontSize = 15.sp, color = C.text2)
            }
        }
        Muted("Reports are signed on this phone and shared directly with nearby phones and laptops. No internet or server needed.", 14)
        Card {
            H("1 · Name this device")
            Field(name, "How others see you", { name = it.take(80) }, placeholder = "e.g. Boat Team Ravi")
            Spacer(Modifier.height(16.dp)); H("2 · Join your group")
            Muted("Ask the coordinator to open Devices on their laptop and show the join QR code. Be on the same Wi-Fi or hotspot.")
            Spacer(Modifier.height(10.dp))
            Button({ if (name.isBlank()) err = "Enter a name for this device first" else scan.launch(ScanOptions().setPrompt("Scan the NEXUS join code").setBeepEnabled(false).setOrientationLocked(false).setDesiredBarcodeFormats(ScanOptions.QR_CODE)) },
                Modifier.fillMaxWidth().height(50.dp), shape = RoundedCornerShape(10.dp)) { Text("Scan join QR code", fontWeight = FontWeight.Bold) }
            Spacer(Modifier.height(12.dp)); Muted("or paste the code")
            Field(code, "Join code", { code = it.trim() }, lines = 2, placeholder = "NEXUS1:…")
            ErrorText(err)
            OutlinedButton({ join(code) }, Modifier.fillMaxWidth(), enabled = code.isNotBlank(), shape = RoundedCornerShape(10.dp)) { Text("Join with code") }
        }
        Card { H("This device's fingerprint"); Fp(Engine.state.collectAsStateWithLifecycle().value.fingerprint, 16); Spacer(Modifier.height(6.dp)); Muted("The coordinator checks this before approving you.") }
    }
}

// ---------------------------------------------------------------- waiting
@Composable
fun Waiting(s: UiState) {
    val rejected = s.joinState == "rejected"
    Column(Modifier.fillMaxSize().padding(24.dp), horizontalAlignment = Alignment.CenterHorizontally, verticalArrangement = Arrangement.Center) {
        if (!rejected) CircularProgressIndicator(color = C.teal, strokeWidth = 3.dp)
        Spacer(Modifier.height(20.dp))
        Text(if (rejected) "Join request declined" else "Waiting for approval", fontSize = 22.sp, fontWeight = FontWeight.Bold)
        Spacer(Modifier.height(8.dp))
        Text(when { rejected -> "The administrator declined this device."
            s.peers.isNotEmpty() -> "Connected to ${s.peers.first().name}. Ask them to approve “${s.name}” on their Devices screen."
            else -> "Looking for ${s.group?.adminName ?: "the administrator"}'s device… Make sure you are on the same Wi-Fi or hotspot." },
            color = C.text2, textAlign = TextAlign.Center)
        Spacer(Modifier.height(26.dp)); H("Your fingerprint"); Fp(s.fingerprint, 17)
        Spacer(Modifier.height(6.dp)); Muted("It must match what the administrator sees.")
        Spacer(Modifier.height(30.dp))
        ArmButton(if (rejected) "Use a different code" else "Cancel and use a different code") { Engine.leave() }
    }
}

// ---------------------------------------------------------------- main shell
enum class Tab { Map, Incidents, Devices }

/** "Route here" pressed on an incident screen: Main switches to the map, MapScreen opens the route panel. */
object Nav { var routeTo by mutableStateOf<String?>(null) }

@Composable
fun Main(s: UiState) {
    var tab by rememberSaveable { mutableStateOf(Tab.Map) }
    var openIncident by rememberSaveable { mutableStateOf<String?>(null) }
    val flash = remember { Flash() }
    LaunchedEffect(flash.at) { if (flash.msg != null) { delay(4500); flash.msg = null } }
    BackHandler(openIncident != null) { openIncident = null }
    LaunchedEffect(Nav.routeTo) { if (Nav.routeTo != null) { tab = Tab.Map; openIncident = null } }
    Column(Modifier.fillMaxSize()) {
        // top bar
        Row(Modifier.fillMaxWidth().background(C.surface).padding(horizontal = 16.dp, vertical = 10.dp), verticalAlignment = Alignment.CenterVertically) {
            Column(Modifier.weight(1f)) {
                Text(s.group?.name ?: "", fontWeight = FontWeight.Bold, maxLines = 1, overflow = TextOverflow.Ellipsis)
                Text("${s.name} · ${pretty(s.role)}", color = C.muted, fontSize = 12.sp, maxLines = 1, overflow = TextOverflow.Ellipsis)
            }
            val n = s.peers.size
            Row(Modifier.clip(RoundedCornerShape(50)).border(1.dp, C.border, RoundedCornerShape(50)).padding(horizontal = 10.dp, vertical = 5.dp), verticalAlignment = Alignment.CenterVertically) {
                Box(Modifier.size(8.dp).clip(RoundedCornerShape(50)).background(if (n > 0) C.green else C.amber)); Spacer(Modifier.width(6.dp))
                Text(if (n > 0) "$n connected" else "No devices", fontSize = 12.sp, color = C.text2)
            }
        }
        s.serviceError?.let { Text("⚠ $it", color = C.amber, fontSize = 13.sp, modifier = Modifier.fillMaxWidth().background(C.surface2).padding(horizontal = 16.dp, vertical = 7.dp)) }
        flash.msg?.let { Text((if (flash.err) "⚠ " else "✓ ") + it, color = if (flash.err) C.red else C.teal, fontSize = 13.sp,
            modifier = Modifier.fillMaxWidth().background(C.surface2).padding(horizontal = 16.dp, vertical = 7.dp)) }
        Box(Modifier.weight(1f)) {
            val g = s.graph
            when {
                openIncident != null && g?.incidents?.get(openIncident) != null -> IncidentDetail(s, g.incidents[openIncident]!!, flash) { openIncident = null }
                tab == Tab.Map -> MapScreen(s, flash) { openIncident = it }
                tab == Tab.Incidents -> IncidentList(s) { openIncident = it }
                else -> DevicesScreen(s, flash)
            }
        }
        NavigationBar(containerColor = C.surface, tonalElevation = 0.dp) {
            listOf(Tab.Map to Icons.Outlined.Map, Tab.Incidents to Icons.Outlined.List, Tab.Devices to Icons.Outlined.Devices).forEach { (t, ic) ->
                val label = when (t) { Tab.Incidents -> "Incidents" + (s.graph?.incidents?.values?.count { it.st != "resolved" }?.takeIf { it > 0 }?.let { " ($it)" } ?: ""); else -> t.name }
                NavigationBarItem(tab == t && openIncident == null, { tab = t; openIncident = null }, { Icon(ic, null) }, label = { Text(label, fontSize = 12.sp) },
                    colors = NavigationBarItemDefaults.colors(selectedIconColor = C.teal, selectedTextColor = C.teal, indicatorColor = C.teal.copy(alpha = .14f)))
            }
        }
    }
}

// ---------------------------------------------------------------- map + inline panels
sealed interface Panel { data object Hint : Panel; data object Report : Panel; data object Resource : Panel; data class Road(val seg: Segment) : Panel
    data class Inc(val id: String) : Panel; data class Route(val id: String) : Panel }

/** Panels survive rotation and process restore. A road panel holds a map object, so it falls back to the hint. */
val PanelSaver = androidx.compose.runtime.saveable.Saver<Panel, String>(
    save = { p -> when (p) { Panel.Report -> "report"; Panel.Resource -> "resource"; is Panel.Inc -> "inc:" + p.id; is Panel.Route -> "route:" + p.id; else -> "hint" } },
    restore = { v -> when { v == "report" -> Panel.Report; v == "resource" -> Panel.Resource; v.startsWith("inc:") -> Panel.Inc(v.substring(4))
        v.startsWith("route:") -> Panel.Route(v.substring(6)); else -> Panel.Hint } })
val LocSaver = androidx.compose.runtime.saveable.Saver<Loc?, List<Any>>(
    save = { l -> l?.let { listOf(it.lat, it.lon, it.accuracyM, it.source) } ?: emptyList() },
    restore = { v -> if (v.size == 4) Loc(v[0] as Double, v[1] as Double, v[2] as Long, v[3] as String) else null })

@Composable
fun MapScreen(s: UiState, flash: Flash, open: (String) -> Unit) {
    val ctx = LocalContext.current
    var map by remember { mutableStateOf<RoadMap?>(null) }
    var mapErr by remember { mutableStateOf<String?>(null) }
    LaunchedEffect(Unit) { withContext(Dispatchers.Default) { runCatching { RoadMap.load(ctx) } }.onSuccess { map = it }.onFailure { mapErr = "Offline map could not be loaded (${it.message}). Reporting still works with My location." } }
    var panel by rememberSaveable(stateSaver = PanelSaver) { mutableStateOf<Panel>(Panel.Hint) }
    var picked by rememberSaveable(stateSaver = LocSaver) { mutableStateOf<Loc?>(null) }
    val routing = panel as? Panel.Route
    val picking = panel == Panel.Report || panel == Panel.Resource || routing != null
    var mode by rememberSaveable { mutableStateOf("vehicle") }
    LaunchedEffect(Nav.routeTo) { Nav.routeTo?.let { id -> picked = null
        mode = if (s.graph?.incidents?.get(id)?.needs?.value.orEmpty().any { it.type == "boat" }) "boat" else "vehicle"
        panel = Panel.Route(id); Nav.routeTo = null } }
    val target = routing?.let { s.graph?.incidents?.get(it.id) }
    val roadStatus = s.graph?.roads?.values?.mapNotNull { r -> r.status.value?.let { r.segmentId to it } }?.toMap().orEmpty()
    val route by produceState<RouteResult>(RouteResult.None, map, picked, mode, target?.loc, roadStatus) {
        val m = map; val p = picked; val t = target
        value = if (m == null || p == null || t == null) RouteResult.None else withContext(Dispatchers.Default) {
            Router.route(m, m.x(p.lon), m.y(p.lat), m.x(t.loc.lon), m.y(t.loc.lat), mode, roadStatus)?.let { RouteResult.Found(it) } ?: RouteResult.NoRoute }
    }
    Column(Modifier.fillMaxSize()) {
        Box(Modifier.weight(1f).fillMaxWidth()) {
            val m = map
            if (m == null) Box(Modifier.fillMaxSize().padding(24.dp), contentAlignment = Alignment.Center) {
                mapErr?.let { Text(it, color = C.muted, textAlign = TextAlign.Center) } ?: CircularProgressIndicator(color = C.teal) }
            else NexusMap(m, s.graph, if (picking) picked else null, (panel as? Panel.Road)?.seg?.id, (panel as? Panel.Inc)?.id ?: routing?.id, picking, Modifier.fillMaxSize(),
                route = (route as? RouteResult.Found)?.r?.takeIf { routing != null }) { t ->
                when (t) {
                    is MapTap.Incident -> if (routing == null) panel = Panel.Inc(t.id)
                    is MapTap.Road -> panel = Panel.Road(t.segment)
                    is MapTap.Point -> { picked = t.loc; if (!picking) panel = Panel.Report }
                }
            }
            Text(if (routing != null) "Tap the map where you start" else if (picking) "Tap the map to set the location" else "Tap a road to set its status · tap the map to report",
                fontSize = 11.sp, maxLines = 1, overflow = TextOverflow.Ellipsis, color = C.text2, modifier = Modifier.padding(10.dp).clip(RoundedCornerShape(8.dp)).background(C.surface.copy(alpha = .9f)).padding(horizontal = 10.dp, vertical = 6.dp))
            m?.let { Text("${it.name} · ${it.license}", fontSize = 10.sp, color = C.muted, modifier = Modifier.align(Alignment.BottomEnd).padding(6.dp)) }
        }
        val scroll = rememberScrollState()
        Column(Modifier.fillMaxWidth().heightIn(max = if (picking) 360.dp else 300.dp).background(C.surface).verticalScroll(scroll).padding(16.dp)) {
            when (val p = panel) {
                Panel.Hint -> HintPanel(s, { panel = Panel.Report }, { panel = Panel.Resource })
                Panel.Report -> ReportForm(s, picked, { picked = it }, flash, onCancel = { panel = Panel.Hint; picked = null }) { id -> picked = null; panel = Panel.Inc(id) }
                Panel.Resource -> ResourceForm(picked, { picked = it }, flash, onCancel = { panel = Panel.Hint; picked = null }) { picked = null; panel = Panel.Hint }
                is Panel.Road -> RoadPanel(s, p.seg, flash) { panel = Panel.Hint }
                is Panel.Inc -> s.graph?.incidents?.get(p.id)?.let { IncSummary(it, { open(it.id) }, { picked = null; panel = Panel.Route(it.id) }) { panel = Panel.Hint } } ?: run { panel = Panel.Hint }
                is Panel.Route -> target?.let { RoutePanel(it, picked, { picked = it }, mode, { mode = it }, route) { picked = null; panel = Panel.Inc(it.id) } } ?: run { panel = Panel.Hint }
            }
        }
    }
}

@Composable fun HintPanel(s: UiState, report: () -> Unit, resource: () -> Unit) {
    val g = s.graph
    Row(horizontalArrangement = Arrangement.spacedBy(10.dp)) {
        listOf(("${g?.incidents?.values?.count { it.st != "resolved" } ?: 0}") to "open incidents", ("${g?.resources?.size ?: 0}") to "resources",
            ("${s.waitingToSend}") to "waiting to send").forEach { (v, l) ->
            Column(Modifier.weight(1f)) { Text(v, fontSize = 20.sp, fontWeight = FontWeight.Bold); Muted(l, 12) } }
    }
    Spacer(Modifier.height(12.dp))
    Row(horizontalArrangement = Arrangement.spacedBy(10.dp)) {
        Button(report, Modifier.weight(1f).height(48.dp), shape = RoundedCornerShape(10.dp)) { Text("Report", fontWeight = FontWeight.Bold, maxLines = 1) }
        if (Roles.canEmit(s.role, "RESOURCE_ADVERTISEMENT")) OutlinedButton(resource, Modifier.weight(1f).height(48.dp), shape = RoundedCornerShape(10.dp)) { Text("Add resource", maxLines = 1) }
    }
}

@SuppressLint("MissingPermission")
fun currentLocation(ctx: Context, cb: (Loc?) -> Unit) {
    val lm = ctx.getSystemService(Context.LOCATION_SERVICE) as LocationManager
    val provider = listOf(LocationManager.GPS_PROVIDER, LocationManager.NETWORK_PROVIDER).firstOrNull { lm.isProviderEnabled(it) } ?: return cb(null)
    val done = { l: Location? -> cb(l?.let { Loc(it.latitude, it.longitude, maxOf(5L, it.accuracy.toLong()), "gps") }) }
    if (Build.VERSION.SDK_INT >= 30) lm.getCurrentLocation(provider, CancellationSignal(), ContextCompat.getMainExecutor(ctx)) { done(it) }
    else @Suppress("DEPRECATION") lm.requestSingleUpdate(provider, { done(it) }, ctx.mainLooper)
}

@Composable fun LocRow(picked: Loc?, onLoc: (Loc) -> Unit, empty: String = "Tap the map to set the location", onErr: (String) -> Unit) {
    val ctx = LocalContext.current
    var busy by remember { mutableStateOf(false) }
    val get = { busy = true; currentLocation(ctx) { busy = false; if (it == null) onErr("No GPS fix. Tap the map instead.") else onLoc(it) } }
    val perm = rememberLauncherForActivityResult(ActivityResultContracts.RequestPermission()) { ok -> if (ok) get() else onErr("Location permission denied. Tap the map instead.") }
    Row(Modifier.fillMaxWidth().clip(RoundedCornerShape(10.dp)).border(1.dp, if (picked != null) C.teal.copy(alpha = .5f) else C.border, RoundedCornerShape(10.dp)).padding(10.dp),
        verticalAlignment = Alignment.CenterVertically) {
        Text(picked?.let { "📍 %.5f, %.5f · ±%d m · %s".format(it.lat, it.lon, it.accuracyM, if (it.source == "gps") "GPS" else "picked on map") } ?: empty,
            fontSize = 13.sp, color = if (picked != null) C.text else C.muted, modifier = Modifier.weight(1f))
        TextButton({ if (ContextCompat.checkSelfPermission(ctx, Manifest.permission.ACCESS_FINE_LOCATION) == PackageManager.PERMISSION_GRANTED) get() else perm.launch(Manifest.permission.ACCESS_FINE_LOCATION) }, enabled = !busy) {
            Text(if (busy) "Locating…" else "My location") }
    }
}

@Composable
fun ReportForm(s: UiState, picked: Loc?, setLoc: (Loc) -> Unit, flash: Flash, onCancel: () -> Unit, onDone: (String) -> Unit) {
    // rememberSaveable: a half-written report survives rotation, and the app being killed in the background.
    var title by rememberSaveable { mutableStateOf("") }; var cat by rememberSaveable { mutableStateOf("stranded_people") }; var sev by rememberSaveable { mutableIntStateOf(4) }
    var people by rememberSaveable { mutableStateOf("") }; var need by rememberSaveable { mutableStateOf("") }; var desc by rememberSaveable { mutableStateOf("") }
    var err by remember { mutableStateOf<String?>(null) }; var busy by remember { mutableStateOf(false) }
    val scope = rememberCoroutineScope()
    Row(verticalAlignment = Alignment.CenterVertically) { Text("Report an incident", fontSize = 18.sp, fontWeight = FontWeight.Bold, modifier = Modifier.weight(1f)); TextButton(onCancel) { Text("Cancel", color = C.muted) } }
    Muted("Signed on this phone, saved first, then sent to every device in range.", 12); Spacer(Modifier.height(10.dp))
    LocRow(picked, setLoc) { err = it }; Spacer(Modifier.height(10.dp))
    Field(title, "What is happening?", { title = it.take(120) }, placeholder = "e.g. Family stranded on first floor"); Spacer(Modifier.height(10.dp))
    Muted("Category", 12); Spacer(Modifier.height(4.dp)); Chips(CATS, cat) { cat = it }; Spacer(Modifier.height(10.dp))
    Muted("Severity", 12); Spacer(Modifier.height(4.dp))
    Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) { (1..5).forEach { n -> val c = MapColors.sev[n.toLong()]!!
        Box(Modifier.weight(1f).height(44.dp).clip(RoundedCornerShape(10.dp)).background(if (sev == n) c.copy(alpha = .25f) else C.surface2)
            .border(1.dp, if (sev == n) c else C.border, RoundedCornerShape(10.dp)).clickable { sev = n }, contentAlignment = Alignment.Center) {
            Text("$n", color = if (sev == n) c else C.text2, fontWeight = FontWeight.Bold) } } }
    Muted("${SEV[sev]}", 12); Spacer(Modifier.height(10.dp))
    Field(people, "People affected (optional)", { people = it.filter(Char::isDigit).take(6) }, number = true); Spacer(Modifier.height(10.dp))
    Muted("Needs", 12); Spacer(Modifier.height(4.dp)); Chips(listOf("" to "Nothing specific") + RTYPES.take(8).map { it to pretty(it) }, need) { need = it }; Spacer(Modifier.height(10.dp))
    Field(desc, "Details (landmark, access, water level)", { desc = it.take(2000) }, lines = 2); ErrorText(err); Spacer(Modifier.height(6.dp))
    Button({
        err = when { picked == null -> "Set the location: tap the map or use My location."; title.isBlank() -> "Say what is happening."; else -> null }
        if (err == null) { busy = true; scope.launch {
            var id: String? = null
            val e = Engine.act { n -> id = n.report(cat, title.trim(), desc.trim(), picked!!, sev, people.toIntOrNull(), if (need.isEmpty()) emptyList() else listOf(Need(need, 1))).id }
            busy = false
            if (e != null) err = e else { flash.ok(if (s.peers.isNotEmpty()) "Report saved here · sending to ${s.peers.size} connected device${if (s.peers.size > 1) "s" else ""}" else "Report saved on this phone · not sent yet, sends when a device is in range"); onDone(id!!) }
        } }
    }, Modifier.fillMaxWidth().height(50.dp), enabled = !busy, shape = RoundedCornerShape(10.dp)) { Text(if (busy) "Signing…" else "Sign & send report", fontWeight = FontWeight.Bold) }
}

@Composable
fun ResourceForm(picked: Loc?, setLoc: (Loc) -> Unit, flash: Flash, onCancel: () -> Unit, onDone: () -> Unit) {
    var type by rememberSaveable { mutableStateOf("boat") }; var name by rememberSaveable { mutableStateOf("") }; var cap by rememberSaveable { mutableStateOf("1") }
    var err by remember { mutableStateOf<String?>(null) }; val scope = rememberCoroutineScope()
    Row(verticalAlignment = Alignment.CenterVertically) { Text("Add a resource", fontSize = 18.sp, fontWeight = FontWeight.Bold, modifier = Modifier.weight(1f)); TextButton(onCancel) { Text("Cancel", color = C.muted) } }
    Muted("Something your team can send. Only this phone can update it later.", 12); Spacer(Modifier.height(10.dp))
    LocRow(picked, setLoc) { err = it }; Spacer(Modifier.height(10.dp))
    Chips(RTYPES.map { it to pretty(it) }, type) { type = it }; Spacer(Modifier.height(10.dp))
    Field(name, "Name", { name = it.take(80) }, placeholder = "e.g. Fishermen's boat, Velachery"); Spacer(Modifier.height(10.dp))
    Field(cap, "Capacity (people or units)", { cap = it.filter(Char::isDigit).take(5) }, number = true); ErrorText(err)
    Button({
        err = when { picked == null -> "Set where it is: tap the map or use My location."; name.isBlank() -> "Give it a name."; else -> null }
        if (err == null) scope.launch { val e = Engine.act { it.addResource(type, name.trim(), cap.toIntOrNull()?.coerceAtLeast(1) ?: 1, picked!!) }
            if (e != null) err = e else { flash.ok("${name.trim()} added and shared"); onDone() } }
    }, Modifier.fillMaxWidth().height(50.dp), shape = RoundedCornerShape(10.dp)) { Text("Add resource", fontWeight = FontWeight.Bold) }
}

@Composable
fun RoadPanel(s: UiState, seg: Segment, flash: Flash, close: () -> Unit) {
    val scope = rememberCoroutineScope()
    val cur = s.graph?.roads?.get(seg.id)
    val st = cur?.status?.value ?: "unknown"
    Row(verticalAlignment = Alignment.CenterVertically) { Text(seg.name, fontSize = 18.sp, fontWeight = FontWeight.Bold, modifier = Modifier.weight(1f)); TextButton(close) { Text("Close", color = C.muted) } }
    FlowRow(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
        Badge(st, when (st) { "blocked" -> C.red; "flooded" -> C.blue; "passable" -> C.green; else -> C.muted })
        if (seg.floodProne) Badge("near water: flood-prone", C.amber); Badge("${seg.lengthM} m", C.muted)
    }
    cur?.let { Spacer(Modifier.height(4.dp)); Muted("Last report ${age(it.updatedAt)} by ${Engine.nameOf(it.by)}", 12) }
    Spacer(Modifier.height(12.dp)); Text("What is this road like now?", fontWeight = FontWeight.SemiBold); Spacer(Modifier.height(8.dp))
    listOf(listOf("blocked" to "Blocked", "flooded" to "Flooded"), listOf("passable" to "Passable", "unknown" to "Not sure")).forEach { row ->
        Row(horizontalArrangement = Arrangement.spacedBy(8.dp), modifier = Modifier.padding(bottom = 8.dp)) { row.forEach { (v, l) ->
            val on = v == st
            OutlinedButton({ scope.launch { Engine.act { it.reportRoad(seg.id, v) }?.let(flash::fail) ?: flash.ok("${seg.name} marked $v") } }, Modifier.weight(1f).height(46.dp),
                shape = RoundedCornerShape(10.dp), colors = ButtonDefaults.outlinedButtonColors(containerColor = if (on) C.teal.copy(alpha = .15f) else Color.Transparent, contentColor = if (on) C.teal else C.text)) { Text(l) }
        } }
    }
    Muted("Routes on every phone and laptop avoid roads reported blocked or flooded.", 12)
}

@Composable fun IncSummary(i: Incident, open: () -> Unit, routeHere: () -> Unit, close: () -> Unit) {
    Row(verticalAlignment = Alignment.CenterVertically) { Text(i.title, fontSize = 17.sp, fontWeight = FontWeight.Bold, modifier = Modifier.weight(1f)); TextButton(close) { Text("Close", color = C.muted) } }
    FlowRow(horizontalArrangement = Arrangement.spacedBy(6.dp)) { SevBadge(i.sev); SourcesBadge(i); Badge(pretty(i.st), C.muted) }
    Spacer(Modifier.height(6.dp)); Muted("${pretty(i.category)} · ${age(i.createdAt)} · by ${Engine.nameOf(i.createdBy)}", 12)
    Spacer(Modifier.height(10.dp))
    Row(horizontalArrangement = Arrangement.spacedBy(10.dp)) {
        Button(routeHere, Modifier.weight(1f).height(48.dp), shape = RoundedCornerShape(10.dp)) { Text("Route here", fontWeight = FontWeight.Bold, maxLines = 1) }
        OutlinedButton(open, Modifier.weight(1f).height(48.dp), shape = RoundedCornerShape(10.dp)) { Text("Details", maxLines = 1) }
    }
}

sealed interface RouteResult { data object None : RouteResult; data object NoRoute : RouteResult; data class Found(val r: Route) : RouteResult }

@Composable fun RoutePanel(i: Incident, start: Loc?, setStart: (Loc) -> Unit, mode: String, setMode: (String) -> Unit, result: RouteResult, close: () -> Unit) {
    var err by remember { mutableStateOf<String?>(null) }
    Row(verticalAlignment = Alignment.CenterVertically) {
        Column(Modifier.weight(1f)) { Muted("Route to", 12); Text(i.title, fontSize = 17.sp, fontWeight = FontWeight.Bold, maxLines = 2, overflow = TextOverflow.Ellipsis) }
        TextButton(close) { Text("Close", color = C.muted) } }
    Spacer(Modifier.height(8.dp))
    Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
        listOf("walk" to "On foot", "vehicle" to "Vehicle", "boat" to "Boat").forEach { (k, l) ->
            FilterChip(mode == k, { setMode(k) }, { Text(l) }, Modifier.weight(1f),
                colors = FilterChipDefaults.filterChipColors(selectedContainerColor = C.teal.copy(alpha = .18f), selectedLabelColor = C.teal)) }
    }
    Spacer(Modifier.height(8.dp))
    LocRow(start, { err = null; setStart(it) }, empty = "Tap the map where you start") { err = it }
    ErrorText(err)
    Spacer(Modifier.height(10.dp))
    when (result) {
        RouteResult.None -> Muted("Set where you start to see a route that avoids roads reported blocked${if (mode == "vehicle") " or flooded" else ""}.", 13)
        RouteResult.NoRoute -> Text("No ${if (mode == "walk") "walking" else mode} route avoids the roads reported blocked${if (mode == "vehicle") " or flooded" else ""}. Try ${if (mode == "boat") "another start point" else "Boat"}.", color = C.red, fontSize = 14.sp)
        is RouteResult.Found -> {
            val r = result.r; val min = (r.travelS / 60).let { if (it < 1) "<1" else "%.0f".format(it) }
            Row(verticalAlignment = Alignment.Bottom) {
                Text(if (r.distanceM >= 1000) "%.1f km".format(r.distanceM / 1000) else "%.0f m".format(r.distanceM), fontSize = 24.sp, fontWeight = FontWeight.Bold)
                Spacer(Modifier.width(10.dp)); Text("about $min min · ${r.segments.size} road segments", color = C.text2, fontSize = 14.sp, modifier = Modifier.padding(bottom = 3.dp)) }
            r.warnings.forEach { Text("⚠ $it", color = C.amber, fontSize = 13.sp) }
            Spacer(Modifier.height(4.dp)); Muted("Uses only the road reports this phone has received. Not verified safe.", 12)
        }
    }
}
@Composable fun SevBadge(n: Long) = Badge("$n ${SEV[n.toInt()]}", MapColors.sev[n] ?: C.muted)
@Composable fun SourcesBadge(i: Incident) = when {
    i.conflicted -> Badge("conflicting updates", C.red)
    i.contradictions > 0 -> Badge("contradicted", C.red)
    i.sources >= 3 -> Badge("${i.sources} devices confirm", C.teal)
    i.sources == 2 -> Badge("2 devices confirm", C.blue)
    else -> Badge("1 source · unverified", C.amber)
}

// ---------------------------------------------------------------- incidents
@Composable
fun IncidentList(s: UiState, open: (String) -> Unit) {
    val list = s.graph?.incidents?.values?.sortedWith(compareBy<Incident> { it.st == "resolved" }.thenByDescending { it.sev }.thenByDescending { it.updatedAt }).orEmpty()
    if (list.isEmpty()) Box(Modifier.fillMaxSize().padding(32.dp), contentAlignment = Alignment.Center) {
        Text("No incidents yet.\n\nReport one from the Map. Reports from every connected device appear here live.", color = C.muted, textAlign = TextAlign.Center) }
    else LazyColumn(contentPadding = PaddingValues(12.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
        items(list, key = { it.id }) { i ->
            Row(Modifier.fillMaxWidth().clip(RoundedCornerShape(12.dp)).background(C.surface).border(1.dp, C.border, RoundedCornerShape(12.dp)).clickable { open(i.id) }.padding(14.dp)) {
                Box(Modifier.padding(top = 6.dp).size(10.dp).clip(RoundedCornerShape(50)).background(if (i.st == "resolved") C.muted else MapColors.sev[i.sev] ?: C.muted))
                Spacer(Modifier.width(12.dp))
                Column(Modifier.weight(1f)) {
                    Text(i.title, fontWeight = FontWeight.SemiBold)
                    Muted("${pretty(i.category)} · ${SEV[i.sev.toInt()]} · ${age(i.updatedAt)}${if (i.st == "resolved") " · resolved" else ""}", 12)
                    Spacer(Modifier.height(6.dp)); SourcesBadge(i)
                }
            }
        }
    }
}

@Composable
fun IncidentDetail(s: UiState, i: Incident, flash: Flash, back: () -> Unit) {
    val scope = rememberCoroutineScope()
    var obs by rememberSaveable(i.id) { mutableStateOf("") }; var err by remember { mutableStateOf<String?>(null) }
    Column(Modifier.fillMaxSize().verticalScroll(rememberScrollState()).padding(16.dp), verticalArrangement = Arrangement.spacedBy(12.dp)) {
        TextButton(back, contentPadding = PaddingValues(0.dp)) { Text("← Back", color = C.muted) }
        Text(i.title, fontSize = 22.sp, fontWeight = FontWeight.Bold)
        FlowRow(horizontalArrangement = Arrangement.spacedBy(6.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) { SevBadge(i.sev); SourcesBadge(i); Badge(pretty(i.category), C.muted); Badge(pretty(i.st), C.muted) }
        Button({ Nav.routeTo = i.id }, Modifier.fillMaxWidth().height(48.dp), shape = RoundedCornerShape(10.dp)) { Text("Route here", fontWeight = FontWeight.Bold) }
        if (i.conflicted) Text("Two devices changed this at the same time. A coordinator resolves it on the laptop.", color = C.red, fontSize = 13.sp)
        Card {
            listOfNotNull(i.description.takeIf { it.isNotBlank() }?.let { "Details" to it }, "Reported" to "${age(i.createdAt)} by ${Engine.nameOf(i.createdBy)}",
                "Location" to "%.5f, %.5f · ±%d m · %s".format(i.loc.lat, i.loc.lon, i.loc.accuracyM, i.loc.source),
                "People" to (i.people.value?.toString() ?: "unknown"), "Needs" to (i.needs.value.orEmpty().joinToString { "${it.units} × ${pretty(it.type)}" }.ifEmpty { "—" }),
                "Assigned" to (i.assigned.values.joinToString().ifEmpty { "nothing yet" })).forEach { (k, v) ->
                Row(Modifier.padding(vertical = 4.dp)) { Text(k, color = C.muted, fontSize = 13.sp, modifier = Modifier.width(92.dp)); Text(v, fontSize = 14.sp) }
            }
        }
        Card {
            H("Observations · ${i.observations.size}")
            i.observations.forEach { o -> Row(Modifier.padding(vertical = 4.dp)) {
                Badge(if (o.stance == "contradicts") "contradicts" else if (o.sourceType == "model") "camera" else "supports", if (o.stance == "contradicts") C.red else C.muted)
                Spacer(Modifier.width(8.dp)); Column { Text(o.description, fontSize = 14.sp); Muted("${Engine.nameOf(o.by)} · ${age(o.at)}", 12) } } }
            if (i.observations.isEmpty()) Muted("None yet.")
            Spacer(Modifier.height(8.dp)); Field(obs, "What do you see here?", { obs = it.take(500) }, lines = 2); ErrorText(err)
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                listOf("supports" to "Confirm", "contradicts" to "Contradict").forEach { (st, l) ->
                    OutlinedButton({ if (obs.isBlank()) err = "Write what you see first." else scope.launch {
                        err = Engine.act { it.observe(i, obs.trim(), st) }; if (err == null) { obs = ""; flash.ok("Observation signed and shared") } } }, Modifier.weight(1f), shape = RoundedCornerShape(10.dp)) { Text(l, fontSize = 14.sp, maxLines = 1) } }
            }
        }
        Card {
            H("Status")
            FlowRow(horizontalArrangement = Arrangement.spacedBy(6.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                listOf("under_review", "corroborated", "disputed", "resolved", "reopened").filter { Roles.canSetStatus(s.role, it) }.forEach { st ->
                    FilterChip(st == i.st, { scope.launch { Engine.act { it.setIncidentStatus(i.id, st) }?.let(flash::fail) ?: flash.ok("Marked ${pretty(st)}") } }, { Text(pretty(st)) },
                        colors = FilterChipDefaults.filterChipColors(selectedContainerColor = C.teal.copy(alpha = .18f), selectedLabelColor = C.teal)) }
            }
            if (!Roles.canSetStatus(s.role, "resolved")) { Spacer(Modifier.height(6.dp)); Muted("Responders and coordinators can mark incidents corroborated or resolved.", 12) }
        }
        Card {
            H("History")
            i.timeline.forEach { t -> Column(Modifier.padding(vertical = 5.dp)) { Text(t.summary, fontSize = 14.sp)
                Muted("${age(t.at)} · ${Engine.nameOf(t.by)}${if (t.hops > 0) " · relayed ${t.hops} hop${if (t.hops > 1) "s" else ""}" else ""}", 12) } }
        }
    }
}

// ---------------------------------------------------------------- devices
/** Bluetooth to paired phones. Android's permission is asked for here, when the person turns it on, and nowhere else. */
@Composable
fun BluetoothCard(b: BluetoothView, flash: Flash) {
    val ctx = LocalContext.current
    val radio = rememberLauncherForActivityResult(ActivityResultContracts.StartActivityForResult()) { Engine.setBluetooth(true) }
    fun on() { if (Engine.bluetoothRadioOff()) radio.launch(android.content.Intent(android.bluetooth.BluetoothAdapter.ACTION_REQUEST_ENABLE)) else Engine.setBluetooth(true) }
    val perm = rememberLauncherForActivityResult(ActivityResultContracts.RequestPermission()) { ok -> if (ok) on() else Engine.setBluetooth(true) }
    fun turnOn() { if (Engine.bluetoothPermitted()) on() else perm.launch(Manifest.permission.BLUETOOTH_CONNECT) }
    fun settings(action: String) = runCatching { ctx.startActivity(android.content.Intent(action).apply {
        if (action == android.provider.Settings.ACTION_APPLICATION_DETAILS_SETTINGS) data = android.net.Uri.fromParts("package", ctx.packageName, null) }) }
        .onFailure { flash.fail("Could not open Android's settings") }
    @Composable fun Action(label: String, run: () -> Unit) = OutlinedButton(run, Modifier.fillMaxWidth(), shape = RoundedCornerShape(10.dp)) { Text(label) }
    Card {
        H("Bluetooth")
        when (b.status) {
            BtStatus.NO_RADIO -> Muted("This phone has no Bluetooth. Wi-Fi and hotspot work as before.")
            BtStatus.OFF -> { Muted("Reaches paired phones close by when there is no Wi-Fi or hotspot. Slower than Wi-Fi, and phones only: laptops still need Wi-Fi.")
                Spacer(Modifier.height(4.dp)); Muted("New, and not yet tested between real phones.", 12); Spacer(Modifier.height(8.dp)); Action("Turn on Bluetooth", ::turnOn) }
            BtStatus.NO_PERMISSION -> { Text("Android's “Nearby devices” permission was not given, so NEXUS cannot use Bluetooth. Wi-Fi and hotspot work as before.", color = C.amber, fontSize = 13.sp)
                Spacer(Modifier.height(8.dp)); Action("Open app permissions") { settings(android.provider.Settings.ACTION_APPLICATION_DETAILS_SETTINGS) } }
            BtStatus.RADIO_OFF -> { Text("Bluetooth is off on this phone. NEXUS uses it again as soon as it is on.", color = C.amber, fontSize = 13.sp)
                Spacer(Modifier.height(8.dp)); Action("Turn on Bluetooth", ::turnOn) }
            BtStatus.FAILED -> Text("Other phones cannot reach this one over Bluetooth right now (${b.detail}). Trying again.", color = C.amber, fontSize = 13.sp)
            BtStatus.ON -> if (b.phones.isEmpty()) Muted("On, but no phone is paired. Pair the two phones in Android's Bluetooth settings, then come back.")
                else Muted("On. Tap Connect on one of the two phones; Bluetooth must be on in NEXUS on both.")
        }
        b.phones.forEach { p -> Row(Modifier.padding(vertical = 5.dp), verticalAlignment = Alignment.CenterVertically) {
            Box(Modifier.size(8.dp).clip(RoundedCornerShape(50)).background(if (p.linked) C.green else C.border)); Spacer(Modifier.width(10.dp))
            Column(Modifier.weight(1f)) { Text(p.name, fontWeight = FontWeight.SemiBold); p.note?.let { Muted(it, 12) } }
            if (!p.linked) TextButton({ Engine.connectBluetooth(p.address); flash.ok("Calling ${p.name} over Bluetooth") }) { Text(if (p.chosen) "Try now" else "Connect") } } }
        if (b.status == BtStatus.ON || b.status == BtStatus.FAILED) { Spacer(Modifier.height(8.dp)); Action("Pair a phone in Android's settings") { settings(android.provider.Settings.ACTION_BLUETOOTH_SETTINGS) } }
        if (b.status != BtStatus.OFF && b.status != BtStatus.NO_RADIO) TextButton({ Engine.setBluetooth(false) }, contentPadding = PaddingValues(0.dp)) { Text("Turn off Bluetooth in NEXUS", color = C.muted) }
    }
}

@Composable
fun DevicesScreen(s: UiState, flash: Flash) {
    var addr by remember { mutableStateOf("") }; var err by remember { mutableStateOf<String?>(null) }
    val members = s.graph?.membership?.certs?.values?.toList().orEmpty()
    val connected = s.peers.map { it.id }.toSet()
    Column(Modifier.fillMaxSize().verticalScroll(rememberScrollState()).padding(16.dp), verticalArrangement = Arrangement.spacedBy(12.dp)) {
        Card {
            H("This device"); Text(s.name, fontSize = 18.sp, fontWeight = FontWeight.Bold); Muted("${pretty(s.role)} · ${s.group?.name}")
            Spacer(Modifier.height(10.dp)); Fp(s.fingerprint)
            Spacer(Modifier.height(10.dp)); Muted("${s.events} events stored on this phone · ${s.waitingToSend} waiting to be acknowledged", 12)
        }
        Card {
            H("Connected now · ${s.peers.size}")
            if (s.peers.isEmpty()) Muted("No devices in range. Phones and laptops on the same Wi-Fi or hotspot connect automatically.")
            s.peers.forEach { p -> Row(Modifier.padding(vertical = 5.dp), verticalAlignment = Alignment.CenterVertically) {
                Box(Modifier.size(8.dp).clip(RoundedCornerShape(50)).background(C.green)); Spacer(Modifier.width(10.dp))
                Column { Text(p.name, fontWeight = FontWeight.SemiBold); p.address?.let { Muted(it, 12) } } } }
        }
        BluetoothCard(s.bluetooth, flash)
        Card {
            H("Group members · ${members.size}")
            members.forEach { m -> Row(Modifier.padding(vertical = 5.dp), verticalAlignment = Alignment.CenterVertically) {
                Box(Modifier.size(8.dp).clip(RoundedCornerShape(50)).background(if (m.nodeId in connected || m.nodeId == s.nodeId) C.green else C.border)); Spacer(Modifier.width(10.dp))
                Column(Modifier.weight(1f)) { Text(m.displayName + if (m.nodeId == s.nodeId) " (this phone)" else "", fontWeight = FontWeight.SemiBold); Muted(pretty(m.role), 12) }
                if (s.graph?.membership?.revoked?.containsKey(m.nodeId) == true) Badge("removed", C.red) } }
        }
        Card {
            H("Connect by address"); Muted("Only needed across different networks. Find the address on the laptop's Devices screen.", 12); Spacer(Modifier.height(8.dp))
            Field(addr, "host:port", { addr = it.trim() }, placeholder = "192.168.43.12:47800"); ErrorText(err)
            OutlinedButton({ err = runCatching { Engine.addPeer(addr) }.exceptionOrNull()?.message; if (err == null) { flash.ok("Connecting to $addr"); addr = "" } },
                Modifier.fillMaxWidth(), shape = RoundedCornerShape(10.dp)) { Text("Connect") }
        }
        Card {
            H("Leave group"); Muted("Stops syncing and deletes this group's data from the phone. Your device key is kept.", 12); Spacer(Modifier.height(8.dp))
            ArmButton("Leave ${s.group?.name}", modifier = Modifier.fillMaxWidth()) { Engine.leave() }
        }
        Muted("NEXUS supports human-supervised coordination. It does not replace emergency services, and routes are never guaranteed safe.", 11)
    }
}
