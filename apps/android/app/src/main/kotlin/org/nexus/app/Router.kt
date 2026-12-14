package org.nexus.app

import java.util.PriorityQueue
import kotlin.math.hypot

/** A route on the offline map. [pts] are world coordinates (metres) from start to destination. */
class Route(val mode: String, val segments: List<String>, val pts: FloatArray, val distanceM: Double, val travelS: Double, val warnings: List<String>)

/**
 * Offline routing on the bundled OSM graph, using the road reports this phone knows about.
 * Same costs as the laptop (core/nexus/geo/routing.py `_edge_cost`), so both pick the same routes:
 * blocked = impassable except by boat; flooded = impassable by vehicle, wading x4 on foot, normal by boat;
 * a flood-prone road with no report costs 1.5x.
 */
object Router {
    val SPEEDS = mapOf("walk" to 1.0, "vehicle" to 5.5, "boat" to 2.5)

    private fun cost(seg: Segment, len: Double, mode: String, st: String): Double? {
        if (st == "blocked" && mode != "boat") return null
        if (st == "flooded") return when (mode) { "vehicle" -> null; "walk" -> len / SPEEDS.getValue("walk") * 4.0; else -> len / SPEEDS.getValue("boat") }
        if (mode == "boat") return if (st == "passable" || !seg.floodProne) len / 1.2 else len / SPEEDS.getValue("boat")
        var c = len / SPEEDS.getValue(mode)
        if (st == "unknown" && seg.floodProne) c *= 1.5
        return c
    }

    private fun geomLen(p: FloatArray): Double { var d = 0.0; for (i in 0 until p.size - 2 step 2) d += hypot(p[i + 2] - p[i], p[i + 3] - p[i + 1]).toDouble(); return d }

    private class Adj(val to: Int, val seg: Segment, val len: Double)
    private val adjCache = HashMap<RoadMap, Array<MutableList<Adj>>>()
    private fun adjacency(map: RoadMap) = synchronized(adjCache) {
        adjCache.getOrPut(map) {
            val a = Array(map.nx.size) { mutableListOf<Adj>() }
            for (s in map.segments) { val len = if (s.lengthM > 0) s.lengthM.toDouble() else geomLen(s.pts); a[s.a].add(Adj(s.b, s, len)); a[s.b].add(Adj(s.a, s, len)) }
            a
        }
    }

    fun nearestNode(map: RoadMap, x: Float, y: Float): Int {
        var best = 0; var bd = Float.MAX_VALUE
        for (i in map.nx.indices) { val d = hypot(map.nx[i] - x, map.ny[i] - y); if (d < bd) { bd = d; best = i } }
        return best
    }

    /** A* from world point (sx,sy) to (dx,dy). [status] maps segment id to blocked/flooded/passable. Null if unreachable. */
    fun route(map: RoadMap, sx: Float, sy: Float, dx: Float, dy: Float, mode: String, status: Map<String, String>): Route? {
        val adj = adjacency(map)
        val src = nearestNode(map, sx, sy); val dst = nearestNode(map, dx, dy)
        val vmax = SPEEDS.values.max()
        fun h(n: Int) = hypot(map.nx[n] - map.nx[dst], map.ny[n] - map.ny[dst]) / vmax
        val dist = DoubleArray(map.nx.size) { Double.POSITIVE_INFINITY }; val prev = arrayOfNulls<Adj>(map.nx.size); val from = IntArray(map.nx.size) { -1 }
        val seen = BooleanArray(map.nx.size)
        val pq = PriorityQueue<Pair<Double, Int>>(compareBy { it.first })
        dist[src] = 0.0; pq.add(h(src) to src)
        while (pq.isNotEmpty()) {
            val n = pq.poll()!!.second
            if (seen[n]) continue; seen[n] = true
            if (n == dst) break
            for (e in adj[n]) {
                val c = cost(e.seg, e.len, mode, status[e.seg.id] ?: "unknown") ?: continue
                val ng = dist[n] + c
                if (ng < dist[e.to]) { dist[e.to] = ng; prev[e.to] = e; from[e.to] = n; pq.add((ng + h(e.to)) to e.to) }
            }
        }
        if (dist[dst].isInfinite()) return null
        // walk back, collecting segments and geometry in travel order
        val segs = ArrayList<Segment>(); val forward = ArrayList<Boolean>(); var cur = dst; var d = 0.0
        while (cur != src) { val e = prev[cur]!!; segs.add(e.seg); forward.add(e.seg.b == cur); d += e.len; cur = from[cur] }
        segs.reverse(); forward.reverse()
        val pts = ArrayList<Float>().apply { add(sx); add(sy); add(map.nx[src]); add(map.ny[src]) }
        segs.forEachIndexed { i, s -> val p = s.pts; val n = p.size / 2
            for (k in 0 until n) { val j = if (forward[i]) k else n - 1 - k; add2(pts, p[2 * j], p[2 * j + 1]) } }
        add2(pts, dx, dy)
        val warnings = mutableListOf<String>()
        val flooded = segs.count { status[it.id] == "flooded" }
        val unknownFp = segs.count { it.floodProne && status[it.id] == null }
        if (flooded > 0) warnings += "Crosses $flooded road${if (flooded > 1) "s" else ""} reported flooded"
        if (unknownFp > 0) warnings += "$unknownFp flood-prone road${if (unknownFp > 1) "s" else ""} with no recent report"
        val approach = hypot(sx - map.nx[src], sy - map.ny[src]) + hypot(dx - map.nx[dst], dy - map.ny[dst])
        return Route(mode, segs.map { it.id }, pts.toFloatArray(), d + approach, dist[dst] + approach / SPEEDS.getValue("walk"), warnings)
    }
    private fun add2(l: ArrayList<Float>, x: Float, y: Float) { l.add(x); l.add(y) }
}
