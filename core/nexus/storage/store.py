"""Durable local-first storage on SQLite (WAL, synchronous=FULL).

Tables
  events      append-only signed event log (+ per-hop relay metadata, ingest status)
  counters    author sequence number and Lamport clock for this node
  peers       known peers, last contact, capabilities, last inventory summary
  acks        which peer durably acknowledged which event (delivery state)
  audit       local security/operations audit trail
  quarantine  rejected raw envelopes with reason (bounded)

An event is committed (fsync'd) before it is offered to any peer (FR-02).
"""
from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Iterable, Iterator

from ..protocol.envelope import Envelope, RelayMeta, EventType

SCHEMA = """
CREATE TABLE IF NOT EXISTS events (
  event_id     TEXT PRIMARY KEY,
  origin       TEXT NOT NULL,
  seq          INTEGER NOT NULL,
  lamport      INTEGER NOT NULL,
  type         TEXT NOT NULL,
  priority     INTEGER NOT NULL,
  created_at   INTEGER NOT NULL,
  expires_at   INTEGER,
  hop_limit    INTEGER NOT NULL,
  body         TEXT NOT NULL,
  signature    TEXT NOT NULL,
  hops         INTEGER NOT NULL DEFAULT 0,
  received_from TEXT,
  received_at  INTEGER NOT NULL,
  status       TEXT NOT NULL DEFAULT 'applied',   -- applied | pending
  status_reason TEXT,
  UNIQUE(origin, seq)
);
CREATE INDEX IF NOT EXISTS ix_events_origin ON events(origin, seq);
CREATE INDEX IF NOT EXISTS ix_events_status ON events(status);
CREATE INDEX IF NOT EXISTS ix_events_lamport ON events(lamport);  -- MAX(lamport) on every local write
CREATE TABLE IF NOT EXISTS counters (key TEXT PRIMARY KEY, value INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS peers (
  node_id TEXT PRIMARY KEY, public_key TEXT, display_name TEXT, role TEXT,
  address TEXT, transport TEXT, capabilities TEXT, summary TEXT,
  first_seen INTEGER, last_seen INTEGER, last_sync INTEGER,
  blocked INTEGER NOT NULL DEFAULT 0, sessions INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS acks (
  event_id TEXT NOT NULL, peer_id TEXT NOT NULL, acked_at INTEGER NOT NULL,
  PRIMARY KEY(event_id, peer_id)
);
CREATE TABLE IF NOT EXISTS audit (
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts INTEGER NOT NULL, kind TEXT NOT NULL,
  severity TEXT NOT NULL, detail TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS quarantine (
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts INTEGER NOT NULL, peer_id TEXT,
  reason TEXT NOT NULL, raw TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS kv (key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""

_NO_REFS: list[str] = []


class EventMeta:
    """The fields of one stored event that whole-set checks read (``security.authority.
    classify``, ``graph.reducer.timestamp_anomalies``). Duck-types the matching Envelope
    properties. ``payload`` is set for membership events only."""
    __slots__ = ("event_id", "origin", "seq", "lamport", "event_type", "created_at", "refs", "payload")

    def __init__(self, event_id, origin, seq, lamport, event_type, created_at, refs, payload):
        self.event_id, self.origin, self.seq, self.lamport = event_id, origin, seq, lamport
        self.event_type, self.created_at, self.refs, self.payload = event_type, created_at, refs, payload


QUARANTINE_MAX_ROWS = 5000
QUARANTINE_MAX_RAW = 4096


def _ms() -> int:
    return int(time.time() * 1000)


MAX_EXTRAS = 256
MAX_RANGES = 512


def _to_ranges(seqs: list[int]) -> list[list[int]]:
    out: list[list[int]] = []
    for s in seqs:
        if out and s == out[-1][1] + 1:
            out[-1][1] = s
        else:
            out.append([s, s])
    return out


def _ranges_of(summary: Any, origin: str) -> list | None:
    r = summary.get("ranges") if isinstance(summary, dict) else None
    if not isinstance(r, dict):
        return None                      # an older peer: no ranges at all
    return r.get(origin, [])


def summary_holds(summary: Any, origin: str, seq: int) -> bool:
    """Does a peer's summary say it holds (origin, seq)?"""
    if not isinstance(summary, dict):
        return False
    vv = summary.get("vv")
    if isinstance(vv, dict) and isinstance(vv.get(origin), int) and vv[origin] >= seq:
        return True
    rs = _ranges_of(summary, origin)
    if rs is not None and (rs or origin not in (summary.get("extras") or {})):
        return any(isinstance(r, list) and len(r) == 2 and r[0] <= seq <= r[1] for r in rs)
    xs = (summary.get("extras") or {}).get(origin) if isinstance(summary.get("extras"), dict) else None
    return isinstance(xs, list) and seq in xs


