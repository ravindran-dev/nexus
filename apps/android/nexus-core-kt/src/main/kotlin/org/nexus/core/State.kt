package org.nexus.core

/**
 * Causal multi-value register, same semantics as graph/reducer.py Register.
 *
 * Almost every field has exactly one head, so that case is held in two fields; a map is made only
 * while concurrent writes leave several heads (Phase 3: about 40% less heap per incident).
 */
class Register<T> {
    private var oneId: String? = null
    private var oneValue: T? = null
    private var many: LinkedHashMap<String, T>? = null

    /** Current heads, event id -> value, in write order. */
    @Suppress("UNCHECKED_CAST")
    val heads: Map<String, T> get() = many ?: oneId?.let { mapOf(it to oneValue as T) } ?: emptyMap()

    fun write(eventId: String, value: T, refs: List<String>) {
        val m = many
        if (m != null) { refs.forEach { m.remove(it) }; m[eventId] = value; settle(); return }
        if (oneId != null && oneId in refs) oneId = null
        if (oneId == null) { oneId = eventId; oneValue = value; return }
        @Suppress("UNCHECKED_CAST")
        many = linkedMapOf(oneId!! to oneValue as T, eventId to value); oneId = null; oneValue = null
    }

    fun resolve(chosen: String, refs: List<String>) {
        val m = many ?: return              // a single head is already resolved
        if (chosen in m) { refs.filter { it != chosen }.forEach { m.remove(it) }; settle() }
    }

    /** Back to the compact form once a single head is left. */
    private fun settle() {
        val m = many ?: return
        if (m.size <= 1) { many = null; m.entries.firstOrNull()?.let { oneId = it.key; oneValue = it.value } }
    }

    val conflicted get() = many?.values?.distinct()?.let { it.size > 1 } ?: false
    val value: T? get() {
        val m = many ?: return oneValue
        return if (m.values.distinct().size > 1) m[m.keys.sorted().first()] else m.values.firstOrNull()
    }
}

data class Loc(val lat: Double, val lon: Double, val accuracyM: Long, val source: String) {
    fun payload(): Map<String, Any?> = mapOf("lat_e7" to Math.round(lat * 1e7), "lon_e7" to Math.round(lon * 1e7),
        "accuracy_m" to accuracyM, "source" to source, "label" to null)
    companion object {
        fun of(m: Any?): Loc { val p = m as Map<*, *>
            return Loc((p["lat_e7"] as Long) / 1e7, (p["lon_e7"] as Long) / 1e7, p["accuracy_m"] as Long, p["source"] as String) }
    }
}

data class TimelineItem(val at: Long, val by: String, val summary: String, val hops: Int)
data class Observation(val id: String, val description: String, val stance: String, val sourceType: String, val by: String, val at: Long)
data class Need(val type: String, val units: Long)

class Incident(val id: String, val title: String, val category: String, val description: String, val loc: Loc,
               val createdAt: Long, val createdBy: String, val authority: String = "valid") {
    val status = Register<String>(); val severity = Register<Long>(); val people = Register<Long?>(); val needs = Register<List<Need>>()
    val observations = ArrayList<Observation>(); val timeline = ArrayList<TimelineItem>()
    val assigned = LinkedHashMap<String, String>() // assignment id -> resource id (approved, not cancelled)
    var updatedAt = createdAt
    val sev get() = severity.value ?: 1
    val st get() = status.value ?: "reported"
    val conflicted get() = status.conflicted || severity.conflicted
    /** Distinct devices that reported or supported this incident (contradictions counted separately). */
    val sources get() = (listOf(createdBy) + observations.filter { it.stance == "supports" }.map { it.by }).distinct().size
    val contradictions get() = observations.count { it.stance == "contradicts" }
}

class Resource(val id: String, val owner: String) {
    var type = ""; var name = ""; var updatedAt = 0L
    val available = Register<Boolean>(); val capacity = Register<Long>(); val location = Register<Loc>()
}

class Road(val segmentId: String) { val status = Register<String>(); var updatedAt = 0L; var by = "" }

/** Deterministic fold of the applied event set (ordered by logical clock, then event id). */
class GraphState(group: GroupConfig) {
    val membership = Membership(group)
    val incidents = LinkedHashMap<String, Incident>()
    val resources = LinkedHashMap<String, Resource>()
    val roads = HashMap<String, Road>()
    var eventCount = 0
    /** event id -> (status, reason) for events whose author authority is in doubt (Authority.kt). */
    var authority: Map<String, Pair<String, String>> = emptyMap()
    data class Held(val eventId: String, val type: String, val origin: String, val status: String, val reason: String)
    val authorityReview = ArrayList<Held>()
    val rejected = ArrayList<Pair<String, String>>()

