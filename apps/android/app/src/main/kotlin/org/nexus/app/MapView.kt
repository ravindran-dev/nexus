package org.nexus.app

import android.content.Context
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.gestures.detectTapGestures
import androidx.compose.foundation.gestures.detectTransformGestures
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableFloatStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clipToBounds
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.Path
import androidx.compose.ui.graphics.PathEffect
import androidx.compose.ui.graphics.StrokeCap
import androidx.compose.ui.graphics.StrokeJoin
import androidx.compose.ui.graphics.drawscope.Fill
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.graphics.drawscope.withTransform
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.layout.onSizeChanged
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.drawText
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.rememberTextMeasurer
import androidx.compose.ui.unit.IntSize
import androidx.compose.ui.unit.sp
import org.nexus.core.GraphState
import org.nexus.core.Json
import org.nexus.core.Loc
import kotlin.math.cos
import kotlin.math.hypot

/** A road segment between graph nodes [a] and [b] (indices into RoadMap.nx/ny); pts run from a to b. */
class Segment(val id: String, val name: String, val arterial: Boolean, val floodProne: Boolean, val lengthM: Long, val pts: FloatArray,
              val a: Int, val b: Int)

/** Equirectangular projection to local metres around (lat0, lon0); accurate to <0.1% over a few km. */
class Projection(private val lat0: Double, private val lon0: Double) {
    private val k = 111_320.0
    private val cosl = cos(Math.toRadians(lat0))
    fun x(lon: Double) = ((lon - lon0) * k * cosl).toFloat()
    fun y(lat: Double) = (-(lat - lat0) * k).toFloat()
    fun lat(y: Float) = lat0 - y / k
    fun lon(x: Float) = lon0 + x / (k * cosl)
}

/** The bundled OpenStreetMap road graph (Velachery, Chennai), projected to local metres. */
class RoadMap(val name: String, val license: String, val segments: List<Segment>, val water: List<Pair<FloatArray, Boolean>>,
              private val proj: Projection, val nx: FloatArray, val ny: FloatArray) {
    fun x(lon: Double) = proj.x(lon)
    fun y(lat: Double) = proj.y(lat)
    fun lat(y: Float) = proj.lat(y)
    fun lon(x: Float) = proj.lon(x)
    val byId = segments.associateBy { it.id }
    val minX = segments.minOf { s -> (s.pts.indices step 2).minOf { s.pts[it] } }
    val maxX = segments.maxOf { s -> (s.pts.indices step 2).maxOf { s.pts[it] } }
    val minY = segments.minOf { s -> (1 until s.pts.size step 2).minOf { s.pts[it] } }
    val maxY = segments.maxOf { s -> (1 until s.pts.size step 2).maxOf { s.pts[it] } }

    fun path(pts: FloatArray, close: Boolean = false) = Path().apply {
        moveTo(pts[0], pts[1]); for (i in 2 until pts.size step 2) lineTo(pts[i], pts[i + 1]); if (close) close()
    }
    val streets = Path().apply { segments.filter { !it.arterial }.forEach { addPath(path(it.pts)) } }
    val arterials = Path().apply { segments.filter { it.arterial }.forEach { addPath(path(it.pts)) } }
    val floodProne = Path().apply { segments.filter { it.floodProne }.forEach { addPath(path(it.pts)) } }
    val waterFill = Path().apply { water.filter { it.second }.forEach { addPath(path(it.first, true)) } }
    val waterLines = Path().apply { water.filter { !it.second }.forEach { addPath(path(it.first)) } }

    /** Nearest segment to a world point, within maxDist metres. */
    fun nearest(wx: Float, wy: Float, maxDist: Float): Segment? {
        var best: Segment? = null; var bd = maxDist
        for (s in segments) for (i in 0 until s.pts.size - 2 step 2) {
            val d = distToSeg(wx, wy, s.pts[i], s.pts[i + 1], s.pts[i + 2], s.pts[i + 3])
            if (d < bd) { bd = d; best = s }
        }
        return best
    }
    private fun distToSeg(px: Float, py: Float, ax: Float, ay: Float, bx: Float, by: Float): Float {
        val dx = bx - ax; val dy = by - ay; val l2 = dx * dx + dy * dy
        val t = if (l2 == 0f) 0f else (((px - ax) * dx + (py - ay) * dy) / l2).coerceIn(0f, 1f)
        return hypot(px - (ax + t * dx), py - (ay + t * dy))
    }

    companion object {
        @Volatile private var cached: RoadMap? = null
        fun load(ctx: Context): RoadMap = cached ?: synchronized(this) {
            cached ?: parse(ctx.assets.open("velachery_roads.json").bufferedReader().readText()).also { cached = it }
        }
        private fun parse(text: String): RoadMap {
            val d = Json.parse(text) as Map<*, *>
            // nodes: [{id, lat, lon}] (same file the laptop's RoadGraph.from_dict reads)
            val nodes = (d["nodes"] as List<*>).associate { n -> n as Map<*, *>
                n["id"] as String to listOf((n["lat"] as Number).toDouble(), (n["lon"] as Number).toDouble()) }
            val index = nodes.keys.withIndex().associate { (i, k) -> k to i }
            val lats = nodes.values.map { it[0] }
            val lons = nodes.values.map { it[1] }
            val lat0 = (lats.min() + lats.max()) / 2; val lon0 = (lons.min() + lons.max()) / 2
            val tmp = Projection(lat0, lon0)
            fun proj(pts: List<*>) = FloatArray(pts.size * 2).also { a ->
                pts.forEachIndexed { i, p -> val q = p as List<*>; a[2 * i] = tmp.x((q[1] as Number).toDouble()); a[2 * i + 1] = tmp.y((q[0] as Number).toDouble()) }
            }
            val segs = (d["segments"] as List<*>).map { s -> s as Map<*, *>
                val geom = (s["geom"] as? List<*>) ?: listOf(nodes[s["a"]], nodes[s["b"]])
                Segment(s["id"] as String, s["name"] as? String ?: "Unnamed road", s["class"] == "arterial", s["flood_prone"] == true,
                    (s["length_m"] as? Number)?.toLong() ?: 0, proj(geom), index.getValue(s["a"] as String), index.getValue(s["b"] as String))
            }
            val water = (d["water"] as? List<*>).orEmpty().map { w -> val l = w as List<*>
                val f = l.first() as List<*>; val z = l.last() as List<*>
                proj(l) to (l.size > 3 && f[0] == z[0] && f[1] == z[1])
            }
            val nx = FloatArray(nodes.size); val ny = FloatArray(nodes.size)
            nodes.forEach { (k, v) -> val i = index.getValue(k); nx[i] = tmp.x(v[1]); ny[i] = tmp.y(v[0]) }
            return RoadMap(d["name"] as? String ?: "Map", d["license"] as? String ?: "© OpenStreetMap contributors", segs, water, tmp, nx, ny)
        }
    }
}

