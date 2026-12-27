# Resource allocation rules

NEXUS recommends; people decide. No resource is dispatched automatically, and no
recommendation is shown as an order.

Code: `core/nexus/optimization/allocator.py` (recommendations),
`core/nexus/node.py` (`approve`, `approval_problems`, `acknowledge_assignment`),
`core/nexus/graph/reducer.py` (state, conflicts, confirmation).
Tests: `tests/test_allocation_safety.py`, `tests/test_allocation_lifecycle.py`,
`tests/test_store_and_reducer.py`.

## 1. Lifecycle of an assignment

```
ASSIGNMENT_PROPOSED  (responder or coordinator)      -> proposed
ASSIGNMENT_APPROVED  (coordinator or admin)          -> awaiting_owner | contested | confirmed
RESOURCE_UPDATED by the resource owner, refs=[approval event id]
                                                     -> confirmed (if not contested)
INCIDENT_UPDATED status=resolved (after owner acceptance)
                                                     -> completed (capacity freed)
ASSIGNMENT_CANCELLED (coordinator or admin)          -> cancelled
CONFLICT_RESOLVED    (coordinator or admin)          -> clears the named conflict
```

```
proposed -> awaiting_owner -> confirmed -> completed
    \            |              |
     \           +---- contested (open conflict) ----+
      \                                              |
       +------------------> cancelled <---------------+
```

Every assignment carries a `confirmation` field, derived the same way on every replica:

| confirmation | Meaning | What a screen must show |
| --- | --- | --- |
| `proposed` | No approval yet | Suggestion only |
| `contested` | Part of an open conflict | Not settled; names the conflict keys (`contested_by`) |
| `awaiting_owner` | Approved; the device that controls the resource has not accepted it | Not yet confirmed; the owner may be out of range or already busy |
| `confirmed` | Approved, not contested, and accepted by the owner (or approved by the owner itself) | Confirmed |
| `completed` | Owner-confirmed, and the incident was then marked resolved (not in conflict) | Done; its units count as free again |
| `cancelled` | Cancelled | History only |

Each state needs evidence from a particular device. An approval made in one partition
cannot be "confirmed" until the owner's signed acceptance arrives, and a booking cannot be
"completed" until the owner had confirmed it. Resolving an incident whose booking was
never accepted leaves the booking `awaiting_owner`, so nobody reads it as delivered help.

A cancellation lists in its `refs` the approval and any owner acceptance this device had
seen (`NexusNode.cancel_assignment`). That is how a later merge tells "cancelled knowing
the owner had accepted" from "cancelled while the owner was accepting".

Owner acceptance is an ordinary `RESOURCE_UPDATED` from the resource's owner whose `refs`
include the approval's event id. Only the owner can produce it, because the event is
signed and the reducer checks `origin == resource.owner`. The timeline records
"Resource owner accepted assignment …". No new event type was needed, so older peers still
accept and relay it.

## 2. Guards at approval time (local device)

`NexusNode.approve()` refuses, in this order:

1. The role lacks `ASSIGNMENT_APPROVED` (HTTP 403).
2. Content problems (HTTP 409), from `approval_problems()`:
   - unknown incident or unknown resource;
   - availability reports conflict, or the resource is reported unavailable;
   - resource type not among the incident's stated needs;
   - not enough free capacity (capacity minus active approved units).

A coordinator may approve anyway with `override=true` **and** a non-empty note. The note
is signed into the event. Overrides are for situations the data does not capture yet; the
reducer still flags them (section 3).

These guards only see what this device knows. Two partitions can each approve within
their own view, so the reducer checks again after merge.

## 3. Conflicts detected after merge (all replicas)

| Kind | Trigger |
| --- | --- |
| `resource_overallocated` | Approved units across several incidents exceed capacity |
| `assignment_exceeds_capacity` | Approved units for a single incident exceed capacity |
| `duplicate_assignment` | Concurrent approvals cover more than one incident's need of a type |
| `incompatible_resource_type` | Approved resource type is not among the incident's needs |
| `unknown_resource` | Approval names a resource no advert defines |
| `concurrent_update` / `concurrent_resource_update` | Concurrent edits to one field (multi-value register) |
| `resource_id_claimed_twice` | Two devices advertised the same resource id |
| `contradictory_road_reports` | Concurrent passable/blocked reports for one segment |
| `cancel_after_owner_accept` | A cancellation did not know of an owner acceptance that exists (cancel and confirm raced). The booking shows cancelled, but the owner may already be on the way; a coordinator must check and resolve |

