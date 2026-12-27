"""How much may be on its way to one peer before it acknowledges (SendWindow.kt is the twin).

A peer hangs up when it hears no complete message for 12 s, and an event counts as
delivered only when its message has arrived in full. So on a slow link messages must be
small, or the same batch is started again after every hang-up and nothing ever arrives.
On a fast link they should be large. The link itself tells which it is: the limit grows
while acknowledgements come back quickly and shrinks when they take long. Every session
starts small, so after a cut the next message is short again.
"""
from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Callable, Iterable

WINDOW = 400               # events (below the receiver's burst of 600)
START_BYTES = 32 * 1024    # two messages of 16 KiB: about 3 s each at 5 KB/s
MIN_BYTES = 16 * 1024
MAX_BYTES = 512 * 1024     # two messages of 256 KiB, the old fixed size
QUICK_S = 2.0
SLOW_S = 5.0
INFLIGHT_TTL_S = 10.0      # unacknowledged events may be sent again after this


@dataclass(slots=True)
class _Flight:
    size: int
    start: float
    written: float


class SendWindow:
    def __init__(self, clock: Callable[[], float] = time.monotonic):
        self._clock = clock
        self.flights: dict[str, _Flight] = {}
        self._used = 0
        self._limit = START_BYTES
        self._last_shrink = clock() - 60

    @property
    def message_bytes(self) -> int:
        """Most bytes for the next message. A single event larger than this still goes, alone."""
        return self._limit // 2

    def room(self) -> int:
        """How many events may still be sent now; 0 = wait for acknowledgements."""
        now = self._clock()
        # Never acknowledged: lost on the way. Such events may be sent again.
        lost = [i for i, f in self.flights.items() if now - f.written > INFLIGHT_TTL_S]
        if lost:
            for i in lost:
                self._take(i)
            self._shrink(now)
        if not self.flights:
            return WINDOW
        return 0 if self._used + self._limit // 2 > self._limit else WINDOW - len(self.flights)

    def sending(self, event_id: str, size: int) -> None:
        self._take(event_id)
        now = self._clock()
        self.flights[event_id] = _Flight(size, now, now)
        self._used += size

    def written(self, ids: Iterable[str]) -> None:
        """The message has left: the time until it counts as lost starts now, because
        writing alone can take seconds."""
        now = self._clock()
        for i in ids:
            if i in self.flights:
                self.flights[i].written = now

    def acked(self, ids: Iterable[str]) -> None:
        got = [f for f in map(self._take, ids) if f]
        if not got:
            return
        now = self._clock()
        took = now - min(f.start for f in got)
        if took < QUICK_S:
            self._limit = min(MAX_BYTES, self._limit + sum(f.size for f in got))
        elif took > SLOW_S and now - self._last_shrink > took:
            self._shrink(now)

    def _take(self, event_id: str) -> _Flight | None:
        f = self.flights.pop(event_id, None)
        if f:
            self._used -= f.size
        return f

    def _shrink(self, now: float) -> None:
        self._limit = max(MIN_BYTES, self._limit // 2)
        self._last_shrink = now
