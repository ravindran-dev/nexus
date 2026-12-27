"""Phase 2.1 booking lifecycle:

    proposed -> awaiting_owner -> confirmed -> completed
                     |               |
                     +-> cancelled <-+          contested: any open conflict on the booking

A coordinator's approval is tentative until the device that controls the resource accepts it.
Two disconnected coordinators can both approve; neither booking is authoritative until the
partitions merge and a human settles the clash (docs/RESOURCE_ALLOCATION_RULES.md)."""
import random

import pytest

from nexus.graph.reducer import reduce_events, state_digest
from nexus.protocol.envelope import EventType as E
from nexus.storage.store import EventStore
from nexus.node import NexusNode, NodeConfig
from nexus.protocol.envelope import build_envelope
from nexus.scenario import grid_loc, load_test_grid
from tests.test_allocation_safety import sync, world  # noqa: F401  (pytest fixture)


def conf(node, aid):
    return node.state()["assignments"][aid]["confirmation"]


def test_full_lifecycle_to_completed_frees_capacity(world):
    w = world
    w["north"].approve(w["roof"], "boat-1", 1, "asg-1")
    assert conf(w["north"], "asg-1") == "awaiting_owner"
    sync(w["nodes"])
    w["crew"].acknowledge_assignment("asg-1")
    sync(w["nodes"])
    assert conf(w["north"], "asg-1") == "confirmed"
    assert "only 0 of 1" in " ".join(w["south"].approval_problems(w["school"], "boat-1", 1))
    w["north"].update_incident(w["roof"], status="resolved", note="family evacuated")
    sync(w["nodes"])
    assert {conf(n, "asg-1") for n in w["nodes"]} == {"completed"}
    assert w["south"].approval_problems(w["school"], "boat-1", 1) == []     # boat free again
    w["south"].approve(w["school"], "boat-1", 1, "asg-2")
    sync(w["nodes"])
    assert w["admin"].state()["conflicts"] == []                           # completed booking holds no capacity


def test_resolving_an_unconfirmed_booking_does_not_complete_it(world):
    w = world
    w["north"].approve(w["roof"], "boat-1", 1, "asg-1")
    w["north"].update_incident(w["roof"], status="resolved")
    assert conf(w["north"], "asg-1") == "awaiting_owner"                   # never completes without the owner


def test_duplicate_owner_confirmations_are_idempotent(world):
    w = world
    w["north"].approve(w["roof"], "boat-1", 1, "asg-1")
    sync(w["nodes"])
    first = w["crew"].acknowledge_assignment("asg-1")
    w["crew"].acknowledge_assignment("asg-1", note="again")
    sync(w["nodes"])
    a = w["admin"].state()["assignments"]["asg-1"]
    assert a["confirmation"] == "confirmed" and a["owner_ack"]["event_id"] == first.event_id
    assert w["admin"].state()["conflicts"] == []


def test_ack_from_a_device_that_does_not_own_the_resource_is_refused(world):
    w = world
    w["north"].approve(w["roof"], "boat-1", 1, "asg-1")
    sync(w["nodes"])
    with pytest.raises(PermissionError):
        w["medic"].acknowledge_assignment("asg-1")
    # A hand-made acknowledgement from the wrong device is rejected by every replica.
    appr = w["admin"].state()["assignments"]["asg-1"]["approval"]["event_id"]
    w["medic"].create(E.RESOURCE_UPDATED, {"resource_id": "boat-1", "note": "I'll take it"}, refs=[appr])
    sync(w["nodes"])
    assert conf(w["admin"], "asg-1") == "awaiting_owner"


def test_resource_cannot_change_owner_by_readvertising(world):
    w = world
    w["medic"].create(E.RESOURCE_ADVERTISEMENT, {"resource_id": "boat-1", "resource_type": "boat", "name": "Hijacked",
                                                 "capacity": 5, "available": True,
                                                 "location": grid_loc(w["medic"].road_graph, "n05")})
    sync(w["nodes"])
    st = w["admin"].state()
    assert st["resources"]["boat-1"]["owner"] == w["crew"].node_id
    assert any(c["kind"] == "resource_id_claimed_twice" for c in st["conflicts"])


def test_unauthorised_approval_and_cancel_are_rejected(world):
    w = world
    with pytest.raises(PermissionError):
        w["medic"].approve(w["roof"], "boat-1", 1, "asg-x")
    with pytest.raises(PermissionError):
        w["medic"].cancel_assignment("asg-x", "not mine")
    # Signed by a modified volunteer app that skips the local check: every replica rejects it.
    seq, lamport = w["medic"].store.next_local_clocks(w["medic"].node_id)
    forged = build_envelope(signer=w["medic"].identity, event_type=E.ASSIGNMENT_APPROVED, author_seq=seq,
                            logical_clock=lamport, payload={"assignment_id": "asg-x", "incident_id": w["roof"],
                                                            "resource_id": "boat-1", "units": 1, "note": ""})
    result = w["admin"].replica.ingest(forged.to_dict(), "test")
    st = w["admin"].state()
    assert "asg-x" not in st["assignments"]
    assert result.startswith("rejected") or any(r["reason"] == "approval_requires_coordinator" for r in st["rejected"]), result


