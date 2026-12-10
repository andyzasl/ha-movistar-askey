"""Turn the router's byte counters into a monotonic total."""

from __future__ import annotations

from typing import Any, Final

WRAP_32: Final = 2**32


class TrafficAccumulator:
    """Accumulate monotonic byte totals across 32-bit wraps and reboots."""

    def __init__(
        self,
        *,
        total: int = 0,
        last_raw: int | None = None,
        wrap: int = WRAP_32,
        max_bps: int | None = None,
    ) -> None:
        """Initialize the traffic accumulator."""
        self.total = total
        self.last_raw = last_raw
        self._wrap = wrap
        self._max_bps = max_bps

    def update(self, raw: int, *, elapsed_s: float | None, rebooted: bool) -> int:
        """Feed a raw counter value; return the bytes added to ``total``."""
        if raw < 0:
            return 0
        previous, self.last_raw = self.last_raw, raw
        if previous is None:
            return 0
        if raw >= previous:
            delta = raw - previous
        elif rebooted:
            delta = raw
        elif elapsed_s is None or previous >= self._wrap:
            return 0
        else:
            delta = raw + self._wrap - previous
        if delta < 0:
            return 0
        if elapsed_s and self._max_bps and delta * 8 / elapsed_s > self._max_bps:
            return 0
        self.total += delta
        return delta

    def as_state(self) -> dict[str, Any]:
        """Serialize accumulator state for persistent storage."""
        return {"total": self.total, "last_raw": self.last_raw}

    @classmethod
    def from_state(cls, state: dict[str, Any], **kwargs: Any) -> TrafficAccumulator:
        """Restore accumulator state from persistent storage."""
        return cls(
            total=int(state.get("total", 0)),
            last_raw=state.get("last_raw"),
            **kwargs,
        )