    @Suppress("UNCHECKED_CAST")
    fun apply(e: Event) {
        eventCount++
        val p = e.payload; val t = e.type
        try {
            if (t == "MEMBERSHIP_GRANTED") { membership.applyGrant(e.id, e.origin, p); return }
            if (t == "MEMBERSHIP_REVOKED") { membership.applyRevocation(e.origin, p); return }
            if (membership.isValidAuthor(e.origin, e.seq, e.createdAt) != null) return
            val role = membership.roleOf(e.origin)
            if (!Roles.canEmit(role, t)) return
            val auth = authority[e.id]
            if (auth != null) {
                if (auth.first == "backdated") { rejected += e.id to "backdated_after_expiry"; return }
                // This core does not derive owner acknowledgements, so only privileged types are held here.
                if (t in Authority.PRIVILEGED || (t == "INCIDENT_UPDATED" && p["status"] != null)) {
                    authorityReview += Held(e.id, t, e.origin, auth.first, auth.second); return
                }
            }
            val tl = { key: Incident?, s: String -> key?.timeline?.add(TimelineItem(e.createdAt, e.origin, s, e.hops)) }
            when (t) {
                "INCIDENT_CREATED" -> {
                    val i = Incident(e.id, p["title"] as String, p["category"] as String, p["description"] as String, Loc.of(p["location"]), e.createdAt, e.origin, auth?.first ?: "valid")
                    i.status.write(e.id, "reported", emptyList()); i.severity.write(e.id, p["severity"] as Long, emptyList())
                    i.people.write(e.id, p["people_affected"] as Long?, emptyList()); i.needs.write(e.id, needs(p["needs"]), emptyList())
                    incidents[e.id] = i; tl(i, "Incident reported: ${i.title}")
                }
                "INCIDENT_UPDATED" -> {
                    val i = incidents[p["incident_id"]] ?: return
                    (p["status"] as String?)?.let { if (!Roles.canSetStatus(role, it)) return }
                    val ch = ArrayList<String>()
                    (p["status"] as String?)?.let { i.status.write(e.id, it, e.refs.filter { r -> r in i.status.heads }); ch += "status=$it" }
                    (p["severity"] as Long?)?.let { i.severity.write(e.id, it, e.refs.filter { r -> r in i.severity.heads }); ch += "severity=$it" }
                    (p["people_affected"] as Long?)?.let { i.people.write(e.id, it, e.refs.filter { r -> r in i.people.heads }); ch += "people=$it" }
                    p["needs"]?.let { i.needs.write(e.id, needs(it), e.refs.filter { r -> r in i.needs.heads }); ch += "needs" }
                    i.updatedAt = maxOf(i.updatedAt, e.createdAt)
                    val note = p["note"] as? String
                    tl(i, "Updated " + ch.joinToString(", ") + if (!note.isNullOrEmpty()) " - $note" else "")
                }
                "INCIDENT_OBSERVATION" -> {
                    val i = incidents[p["incident_id"] as String? ?: return] ?: return
                    i.observations += Observation(e.id, p["description"] as String, p["stance"] as? String ?: "supports", p["source_type"] as? String ?: "human", e.origin, e.createdAt)
                    i.updatedAt = maxOf(i.updatedAt, e.createdAt)
                    tl(i, "Observation (${p["stance"] ?: "supports"}): ${(p["description"] as String).take(80)}")
                }
                "RESOURCE_ADVERTISEMENT" -> {
                    val rid = p["resource_id"] as String
                    val r = resources[rid]?.also { if (it.owner != e.origin) return } ?: Resource(rid, e.origin)
                    r.type = p["resource_type"] as String; r.name = p["name"] as String; r.updatedAt = e.createdAt
                    r.available.write(e.id, p["available"] as Boolean, e.refs.filter { it in r.available.heads })
                    r.capacity.write(e.id, p["capacity"] as Long, e.refs.filter { it in r.capacity.heads })
                    r.location.write(e.id, Loc.of(p["location"]), e.refs.filter { it in r.location.heads })
                    resources[rid] = r
                }
                "RESOURCE_UPDATED" -> {
                    val r = resources[p["resource_id"]] ?: return
                    if (e.origin != r.owner && role !in Roles.COORD_ROLES) return
                    (p["available"] as Boolean?)?.let { r.available.write(e.id, it, e.refs.filter { x -> x in r.available.heads }) }
                    (p["capacity"] as Long?)?.let { r.capacity.write(e.id, it, e.refs.filter { x -> x in r.capacity.heads }) }
                    p["location"]?.let { r.location.write(e.id, Loc.of(it), e.refs.filter { x -> x in r.location.heads }) }
                    r.updatedAt = maxOf(r.updatedAt, e.createdAt)
                }
                "ROAD_STATUS" -> {
                    val sid = p["segment_id"] as String
                    val r = roads.getOrPut(sid) { Road(sid) }
                    r.status.write(e.id, p["status"] as String, e.refs.filter { it in r.status.heads })
                    r.updatedAt = maxOf(r.updatedAt, p["observed_at"] as Long); r.by = e.origin
                }
                "ASSIGNMENT_APPROVED" -> {
                    if (role !in Roles.COORD_ROLES) return
                    val i = incidents[p["incident_id"]] ?: return
                    if (p["assignment_id"] in i.assigned) return
                    i.assigned[p["assignment_id"] as String] = p["resource_id"] as String
                    tl(i, "Assigned ${p["resource_id"]} x${p["units"]} (approved by coordinator)")
                }
                "ASSIGNMENT_CANCELLED" -> {
                    if (role !in Roles.COORD_ROLES) return
                    incidents.values.firstOrNull { p["assignment_id"] in it.assigned }?.let { it.assigned.remove(p["assignment_id"]); tl(it, "Assignment cancelled: ${p["reason"]}") }
                }
                "CONFLICT_RESOLVED" -> {
                    if (role !in Roles.COORD_ROLES) return
                    val chosen = p["chosen_event_id"] as String? ?: return
                    val (kind, rest) = (p["conflict_key"] as String).split(":", limit = 2).let { it[0] to it.getOrElse(1) { "" } }
                    when (kind) {
                        "incident_field" -> { val (iid, f) = rest.split(":", limit = 2).let { it[0] to it.getOrElse(1) { "" } }
                            incidents[iid]?.let { i -> when (f) { "status" -> i.status; "severity" -> i.severity; "needs" -> i.needs; "people_affected" -> i.people; else -> null }?.resolve(chosen, e.refs) } }
                        "resource_field" -> { val rid = rest.substringBeforeLast(":"); val f = rest.substringAfterLast(":")
                            resources[rid]?.let { r -> when (f) { "available" -> r.available; "capacity" -> r.capacity; "location" -> r.location; else -> null }?.resolve(chosen, e.refs) } }
                        "road" -> roads[rest]?.status?.resolve(chosen, e.refs)
                    }
                }
                "TOMBSTONE" -> incidents.remove(p["target_event_id"])
            }
        } catch (x: Exception) { /* a malformed payload never breaks the fold */ }
    }

