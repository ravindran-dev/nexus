"""Phase 2D: storage failure modes. Each test names exactly what it shows; crash durability
under SIGKILL is measured separately by benchmarks/run_all.py (bench_durability)."""
import json
import sqlite3

import pytest

from nexus.protocol.envelope import EventType as E, Priority
from nexus.scenario import make_node
from nexus.storage.store import EventStore, StoreCorruptedError
from tests.conftest import incident_payload


def sos(node, k=0):
    return node.create(E.INCIDENT_CREATED, incident_payload(node.road_graph, title=f"SOS {k}", severity=5),
                       priority=Priority.CRITICAL)


def test_full_storage_fails_loudly_without_a_sequence_gap(boot, tmp_path):
    node = make_node(boot, 1, EventStore(tmp_path / "e.db"))
    db = node.store._db
    used = db.execute("PRAGMA page_count").fetchone()[0]
    db.execute(f"PRAGMA max_page_count={used + 3}")       # the disk is almost full
    ok, failed = [], 0
    for k in range(200):
        try:
            ok.append(sos(node, k))
        except sqlite3.OperationalError as exc:
            assert "full" in str(exc)
            failed += 1
            if failed > 3:
                break
    assert ok and failed                                   # the caller is told: nothing is acknowledged silently
    assert node.store.max_seq(node.node_id) == ok[-1].seq == len(ok)   # no reserved-but-unused seq
    db.execute("PRAGMA max_page_count=1073741823")         # space freed
    again = sos(node, 999)
    assert again.seq == ok[-1].seq + 1
    node.store.close()
    reopened = EventStore(tmp_path / "e.db")
    assert all(reopened.has_event(e.event_id) for e in ok + [again])


def test_unsynchronised_sos_survives_restart_and_is_offered_first(boot, tmp_path):
    a = make_node(boot, 1, EventStore(tmp_path / "a.db"))
    a.create(E.ROAD_STATUS, {"segment_id": "s1", "status": "flooded", "observed_at": 1, "note": ""}, priority=Priority.LOW)
    report = sos(a)
    a.store.close()                                        # power cut before any peer was met
    a2 = make_node(boot, 1, EventStore(tmp_path / "a.db"))
    assert a2.store.get_event(report.event_id) is not None
    first = a2.store.missing_for({"vv": {}, "extras": {}}, local_origin=a2.node_id)
    own = [e for e in first if e.origin == a2.node_id]
    assert own[0].event_id == report.event_id              # critical reports go out before routine ones


def test_corrupted_file_is_detected_on_open(tmp_path):
    p = tmp_path / "e.db"
    st = EventStore(p)
    st._db.execute("CREATE TABLE filler(x)")
    for i in range(300):
        st._db.execute("INSERT INTO filler VALUES(?)", ("x" * 500,))
    st._db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    st.close()
    raw = bytearray(p.read_bytes())
    for off in range(4096 * 2, min(len(raw), 4096 * 6)):     # scribble over interior pages
        raw[off] = 0x5A
    p.write_bytes(bytes(raw))
    with pytest.raises(StoreCorruptedError):
        EventStore(p)


def test_not_a_database_is_detected(tmp_path):
    p = tmp_path / "e.db"
    p.write_bytes(b"this is not sqlite" * 300)
    with pytest.raises(StoreCorruptedError):
        EventStore(p)


def test_tampered_event_body_is_reported(boot, tmp_path):
    node = make_node(boot, 1, EventStore(tmp_path / "e.db"))
    e = sos(node)
    body = json.loads(node.store._db.execute("SELECT body FROM events WHERE event_id=?", (e.event_id,)).fetchone()[0])
    body["payload"]["people_affected"] = 0                  # someone edits the file directly
    node.store._db.execute("UPDATE events SET body=? WHERE event_id=?", (json.dumps(body), e.event_id))
    problems = node.store.integrity_problems()
    assert problems == [f"event {e.event_id}: content hash mismatch"]


def test_online_backup_and_restore(boot, tmp_path):
    node = make_node(boot, 1, EventStore(tmp_path / "live.db"))
    before = [sos(node, k).event_id for k in range(50)]
    node.store.backup(tmp_path / "backup.db")
    sos(node, 999)                                         # written after the backup
    restored = make_node(boot, 1, EventStore(tmp_path / "backup.db"))
    assert restored.store.integrity_problems() == []
    assert all(restored.store.has_event(i) for i in before)
    assert restored.store.counts()["applied"] == len(before) + len(boot.membership_events)
    nxt = sos(restored, 1000)                              # the restored device keeps authoring
    assert nxt.seq == len(before) + 1


def test_interrupted_schema_creation_completes_on_next_open(tmp_path):
    """There is no versioned migration system yet (see KNOWN_LIMITATIONS); the schema is
    CREATE IF NOT EXISTS, so a first start killed half-way finishes on the next open."""
    p = tmp_path / "e.db"
    db = sqlite3.connect(p)
    db.execute("CREATE TABLE events (event_id TEXT PRIMARY KEY, origin TEXT NOT NULL, seq INTEGER NOT NULL, "
               "lamport INTEGER NOT NULL, type TEXT NOT NULL, priority INTEGER NOT NULL, created_at INTEGER NOT NULL, "
               "expires_at INTEGER, hop_limit INTEGER NOT NULL, body TEXT NOT NULL, signature TEXT NOT NULL, "
               "hops INTEGER NOT NULL DEFAULT 0, received_from TEXT, received_at INTEGER NOT NULL, "
               "status TEXT NOT NULL DEFAULT 'applied', status_reason TEXT, UNIQUE(origin, seq))")
    db.commit(); db.close()
    st = EventStore(p)
    tables = {r[0] for r in st._db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"events", "counters", "peers", "acks", "audit", "quarantine", "kv"} <= tables
