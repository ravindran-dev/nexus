package org.nexus.core

import kotlin.random.Random
import kotlin.test.Test
import kotlin.test.assertEquals

/** The compact Register (Phase 3) must behave exactly like the plain map version it replaced. */
class RegisterTest {
    private class MapRegister<T> {
        val heads = LinkedHashMap<String, T>()
        fun write(eventId: String, value: T, refs: List<String>) { refs.forEach { heads.remove(it) }; heads[eventId] = value }
        val conflicted get() = heads.values.distinct().size > 1
        val value: T? get() = if (heads.values.distinct().size > 1) heads[heads.keys.sorted().first()] else heads.values.firstOrNull()
        fun resolve(chosen: String, refs: List<String>) { if (chosen in heads) refs.filter { it != chosen }.forEach { heads.remove(it) } }
    }

    @Test fun matchesTheMapRegisterOnRandomHistories() {
        repeat(500) { seed ->
            val rnd = Random(seed)
            val a = Register<String?>(); val b = MapRegister<String?>()
            val ids = ArrayList<String>()
            repeat(rnd.nextInt(1, 30)) { step ->
                val pick = { if (ids.isEmpty()) emptyList() else List(rnd.nextInt(0, 3)) { ids[rnd.nextInt(ids.size)] }.distinct() }
                if (rnd.nextInt(5) == 0 && ids.isNotEmpty()) {
                    val chosen = ids[rnd.nextInt(ids.size)]; val refs = pick()
                    a.resolve(chosen, refs); b.resolve(chosen, refs)
                } else {
                    val id = "e%03d-%d".format(rnd.nextInt(1000), step)
                    val v = listOf("passable", "blocked", "flooded", null)[rnd.nextInt(4)]
                    val refs = pick()
                    a.write(id, v, refs); b.write(id, v, refs); ids += id
                }
                assertEquals(b.heads.toList(), a.heads.toList(), "heads, seed $seed")
                assertEquals(b.conflicted, a.conflicted, "conflicted, seed $seed")
                assertEquals(b.value, a.value, "value, seed $seed")
            }
        }
    }
}