def test_stale_availability_blocks_approval_until_resolved(world):
    w = world
    w["crew"].update_resource("boat-1", available=False)
    sync(w["nodes"])
    with pytest.raises(ValueError, match="unavailable"):
        w["north"].approve(w["roof"], "boat-1", 1, "asg-1")
    # Two devices disagree about availability: approval refused until a human resolves it.
    w["crew"].update_resource("boat-1", available=True)
    w["north"].update_resource("boat-1", available=False)
    sync(w["nodes"])
    with pytest.raises(ValueError, match="conflict"):
        w["north"].approve(w["roof"], "boat-1", 1, "asg-1")


def test_concurrent_cancel_and_confirm_is_raised_not_hidden(world):
    w = world
    w["north"].approve(w["roof"], "boat-1", 1, "asg-1")
    sync(w["nodes"])
    # Without hearing from each other: the crew accepts, the coordinator cancels.
    w["crew"].acknowledge_assignment("asg-1")
    w["north"].cancel_assignment("asg-1", "sending boat elsewhere")
    sync(w["nodes"])
    for n in w["nodes"]:
        st = n.state()
        assert st["assignments"]["asg-1"]["confirmation"] == "cancelled"
        assert [c["kind"] for c in st["conflicts"]] == ["cancel_after_owner_accept"]
    # A coordinator records that the crew was told; the conflict closes on every device.
    key = w["admin"].state()["conflicts"][0]["key"]
    w["north"].resolve_conflict(key, None, "crew informed by radio")
    sync(w["nodes"])
    assert all(n.state()["conflicts"] == [] for n in w["nodes"])


def test_cancel_that_knew_of_the_acceptance_is_not_a_conflict(world):
    w = world
    w["north"].approve(w["roof"], "boat-1", 1, "asg-1")
    sync(w["nodes"])
    w["crew"].acknowledge_assignment("asg-1")
    sync(w["nodes"])
    w["north"].cancel_assignment("asg-1", "incident handled by fire service")
    sync(w["nodes"])
    assert w["admin"].state()["conflicts"] == []
    assert conf(w["admin"], "asg-1") == "cancelled"


def test_cancel_and_reassign(world):
    w = world
    w["north"].approve(w["roof"], "boat-1", 1, "asg-1")
    w["north"].cancel_assignment("asg-1", "reassigning")
    w["north"].approve(w["school"], "boat-1", 1, "asg-2")
    sync(w["nodes"])
    st = w["admin"].state()
    assert st["assignments"]["asg-1"]["confirmation"] == "cancelled"
    assert st["assignments"]["asg-2"]["confirmation"] == "awaiting_owner"
    assert st["conflicts"] == []


def test_restart_during_confirmation_keeps_the_booking_pending(world, tmp_path):
    w = world
    w["north"].approve(w["roof"], "boat-1", 1, "asg-1")
    # The boat crew's phone keeps its log on disk; it restarts before accepting.
    db = tmp_path / "crew.db"
    store = EventStore(db)
    crew = NexusNode(w["crew"].identity, w["crew"].group, store, NodeConfig(display_name="crew"), load_test_grid())
    for e in sorted({e.event_id: e for n in w["nodes"] for e in n.store.events()}.values(), key=lambda e: e.lamport):
        crew.replica.ingest(e.to_dict(), "test")
    assert conf(crew, "asg-1") == "awaiting_owner"
    store.close()
    crew2 = NexusNode(w["crew"].identity, w["crew"].group, EventStore(db), NodeConfig(display_name="crew"), load_test_grid())
    assert conf(crew2, "asg-1") == "awaiting_owner"                       # survived the restart, still pending
    ack = crew2.acknowledge_assignment("asg-1")
    sync(w["nodes"])
    w["admin"].replica.ingest(ack.to_dict(), "test")
    assert conf(w["admin"], "asg-1") == "confirmed"


def test_lifecycle_is_order_independent(world):
    w = world
    w["north"].approve(w["roof"], "boat-1", 1, "asg-1")
    sync(w["nodes"])
    w["crew"].acknowledge_assignment("asg-1")
    w["north"].cancel_assignment("asg-1", "race")
    w["south"].approve(w["school"], "boat-1", 1, "asg-2", note="override in test", override=True)
    w["north"].update_incident(w["roof"], status="resolved")
    evs = list({e.event_id: e for n in w["nodes"] for e in n.store.events()}.values())
    want = state_digest(reduce_events(w["admin"].group, evs))
    rng = random.Random(3)
    for _ in range(5):
        rng.shuffle(evs)
        assert state_digest(reduce_events(w["admin"].group, evs)) == want


def test_recommendation_badge_and_rationale_quote_the_same_numbers(world):
    """Phase 2.1 bug: the badge showed the full trip (1.24 km) while the rationale quoted the
    road-only length (1.18 km). Both now come from one rounded value."""
    import re
    recs = world["north"].recommendations()["recommendations"]
    assert recs
    for r in recs:
        km = re.search(r"([\d.]+) km", r["rationale"]).group(1)
        eta = re.search(r"ETA ~([\d.]+) min", r["rationale"]).group(1)
        assert float(km) == r["distance_km"] and float(eta) == r["eta_min"], r["rationale"]
