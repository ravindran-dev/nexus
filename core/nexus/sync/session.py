"""Anti-entropy sync session over one authenticated link (push + pull gossip).

On connect both sides send SYNC_REQUEST {summary}. Each answers with
SYNC_RESPONSE {events} containing what the other lacks (bounded batches, membership
first, then by priority), and the receiver ACKs durably stored event ids. Afterwards:

* new local or newly received events are pushed to every live session
  (``notify_new``); the receiver relays further while hops < hop_limit;
* a periodic HEARTBEAT carries the current summary, so any loss (dropped frames,
  crashes, rejected batches) is repaired by the next pull - this is the
  retransmission mechanism, and it needs no synchronised clocks;
* per-peer token buckets limit events/s and bytes/s; a peer that keeps sending
  invalid events is disconnected and temporarily blocked.

Flow control (Phase 2.1). Each session keeps at most ``WINDOW`` events in flight: sent
and not yet acknowledged. In-flight and acknowledged ids are skipped when answering a
summary or pushing, so a summary that is a few seconds old no longer makes the sender
repeat events the peer is still processing. A receiver over its rate limit waits instead
of discarding events it has already been sent; TCP flow control then slows the sender.
Unacknowledged events are offered again after ``INFLIGHT_TTL_S`` (lost frames, crashes),
and the periodic summary still repairs anything else.
"""
from __future__ import annotations

import asyncio
import logging
import random
import time
from typing import TYPE_CHECKING, Any

from ..protocol.envelope import Envelope, LinkMessage as L
from ..security.ratelimit import TokenBucket

if TYPE_CHECKING:  # pragma: no cover
    from ..node import NexusNode

log = logging.getLogger("nexus.session")

BATCH_EVENTS = 200
BATCH_BYTES = 256 * 1024
HEARTBEAT_S = 3.0
PEER_TIMEOUT_S = 12.0
MAX_INVALID = 20
WINDOW = 400              # max events in flight per peer (below the receiver's burst of 600)
INFLIGHT_TTL_S = 10.0     # unacknowledged events become eligible again after this
KNOWN_MAX = 200_000       # ids remembered as held by the peer (bounded memory)