A conflict never picks a winner. It stays open until a coordinator signs
`CONFLICT_RESOLVED` naming the chosen event, or `null` with a note. The resolution and
its author appear in the incident timeline (the audit trail). An assignment in an open
conflict is `contested` and never `confirmed`.

### Devices with uncertain authority

Approvals, cancellations, resolutions, tombstones and status changes from a device whose
membership may have expired before it signed them are **held for review**, not applied
(MEMBERSHIP_SECURITY_MODEL.md). The same applies to an owner acceptance from such a
device. Held items are listed in the dashboard's Coordination view and in
`/api/overview` (`authority_review`). They are kept, never deleted.

## 3a. Lifecycle cases covered by tests

`tests/test_allocation_lifecycle.py` (all simulated, in-process):

| Case | Expected |
| --- | --- |
| Full lifecycle | proposed -> awaiting_owner -> confirmed -> completed; capacity freed |
| Resolve without owner acceptance | Stays `awaiting_owner`, not `completed` |
| Duplicate acceptances | Idempotent, one timeline entry |
| Acceptance by a non-owner | Ignored; booking not confirmed |
| Resource re-advertised by another device | Owner unchanged; `resource_id_claimed_twice` |
| Approval or cancel by a volunteer (forged event) | Rejected on ingest |
| Stale availability | Approval refused (409) unless overridden with a note |
| Concurrent cancel and confirm across a partition | `cancel_after_owner_accept` until resolved |
| Cancel that knew of the acceptance | No conflict |
| Cancel then reassign | New booking independent of the old one |
| Restart between approval and acceptance | State identical after reopening the file store |
| Event order | Same result for every delivery order |
| Badge vs rationale | Distance and ETA in the badge equal the numbers in the text |

## 4. Recommendation engine

**Demand:** open primary incidents × stated needs, minus units already covered by
active approved assignments.
**Supply:** resources that are available, not conflicted, updated within the last 2 hours,
with free capacity.

A candidate pair is feasible only if all of these hold:

- type matches the need;
- free capacity > 0;
- availability is known and not in conflict;
- the resource is fresh (within `stale_after`, 2 h by default);
- a route exists for the resource's travel mode that avoids known-impassable segments.

Travel modes (`geo/routing.py`): boat 2.5 m/s, vehicle 5.5 m/s, walk 1.0 m/s.

| Segment status | vehicle | walk | boat |
| --- | --- | --- | --- |
| passable | normal | normal | carried or towed, 1.2 m/s |
| unknown, flood-prone | ×1.5 penalty | ×1.5 penalty | boat speed |
| flooded | impassable | allowed, ×4 penalty (wading) | boat speed |
| blocked | impassable | impassable | **allowed** |

Boats may cross segments reported "blocked", because in this model a blocked road is
usually blocked by water. This is a modelling choice to review with field responders
(see KNOWN_LIMITATIONS.md).

**Objective (both solvers):**
minimise Σ urgency × travel minutes × x + Σ urgency × 240 × unmet units, where
urgency = severity/5 × (0.4 + 0.6 × confidence) + 0.1 × min(1, people/20).

**Solvers:**

- `greedy`: incidents by urgency, then nearest feasible unit. It is the deterministic
  baseline.
- `mincost`: OR-Tools min-cost flow. It falls back to SciPy Hungarian on unit-expanded
  matrices, then to greedy.

Every recommendation carries a rationale, alternatives, assumptions and warnings. Unmet
demand is reported explicitly (for example "no vehicle route", "no free capacity"); it is
never hidden. Confidence and severity come from reports, and AI detections are labelled as
such. A recommendation for an unverified incident says so.

Distance and ETA come from the same routed path. The rationale text and the
recommendation badge print the same rounded numbers (`dist_km` to 0.01 km, ETA to 0.1
minute). Earlier the text quoted the road route only (without the walk to and from the nearest
road) and rounded the ETA to whole minutes, while the badge used route plus walk and one
decimal, so the two could disagree.

Results: BENCHMARK_REPORT.md, section Allocation.