    private fun needs(v: Any?): List<Need> = (v as? List<*>).orEmpty().mapNotNull { n ->
        (n as? Map<*, *>)?.let { Need(it["resource_type"] as String, it["units"] as Long) } }

    companion object {
        fun build(group: GroupConfig, events: List<Event>) = GraphState(group).also { g ->
            g.authority = Authority.classify(group, events)
            events.sortedWith(compareBy<Event>({ it.lamport }, { it.id })).forEach(g::apply)
        }
    }
}

/** Payloads in the exact normalized form the Python schemas produce (all defaults present). */
object Payloads {
    fun now() = System.currentTimeMillis()
    fun incident(category: String, title: String, description: String, loc: Loc, severity: Int, people: Int?, needs: List<Need>) = mapOf(
        "category" to category, "title" to title, "description" to description, "location" to loc.payload(), "severity" to severity.toLong(),
        "people_affected" to people?.toLong(), "needs" to needs.map { mapOf("resource_type" to it.type, "units" to it.units) },
        "observed_at" to now(), "evidence_refs" to emptyList<String>(), "review_after_ms" to null, "synthetic" to false)

    fun observation(incidentId: String, category: String, description: String, loc: Loc, urgency: Long, stance: String) = mapOf(
        "incident_id" to incidentId, "category" to category, "description" to description, "location" to loc.payload(),
        "observed_at" to now(), "reported_urgency" to urgency, "source_type" to "human", "stance" to stance,
        "detection" to null, "evidence_ref" to null, "synthetic" to false)

    fun incidentUpdate(incidentId: String, status: String?, note: String = "") = mapOf("incident_id" to incidentId, "status" to status,
        "severity" to null, "people_affected" to null, "needs" to null, "note" to note)

    fun road(segmentId: String, status: String, note: String = "") = mapOf("segment_id" to segmentId, "status" to status, "observed_at" to now(), "note" to note)

    fun resource(id: String, type: String, name: String, capacity: Int, loc: Loc) = mapOf("resource_id" to id, "resource_type" to type,
        "name" to name, "capacity" to capacity.toLong(), "available" to true, "location" to loc.payload(), "capabilities" to emptyList<String>(),
        "constraints" to "", "synthetic" to false)

    fun resourceUpdate(id: String, available: Boolean) = mapOf("resource_id" to id, "available" to available, "capacity" to null, "location" to null, "note" to "")
}