class SyncSession:
    def __init__(self, node: "NexusNode", link, transport: str = "tcp", address: str | None = None):
        self.node = node
        self.link = link
        self.peer_id = link.peer.node_id
        self.transport = transport
        self.address = address
        self.started = time.time()
        self.last_rx = time.monotonic()
        self.events_in = 0
        self.events_out = 0
        self.invalid = 0
        self.rate_events = TokenBucket(rate_per_s=node.config.peer_event_rate, burst=node.config.peer_event_burst)
        self.rate_bytes = TokenBucket(rate_per_s=2_000_000, burst=4_000_000)
        self._push_q: asyncio.Queue[Envelope] = asyncio.Queue(maxsize=5000)
        self._tasks: list[asyncio.Task] = []
        self.closed = asyncio.Event()
        self.peer_summary: dict | None = None
        self._inflight: dict[str, float] = {}   # event id -> monotonic send time
        self._known: dict[str, None] = {}       # ids the peer acknowledged or sent us (insertion-ordered)
        self._window = asyncio.Event()
        self._window.set()
        self._pull_wanted = False
        self.initial_sync_done = asyncio.Event()
        # Admin side: the peer is not enrolled yet. The session carries nothing but its
        # JOIN_REQUEST until an administrator approves it (see NexusNode.approve_join).
        self.joining = node.replica.membership.public_key(self.peer_id) is None

    # ------------------------------------------------------------------ lifecycle
    async def run(self) -> None:
        self.node.store.upsert_peer(self.peer_id, public_key=self.link.peer.public_key, last_seen=_ms(),
                                    transport=self.transport, address=self.address,
                                    capabilities=self.link.peer.capabilities)
        self.node.store.audit("peer_connected", peer=self.peer_id, transport=self.transport, address=self.address)
        self._tasks = [asyncio.create_task(self._guard(f)) for f in (self._reader, self._pusher, self._heartbeat)]
        try:
            if self.node.replica.role is None:
                # We are the unenrolled side: ask to join. The admin answers with JOIN_STATUS
                # and, once approved, our membership certificate arrives through normal sync.
                await self.link.send({"t": L.JOIN_REQUEST.value, "display_name": self.node.config.display_name[:80],
                                      "platform": self.node.config.platform, "requested_role": self.node.config.requested_role})
            if self.joining:
                self.node.register_join_request(self)
            else:
                await self.link.send({"t": L.SYNC_REQUEST.value, "summary": self.node.store.summary()})
            await asyncio.wait(self._tasks, return_when=asyncio.FIRST_COMPLETED)
        except Exception as exc:  # noqa: BLE001
            self.close_reason = str(exc)[:120]
        finally:
            await self.close(getattr(self, "close_reason", "ended"))

    async def _guard(self, loop_fn) -> None:
        """Link errors (EOF, reset, failed decryption, malformed JSON) end the session;
        the dial loop reconnects and the next inventory exchange repairs any loss.
        It takes the method, not a coroutine, so a task cancelled before it starts leaves no
        never-awaited coroutine behind."""
        try:
            await loop_fn()
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            self.close_reason = f"{type(exc).__name__}: {str(exc)[:120]}"
            log.debug("session %s ended: %s", self.peer_id[:8], self.close_reason)

    async def close(self, reason: str = "closed") -> None:
        if self.closed.is_set():
            return
        self.closed.set()
        for t in self._tasks:
            if t is not asyncio.current_task():
                t.cancel()
        try:
            await asyncio.wait_for(self.link.send({"t": L.BYE.value, "reason": reason}), 0.5)
        except Exception:
            pass
        await self.link.close()
        self.node.store.audit("peer_disconnected", peer=self.peer_id, reason=reason)
        self.node._session_closed(self)

    async def upgrade(self) -> None:
        """Peer was just enrolled: become a normal sync session."""
        self.joining = False
        await self.link.send({"t": L.SYNC_REQUEST.value, "summary": self.node.store.summary()})
        await self._on_summary({"t": L.SYNC_REQUEST.value, "summary": self.peer_summary or {"vv": {}, "extras": {}}})

    # ------------------------------------------------------------------ outbound
    def push(self, env: Envelope) -> None:
        if self.joining:
            return
        if self.peer_summary is not None and self.node.store.summary_covers(self.peer_summary, env.origin, env.seq):
            return
        if env.relay.received_from == self.peer_id or env.event_id in self._known or env.event_id in self._inflight:
            return
        own = env.origin == self.node.node_id
        if not own and env.relay.hops >= env.body["hop_limit"]:
            return
        try:
            self._push_q.put_nowait(env)
        except asyncio.QueueFull:
            pass  # heartbeat pull will repair

    async def _pusher(self) -> None:
        while True:
            env = await self._push_q.get()
            batch = [env]
            while not self._push_q.empty() and len(batch) < BATCH_EVENTS:
                batch.append(self._push_q.get_nowait())
            batch.sort(key=lambda e: -e.priority)
            while self._free() < len(batch) and not self.closed.is_set():
                self._window.clear()
                try:
                    await asyncio.wait_for(self._window.wait(), 1.0)
                except asyncio.TimeoutError:
                    pass
            await self._send_events(batch, "push")

    def _free(self) -> int:
        """Free window slots, after forgetting in-flight entries that timed out."""
        if self._inflight:
            cutoff = time.monotonic() - INFLIGHT_TTL_S
            for eid in [e for e, t in self._inflight.items() if t < cutoff]:
                del self._inflight[eid]
        return WINDOW - len(self._inflight)

    def _mark_known(self, ids) -> None:
        for eid in ids:
            self._inflight.pop(eid, None)
            self._known[eid] = None
        while len(self._known) > KNOWN_MAX:
            self._known.pop(next(iter(self._known)))

    async def _send_events(self, envs: list[Envelope], kind: str = "pull") -> None:
        envs = [e for e in envs if e.event_id not in self._inflight and e.event_id not in self._known]
        if not envs:
            return
        now = time.monotonic()
        for e in envs:
            self._inflight[e.event_id] = now
        if self.node.link_policy and not self.node.link_policy(self.node.node_id, self.peer_id):
            return  # simulated partition: lost on the air after sending; the in-flight timeout recovers it
        await self.link.send({"t": L.SYNC_RESPONSE.value, "events": [e.to_dict() for e in envs]})
        self.events_out += len(envs)
        self.node.metrics["events_sent"] += len(envs)
        self.node.metrics[f"events_sent_{kind}"] += len(envs)

    async def _heartbeat(self) -> None:
        while True:
            await asyncio.sleep(HEARTBEAT_S * (0.8 + 0.4 * random.random()))
            if time.monotonic() - self.last_rx > PEER_TIMEOUT_S:
                log.info("peer %s timed out", self.peer_id[:8])
                return
            if self.joining:
                await self.link.send({"t": L.HEARTBEAT.value})  # liveness only: nothing leaks before approval
            else:
                await self.link.send({"t": L.HEARTBEAT.value, "summary": self.node.store.summary(),
                                      "status": self.node.peer_status()})

    # ------------------------------------------------------------------ inbound
    async def _reader(self) -> None:
        while True:
            msg = await self.link.recv()
            if self.node.link_policy and not self.node.link_policy(self.peer_id, self.node.node_id):
                continue  # partitioned: frames are lost
            self.last_rx = time.monotonic()
            t = msg.get("t")
            if t == L.JOIN_REQUEST.value:
                if self.joining:
                    self.node.update_join_request(self.peer_id, msg)
                continue
            if t == L.JOIN_STATUS.value:
                self.node.join_state = str(msg.get("state", ""))[:20]
                continue
            if self.joining:
                if t in (L.SYNC_REQUEST.value, L.HEARTBEAT.value) and isinstance(msg.get("summary"), dict):
                    self.peer_summary = msg["summary"]  # remembered; acted on only after approval
                elif t == L.BYE.value:
                    return
                continue
            if t in (L.SYNC_REQUEST.value, L.HEARTBEAT.value):
                await self._on_summary(msg)
            elif t == L.SYNC_RESPONSE.value:
                await self._on_events(msg)
            elif t == L.ACK.value:
                ids = [i for i in msg.get("ids", []) if isinstance(i, str)][:BATCH_EVENTS * 2]
                self.node.store.record_acks(self.peer_id, ids)
                self._mark_known(ids)
                self._window.set()
                if self._pull_wanted and self.peer_summary is not None:
                    await self._answer(self.peer_summary)
            elif t == L.BYE.value:
                return
            else:
                self.invalid += 1

    async def _on_summary(self, msg: dict) -> None:
        summary = msg.get("summary")
        if not isinstance(summary, dict):
            if msg.get("t") != L.HEARTBEAT.value:  # a bare heartbeat (join session) is liveness only
                self.invalid += 1
            return
        self.peer_summary = summary
        status = msg.get("status") if isinstance(msg.get("status"), dict) else None
        self.node.store.upsert_peer(self.peer_id, summary=summary, last_seen=_ms(), last_sync=_ms(),
                                    **({"display_name": str(status.get("display_name", ""))[:80]} if status else {}))
        sent = await self._answer(summary)
        if not sent and not self._pull_wanted and (msg.get("t") == L.SYNC_REQUEST.value or not self.initial_sync_done.is_set()):
            self.initial_sync_done.set()

    async def _answer(self, summary: dict) -> int:
        """Send the next batch the peer lacks, within the window. Returns events sent."""
        free = self._free()
        if free < 1:
            self._pull_wanted = True     # resume when acknowledgements free the window
            return 0
        exclude = self._inflight.keys() | self._known.keys()
        missing = self.node.store.missing_for(summary, min(BATCH_EVENTS, free), BATCH_BYTES,
                                              local_origin=self.node.node_id, exclude=exclude)
        self._pull_wanted = len(missing) >= min(BATCH_EVENTS, free)
        if missing:
            await self._send_events(missing)
        return len(missing)

    async def _on_events(self, msg: dict) -> None:
        events = msg.get("events")
        if not isinstance(events, list) or len(events) > BATCH_EVENTS * 2:
            self.invalid += 1
            return
        acks = []
        throttled = False
        for raw in events:
            # Over the limit: wait rather than discard events already on the wire. Reading
            # from this peer pauses meanwhile, so TCP flow control slows the sender down.
            while not self.rate_events.allow():
                if not throttled:
                    throttled = True
                    self.node.metrics["rate_limited"] += 1
                await asyncio.sleep(max(0.005, self.rate_events.wait_s()))
            result = self.node.replica.ingest(raw, self.peer_id)
            self.events_in += 1
            self.node.metrics["events_received"] += 1
            if result in ("new", "duplicate", "pending"):
                try:
                    acks.append(raw["body"]["event_id"])
                except Exception:
                    pass
            if result == "duplicate":
                self.node.metrics["duplicates_suppressed"] += 1
            elif result.startswith("rejected"):
                self.invalid += 1
                self.node.metrics["rejected"] += 1
        if acks:
            self._mark_known(acks)   # the peer holds what it sent us: never send it back
            await self.link.send({"t": L.ACK.value, "ids": acks})
        if self.invalid > MAX_INVALID:
            self.node.block_peer(self.peer_id, seconds=300, reason="too many invalid events")
            await self.close("too many invalid events")
            return
        # pull again: there may be more than one batch outstanding
        if len(events) >= BATCH_EVENTS:
            await self.link.send({"t": L.SYNC_REQUEST.value, "summary": self.node.store.summary()})
        self.initial_sync_done.set()


def _ms() -> int:
    return int(time.time() * 1000)