object MapColors {
    val bg = Color(0xFF0A1020); val water = Color(0xFF173357); val waterLine = Color(0xFF2B5C93)
    val street = Color(0xFF34425C); val arterial = Color(0xFF5B6B88)
    val blocked = Color(0xFFFF5A67); val flooded = Color(0xFF5AA9FF); val passable = Color(0xFF3DDC84); val route = Color(0xFFB794FF)
    val sev = mapOf(5L to Color(0xFFFF5A67), 4L to Color(0xFFFF8A4C), 3L to Color(0xFFFFB547), 2L to Color(0xFF8B97AD), 1L to Color(0xFF8B97AD))
}

sealed interface MapTap {
    data class Incident(val id: String) : MapTap
    data class Road(val segment: Segment) : MapTap
    data class Point(val loc: Loc) : MapTap
}

@Composable
fun NexusMap(map: RoadMap, graph: GraphState?, picked: Loc?, selectedRoad: String?, selectedIncident: String?, picking: Boolean,
             modifier: Modifier = Modifier, route: Route? = null, onTap: (MapTap) -> Unit) {
    var size by remember { mutableStateOf(IntSize.Zero) }
    var scale by remember { mutableFloatStateOf(0f) }
    var offset by remember { mutableStateOf(Offset.Zero) }
    val text = rememberTextMeasurer()
    fun fit(sz: IntSize) {
        val w = map.maxX - map.minX; val h = map.maxY - map.minY
        scale = minOf(sz.width / w, sz.height / h) * 0.95f
        offset = Offset(sz.width / 2f - (map.minX + w / 2) * scale, sz.height / 2f - (map.minY + h / 2) * scale)
    }
    fun toWorld(p: Offset) = Offset((p.x - offset.x) / scale, (p.y - offset.y) / scale)

    Canvas(modifier
        .clipToBounds()
        .onSizeChanged { n ->
            // Keep the same spot in the middle when the panel below grows or shrinks.
            if (scale != 0f && size.width > 0) offset += Offset((n.width - size.width) / 2f, (n.height - size.height) / 2f)
            size = n; if (scale == 0f && n.width > 0) fit(n)
        }
        .pointerInput(map) {
            detectTransformGestures { centroid, pan, zoom, _ ->
                val ns = (scale * zoom).coerceIn(0.02f, 40f); val f = ns / scale
                offset = Offset(centroid.x - (centroid.x - offset.x) * f + pan.x, centroid.y - (centroid.y - offset.y) * f + pan.y); scale = ns
            }
        }
        .pointerInput(map, graph, picking) {
            detectTapGestures(onDoubleTap = { p -> val f = 2f; offset = Offset(p.x - (p.x - offset.x) * f, p.y - (p.y - offset.y) * f); scale *= f }) { p ->
                val w = toWorld(p); val tol = 28f / scale
                val inc = graph?.incidents?.values?.filter { it.st != "resolved" }?.minByOrNull { hypot(map.x(it.loc.lon) - w.x, map.y(it.loc.lat) - w.y) }
                if (inc != null && hypot(map.x(inc.loc.lon) - w.x, map.y(inc.loc.lat) - w.y) < tol) { onTap(MapTap.Incident(inc.id)); return@detectTapGestures }
                if (!picking) map.nearest(w.x, w.y, 16f / scale)?.let { onTap(MapTap.Road(it)); return@detectTapGestures }
                onTap(MapTap.Point(Loc(map.lat(w.y), map.lon(w.x), maxOf(15L, (40f / scale).toLong()), "manual")))
            }
        }) {
        drawRect(MapColors.bg)
        if (scale == 0f) return@Canvas
        val s = scale
        withTransform({ translate(offset.x, offset.y); scale(s, s, Offset.Zero) }) {
            drawPath(map.waterFill, MapColors.water, style = Fill)
            drawPath(map.waterLines, MapColors.waterLine, style = Stroke(2.2f / s))
            drawPath(map.streets, MapColors.street, style = Stroke(1.6f / s, cap = StrokeCap.Round))
            drawPath(map.arterials, MapColors.arterial, style = Stroke(3.4f / s, cap = StrokeCap.Round))
            drawPath(map.floodProne, Color(0x667D8BA3), style = Stroke(1.2f / s, pathEffect = PathEffect.dashPathEffect(floatArrayOf(2f / s, 6f / s))))
            graph?.roads?.values?.forEach { r ->
                val seg = map.byId[r.segmentId] ?: return@forEach
                val c = when (r.status.value) { "blocked" -> MapColors.blocked; "flooded" -> MapColors.flooded; "passable" -> MapColors.passable; else -> null } ?: return@forEach
                drawPath(map.path(seg.pts), c, style = Stroke(5f / s, cap = StrokeCap.Round))
            }
            route?.let { r ->
                drawPath(map.path(r.pts), Color(0xFF0A1020), style = Stroke(9f / s, cap = StrokeCap.Round, join = StrokeJoin.Round))
                drawPath(map.path(r.pts), MapColors.route, style = Stroke(5.5f / s, cap = StrokeCap.Round, join = StrokeJoin.Round))
            }
            selectedRoad?.let { map.byId[it] }?.let { drawPath(map.path(it.pts), Color(0xFF2EE6C5), style = Stroke(6f / s, cap = StrokeCap.Round)) }
        }
        fun screen(l: Loc) = Offset(map.x(l.lon) * s + offset.x, map.y(l.lat) * s + offset.y)
        graph?.resources?.values?.forEach { r ->
            val l = r.location.value ?: return@forEach; val c = screen(l)
            drawRoundRect(if (r.available.value == true) Color(0xFF2EE6C5) else Color(0xFF5B6780), Offset(c.x - 13f, c.y - 13f), Size(26f, 26f),
                androidx.compose.ui.geometry.CornerRadius(8f))
        }
        graph?.incidents?.values?.filter { it.st != "resolved" }?.forEach { i ->
            val c = screen(i.loc); val col = MapColors.sev[i.sev] ?: Color.Gray
            drawCircle(col.copy(alpha = 0.16f), maxOf(22f, i.loc.accuracyM * s), c)
            if (i.id == selectedIncident) drawCircle(col, 30f, c, style = Stroke(4f))
            drawCircle(Color(0xFF0B1220), 19f, c); drawCircle(col, 16f, c)
            val t = text.measure("${i.sev}", TextStyle(color = Color(0xFF0B1220), fontSize = 13.sp, fontWeight = FontWeight.Bold))
            drawText(t, topLeft = Offset(c.x - t.size.width / 2f, c.y - t.size.height / 2f))
        }
        picked?.let { val c = screen(it)
            drawCircle(Color(0xFF2EE6C5), 26f, c, style = Stroke(4f, pathEffect = PathEffect.dashPathEffect(floatArrayOf(10f, 7f))))
            drawCircle(Color(0xFF2EE6C5), 8f, c) }
    }
}