def described_horizon(summary: Any) -> dict[str, int]:
    """Per origin, the highest seq a cut-off summary describes completely; seqs above it are
    unknown to the sender, not missing. With ranges this only applies when the run list was
    cut. Peers that predate ranges are recognised by a full or flagged extras list."""
    if not isinstance(summary, dict) or not isinstance(summary.get("extras"), dict):
        return {}
    out = {}
    if isinstance(summary.get("ranges"), dict):
        for origin in summary.get("ranges_truncated") or []:
            rs = summary["ranges"].get(origin) or []
            ends = [r[1] for r in rs if isinstance(r, list) and len(r) == 2 and isinstance(r[1], int)]
            if ends:
                out[origin] = max(ends)
        return out
    flagged = set(summary.get("truncated") or [])
    for origin, xs in summary["extras"].items():
        if isinstance(xs, list) and xs and (origin in flagged or len(xs) >= MAX_EXTRAS):
            out[origin] = max(x for x in xs if isinstance(x, int))
    return out


class StoreCorruptedError(RuntimeError):
    """The database failed SQLite's integrity check or is not a database. Restore a backup
    (``nexus backup``) or let peers re-sync into a fresh data directory; never write to it."""


class EventStore:
    def __init__(self, path: str | Path = ":memory:", check: bool = True):
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(self.path, check_same_thread=False, isolation_level=None)
        self._db.row_factory = sqlite3.Row
        self._lock = threading.RLock()
        try:
            with self._lock:
                if self.path != ":memory:":
                    if check:
                        bad = self._quick_check()
                        if bad:
                            raise StoreCorruptedError(f"{self.path}: {'; '.join(bad[:3])}")
                    self._db.execute("PRAGMA journal_mode=WAL")
                self._db.execute("PRAGMA synchronous=FULL")
                self._db.executescript(SCHEMA)  # CREATE IF NOT EXISTS: one transaction-safe step per table
        except sqlite3.DatabaseError as exc:
            self._db.close()
            raise StoreCorruptedError(f"{self.path}: {exc}") from exc
        except StoreCorruptedError:
            self._db.close()
            raise
        self.version = 0  # bumped on every applied change (cheap cache invalidation)

    # ---- integrity, transactions, backup --------------------------------------
    def _quick_check(self) -> list[str]:
        rows = [r[0] for r in self._db.execute("PRAGMA quick_check").fetchall()]
        return [] if rows == ["ok"] else rows

    def integrity_problems(self) -> list[str]:
        """SQLite structure check, then every stored event's content hash. Signatures are
        not re-verified here; the hash shows the signed body is unchanged since ingest."""
        from ..protocol.envelope import compute_event_id
        with self._lock:
            out = self._quick_check()
            for r in self._db.execute("SELECT event_id, body FROM events"):
                try:
                    body = json.loads(r["body"])
                    if compute_event_id({k: v for k, v in body.items() if k != "event_id"}) != r["event_id"]:
                        out.append(f"event {r['event_id']}: content hash mismatch")
                except Exception as exc:  # noqa: BLE001
                    out.append(f"event {r['event_id']}: unreadable body ({type(exc).__name__})")
        return out

    def atomic(self):
        """``with store.atomic():`` - all statements inside commit together or not at all."""
        store = self

        class _Tx:
            def __enter__(self):
                store._lock.acquire()
                store._db.execute("BEGIN IMMEDIATE")

            def __exit__(self, et, ev, tb):
                try:
                    if store._db.in_transaction:  # SQLite rolls back by itself on e.g. SQLITE_FULL
                        store._db.execute("ROLLBACK" if et else "COMMIT")
                finally:
                    store._lock.release()
                return False
        return _Tx()

    def backup(self, dest: str | Path) -> None:
        """Consistent online copy (SQLite backup API), safe while the node is running."""
        dst = sqlite3.connect(str(dest))
        try:
            with self._lock:
                self._db.backup(dst)
        finally:
            dst.close()

    def close(self) -> None:
        with self._lock:
            self._db.close()

    # ---- counters -----------------------------------------------------------
    def _get_counter(self, key: str) -> int:
        row = self._db.execute("SELECT value FROM counters WHERE key=?", (key,)).fetchone()
        return row[0] if row else 0

    def next_local_clocks(self, origin: str) -> tuple[int, int]:
        """Reserve the next (author_seq, lamport) for a locally authored event."""
        with self._lock:
            seq = max(self._get_counter("seq"), self.max_seq(origin)) + 1
            lamport = max(self._get_counter("lamport"), self.max_lamport()) + 1
            self._db.execute("INSERT OR REPLACE INTO counters VALUES('seq',?)", (seq,))
            self._db.execute("INSERT OR REPLACE INTO counters VALUES('lamport',?)", (lamport,))
            return seq, lamport

    def max_lamport(self) -> int:
        row = self._db.execute("SELECT MAX(lamport) FROM events").fetchone()
        return row[0] or 0

    def max_seq(self, origin: str) -> int:
        row = self._db.execute("SELECT MAX(seq) FROM events WHERE origin=?", (origin,)).fetchone()
        return row[0] or 0

    # ---- events -------------------------------------------------------------
    def has_event(self, event_id: str) -> bool:
        with self._lock:
            return self._db.execute("SELECT 1 FROM events WHERE event_id=?", (event_id,)).fetchone() is not None

    def event_at(self, origin: str, seq: int) -> str | None:
        with self._lock:
            row = self._db.execute("SELECT event_id FROM events WHERE origin=? AND seq=?", (origin, seq)).fetchone()
            return row[0] if row else None

    def insert_event(self, env: Envelope, status: str = "applied", reason: str | None = None) -> bool:
        """Insert durably; returns False if the event id already exists (idempotent)."""
        b = env.body
        with self._lock:
            cur = self._db.execute(
                "INSERT OR IGNORE INTO events(event_id,origin,seq,lamport,type,priority,created_at,expires_at,"
                "hop_limit,body,signature,hops,received_from,received_at,status,status_reason) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (b["event_id"], b["origin_node_id"], b["author_seq"], b["logical_clock"], b["event_type"],
                 b["priority"], b["created_at"], b["expires_at"], b["hop_limit"],
                 json.dumps(b, separators=(",", ":"), sort_keys=True), env.signature, env.relay.hops,
                 env.relay.received_from, env.relay.received_at or _ms(), status, reason))
            if cur.rowcount:
                self.version += 1
                return True
            return False

    def set_status(self, event_id: str, status: str, reason: str | None = None) -> None:
        with self._lock:
            self._db.execute("UPDATE events SET status=?, status_reason=? WHERE event_id=?", (status, reason, event_id))
            self.version += 1

    @staticmethod
    def _row_to_env(row: sqlite3.Row) -> Envelope:
        return Envelope(body=json.loads(row["body"]), signature=row["signature"],
                        relay=RelayMeta(row["hops"], row["received_from"], row["received_at"]))

    def get_event(self, event_id: str) -> Envelope | None:
        with self._lock:
            row = self._db.execute("SELECT * FROM events WHERE event_id=?", (event_id,)).fetchone()
            return self._row_to_env(row) if row else None

    def events(self, status: str | None = "applied", types: Iterable[str] | None = None) -> list[Envelope]:
        q, args = "SELECT * FROM events", []
        conds = []
        if status:
            conds.append("status=?")
            args.append(status)
        if types:
            types = list(types)
            conds.append(f"type IN ({','.join('?' * len(types))})")
            args.extend(types)
        if conds:
            q += " WHERE " + " AND ".join(conds)
        q += " ORDER BY lamport, event_id"
        with self._lock:
            return [self._row_to_env(r) for r in self._db.execute(q, args)]

    def snapshot_bound(self) -> int:
        """Highest rowid now stored. Rows inserted later get larger rowids (events are never
        deleted), so ``rowid <= bound`` describes a fixed event set across several reads."""
        with self._lock:
            return self._db.execute("SELECT COALESCE(MAX(rowid), 0) FROM events").fetchone()[0]

    def event_meta(self, status: str = "applied", bound: int | None = None) -> list["EventMeta"]:
        """Every event as a light row: what the authority and timestamp checks read, without
        the payload (kept only for membership events). About 1/10 the memory of Envelopes."""
        q = ("SELECT event_id, origin, seq, lamport, type, created_at, json_extract(body, '$.refs'), "
             "CASE WHEN type IN (?, ?) THEN json_extract(body, '$.payload') END FROM events WHERE status=?")
        args: list[Any] = [EventType.MEMBERSHIP_GRANTED.value, EventType.MEMBERSHIP_REVOKED.value, status]
        if bound is not None:
            q += " AND rowid<=?"
            args.append(bound)
        intern: dict[str, str] = {}
        out = []
        with self._lock:
            for eid, origin, seq, lam, typ, cat, refs, payload in self._db.execute(q + " ORDER BY lamport, event_id", args):
                r = json.loads(refs) if refs and refs != "[]" else _NO_REFS
                out.append(EventMeta(eid, intern.setdefault(origin, origin), seq, lam, intern.setdefault(typ, typ), cat, r,
                                     json.loads(payload) if payload else None))
        return out

    def iter_events(self, status: str = "applied", bound: int | None = None, page: int = 2000) -> Iterator[Envelope]:
        """Events in (lamport, event_id) order, read ``page`` rows at a time (keyset
        pagination), so a full replay never holds more than one page of Envelopes."""
        last: tuple[int, str] | None = None
        while True:
            q, args = "SELECT * FROM events WHERE status=?", [status]
            if bound is not None:
                q += " AND rowid<=?"
                args.append(bound)
            if last is not None:
                q += " AND (lamport > ? OR (lamport = ? AND event_id > ?))"
                args += [last[0], last[0], last[1]]
            with self._lock:
                rows = self._db.execute(q + " ORDER BY lamport, event_id LIMIT ?", args + [page]).fetchall()
            for r in rows:
                yield self._row_to_env(r)
            if len(rows) < page:
                return
            last = (rows[-1]["lamport"], rows[-1]["event_id"])

    def event_rows(self, limit: int = 200, offset: int = 0) -> list[dict]:
        with self._lock:
            rows = self._db.execute(
                "SELECT event_id,origin,seq,lamport,type,priority,created_at,expires_at,hops,received_from,"
                "received_at,status,status_reason FROM events ORDER BY received_at DESC, lamport DESC LIMIT ? OFFSET ?",
                (limit, offset)).fetchall()
            return [dict(r) for r in rows]

    def counts(self) -> dict[str, int]:
        with self._lock:
            out = {r[0]: r[1] for r in self._db.execute("SELECT status, COUNT(*) FROM events GROUP BY status")}
            out["total"] = sum(out.values())
            return out

    # ---- inventory summaries (version vectors) --------------------------------
    def summary(self, max_extras: int = MAX_EXTRAS) -> dict[str, Any]:
        """Version-vector style inventory: per origin, the highest contiguous seq held
        plus any held seqs beyond it (gaps arise from out-of-order relay)."""
        with self._lock:
            rows = self._db.execute("SELECT origin, seq FROM events ORDER BY origin, seq").fetchall()
        vv: dict[str, int] = {}
        extras: dict[str, list[int]] = {}
        for origin, seq in rows:
            c = vv.get(origin, 0)
            if seq == c + 1 and not extras.get(origin):
                vv[origin] = seq
            elif seq <= c:
                continue
            else:
                extras.setdefault(origin, []).append(seq)
                vv.setdefault(origin, c)
        # compact extras that became contiguous
        truncated, ranges, ranges_truncated = [], {}, []
        for origin, xs in list(extras.items()):
            c = vv[origin]
            rest = []
            for s in xs:
                if s == c + 1 and not rest:
                    c = s
                else:
                    rest.append(s)
            vv[origin] = c
            if rest:
                extras[origin] = rest[:max_extras]
                if len(rest) > max_extras:
                    truncated.append(origin)
                rs = _to_ranges(rest)
                ranges[origin] = rs[:MAX_RANGES]
                if len(rs) > MAX_RANGES:
                    ranges_truncated.append(origin)
            else:
                del extras[origin]
        # Wire format, all keys additive so older peers keep working:
        #   vv               origin -> highest contiguous seq held
        #   extras           origin -> lowest held seqs above vv (at most max_extras), for old peers
        #   truncated        origins whose extras list was cut
        #   ranges           origin -> every held seq above vv as [first, last] runs
        #   ranges_truncated origins whose run list was cut at MAX_RANGES
        # Ranges let a sender skip exactly what is held, even behind a gap no peer can fill
        # (an expired or hop-limited event), so sync neither stalls nor resends duplicates.
        return {"vv": vv, "extras": extras, "truncated": truncated, "ranges": ranges,
                "ranges_truncated": ranges_truncated}

    @staticmethod
    def summary_covers(summary: dict, origin: str, seq: int) -> bool:
        return summary_holds(summary, origin, seq)

    def missing_for(self, peer_summary: dict, limit: int = 200, max_bytes: int = 256 * 1024,
                    exclude_expired_relay: bool = True, at_ms: int | None = None,
                    local_origin: str | None = None, exclude: "set[str] | dict | None" = None) -> list[Envelope]:
        """Events this node holds that the peer's summary lacks, highest priority first.

        Membership events go first so receivers can verify authors of later events.
        Events past their hop budget or expiry are not offered for relay - except to
        let the original author's own events still reach direct peers.
        ``exclude`` holds event ids the caller knows the peer has, or has in flight
        (sent and not yet acknowledged): they are skipped, so a stale summary does not
        cause the same events to be sent again.

        Only metadata is scanned; bodies are loaded for the selected events alone.
        """
        at = at_ms or _ms()
        horizon = described_horizon(peer_summary)
        exclude = exclude or ()
        with self._lock:
            rows = self._db.execute(
                "SELECT event_id, origin, seq, type, hops, hop_limit, expires_at, length(body) AS blen FROM events "
                "WHERE status='applied' ORDER BY (type LIKE 'MEMBERSHIP%') DESC, priority DESC, lamport ASC").fetchall()
        chosen: list[str] = []
        size = 0
        for r in rows:
            o, s = r["origin"], r["seq"]
            if r["event_id"] in exclude or summary_holds(peer_summary, o, s):
                continue
            if o in horizon and s > horizon[o]:
                # The peer's list stopped short: it may hold this already. Fill the described
                # gaps first; its next summary moves the horizon up. Without this, a full
                # batch of re-sent duplicates could starve a low-priority gap forever.
                continue
            is_own = local_origin is not None and o == local_origin
            if not is_own and exclude_expired_relay:
                if r["hops"] >= r["hop_limit"]:
                    continue
                if r["expires_at"] is not None and at > r["expires_at"] and not r["type"].startswith("MEMBERSHIP"):
                    continue
            sz = r["blen"] + 140
            if chosen and (len(chosen) >= limit or size + sz > max_bytes):
                break
            chosen.append(r["event_id"])
            size += sz
        if not chosen:
            return []
        with self._lock:
            full = {r["event_id"]: r for r in self._db.execute(
                f"SELECT * FROM events WHERE event_id IN ({','.join('?' * len(chosen))})", chosen)}
        return [self._row_to_env(full[i]) for i in chosen if i in full]

    # ---- acknowledgements / delivery state ----------------------------------
    def record_acks(self, peer_id: str, event_ids: Iterable[str]) -> int:
        t = _ms()
        n = 0
        with self._lock:
            for eid in event_ids:
                cur = self._db.execute("INSERT OR IGNORE INTO acks VALUES(?,?,?)", (eid, peer_id, t))
                n += cur.rowcount
        return n

    def acked_by(self, event_id: str) -> list[str]:
        with self._lock:
            return [r[0] for r in self._db.execute("SELECT peer_id FROM acks WHERE event_id=?", (event_id,))]

    def delivery_states(self, origin: str) -> dict[str, dict]:
        """For locally authored events: which peers acked directly, which peers are
        known (from their inventory summaries) to hold it - possibly via relays."""
        with self._lock:
            evs = self._db.execute("SELECT event_id, seq, expires_at FROM events WHERE origin=?", (origin,)).fetchall()
            acks: dict[str, list[str]] = {}
            for eid, pid in self._db.execute("SELECT a.event_id, a.peer_id FROM acks a JOIN events e ON e.event_id=a.event_id WHERE e.origin=?", (origin,)):
                acks.setdefault(eid, []).append(pid)
            peers = [(r[0], json.loads(r[1])) for r in self._db.execute("SELECT node_id, summary FROM peers WHERE summary IS NOT NULL")]
        now = _ms()
        out = {}
        for eid, seq, exp in evs:
            held = sorted({p for p, s in peers if self.summary_covers(s, origin, seq)} | set(acks.get(eid, [])))
            direct = sorted(acks.get(eid, []))
            if exp is not None and now > exp and not held:
                state = "expired"
            elif direct:
                state = "peer_acknowledged"
            elif held:
                state = "relayed"
            else:
                state = "local_only"
            out[eid] = {"state": state, "acked_by": direct, "known_held_by": held}
        return out

    # ---- peers --------------------------------------------------------------
    def upsert_peer(self, node_id: str, **fields: Any) -> None:
        t = _ms()
        with self._lock:
            row = self._db.execute("SELECT node_id FROM peers WHERE node_id=?", (node_id,)).fetchone()
            if row is None:
                self._db.execute("INSERT INTO peers(node_id, first_seen, last_seen) VALUES(?,?,?)", (node_id, t, t))
            sets, args = [], []
            for k, v in fields.items():
                if k in ("capabilities", "summary") and v is not None and not isinstance(v, str):
                    v = json.dumps(v, separators=(",", ":"))
                sets.append(f"{k}=?")
                args.append(v)
            if sets:
                self._db.execute(f"UPDATE peers SET {', '.join(sets)} WHERE node_id=?", (*args, node_id))

    def peers(self) -> list[dict]:
        with self._lock:
            rows = [dict(r) for r in self._db.execute("SELECT * FROM peers ORDER BY last_seen DESC")]
        for r in rows:
            for k in ("capabilities", "summary"):
                r[k] = json.loads(r[k]) if r.get(k) else None
        return rows

    def peer(self, node_id: str) -> dict | None:
        for p in self.peers():
            if p["node_id"] == node_id:
                return p
        return None

    # ---- audit & quarantine ---------------------------------------------------
    def audit(self, kind: str, severity: str = "info", **detail: Any) -> None:
        with self._lock:
            self._db.execute("INSERT INTO audit(ts,kind,severity,detail) VALUES(?,?,?,?)",
                             (_ms(), kind, severity, json.dumps(detail, default=str)))

    def audit_log(self, limit: int = 200) -> list[dict]:
        with self._lock:
            rows = self._db.execute("SELECT * FROM audit ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        return [dict(r, detail=json.loads(r["detail"])) for r in rows]

    def quarantine(self, reason: str, raw: Any, peer_id: str | None = None) -> None:
        text = raw if isinstance(raw, str) else json.dumps(raw, default=str)
        with self._lock:
            self._db.execute("INSERT INTO quarantine(ts,peer_id,reason,raw) VALUES(?,?,?,?)",
                             (_ms(), peer_id, reason, text[:QUARANTINE_MAX_RAW]))
            self._db.execute("DELETE FROM quarantine WHERE id <= (SELECT MAX(id) FROM quarantine) - ?", (QUARANTINE_MAX_ROWS,))

    def quarantined(self, limit: int = 100) -> list[dict]:
        with self._lock:
            return [dict(r) for r in self._db.execute("SELECT id,ts,peer_id,reason,substr(raw,1,300) AS raw FROM quarantine ORDER BY id DESC LIMIT ?", (limit,))]

    # ---- kv -----------------------------------------------------------------
    def kv_get(self, key: str, default: Any = None) -> Any:
        with self._lock:
            row = self._db.execute("SELECT value FROM kv WHERE key=?", (key,)).fetchone()
        return json.loads(row[0]) if row else default

    def kv_set(self, key: str, value: Any) -> None:
        with self._lock:
            self._db.execute("INSERT OR REPLACE INTO kv VALUES(?,?)", (key, json.dumps(value)))

    # ---- retention ------------------------------------------------------------
    def compact(self, older_than_ms: int, keep_types: Iterable[str] = ()) -> int:
        """Delete old *expired* events (not membership, not safety-critical decisions).
        Returns count removed. Deletion cannot be guaranteed on disconnected peers."""
        keep = set(keep_types) | {EventType.MEMBERSHIP_GRANTED.value, EventType.MEMBERSHIP_REVOKED.value,
                                  EventType.ASSIGNMENT_APPROVED.value, EventType.ASSIGNMENT_CANCELLED.value,
                                  EventType.CONFLICT_RESOLVED.value, EventType.TOMBSTONE.value}
        cutoff = _ms() - older_than_ms
        with self._lock:
            ph = ",".join("?" * len(keep))
            cur = self._db.execute(
                f"DELETE FROM events WHERE expires_at IS NOT NULL AND expires_at < ? AND type NOT IN ({ph})",
                (cutoff, *keep))
            if cur.rowcount:
                self.version += 1
            return cur.rowcount
