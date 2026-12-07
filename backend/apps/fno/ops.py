"""Orders-per-second limiter (BRD §1.2).

The cap is a *module constant*, not a setting: 9 orders per second per exchange segment,
measured over a rolling window with a safety margin. It is deliberately not a token bucket
(a bucket can burst to 10 inside one wall-clock second). Raising the cap is a code change
that needs the exchange registration and audit the BRD describes; `OpsLimiter` refuses to
be constructed with a higher cap.
"""

from __future__ import annotations

import threading
import time as _time
from collections import deque

OPS_CAP = 9                    # orders per rolling second, per segment (hard-coded, §1.2)
WINDOW_SEC = 1.0
SAFETY_MARGIN_SEC = 0.1        # the window is 1.1 s so no 1.0 s boundary can ever contain a 10th order
DEFAULT_SEGMENT = "NSE-FO"


class OpsLimiter:
    def __init__(self, cap: int = OPS_CAP, window: float = WINDOW_SEC + SAFETY_MARGIN_SEC):
        if cap > OPS_CAP:
            raise ValueError(f"OPS cap is hard-coded at {OPS_CAP}/s (exchange registration + audit is required above it)")
        self.cap = cap
        self.window = window
        self._lock = threading.Lock()
        self._stamps: dict[str, deque] = {}

    def _prune(self, segment: str, now: float) -> deque:
        q = self._stamps.setdefault(segment, deque())
        while q and now - q[0] >= self.window:
            q.popleft()
        return q

    def count(self, segment: str = DEFAULT_SEGMENT, now: float | None = None) -> int:
        with self._lock:
            return len(self._prune(segment, now if now is not None else _time.monotonic()))

    def would_allow(self, segment: str = DEFAULT_SEGMENT, now: float | None = None) -> bool:
        return self.count(segment, now) < self.cap

    def try_acquire(self, segment: str = DEFAULT_SEGMENT, now: float | None = None) -> tuple[bool, int]:
        """Reserve one order slot. Returns (allowed, orders already in the window)."""
        now = now if now is not None else _time.monotonic()
        with self._lock:
            q = self._prune(segment, now)
            if len(q) >= self.cap:
                return False, len(q)
            q.append(now)
            return True, len(q)

    def reset(self) -> None:
        with self._lock:
            self._stamps.clear()

    def snapshot(self) -> dict:
        now = _time.monotonic()
        with self._lock:
            return {"cap": self.cap, "windowSec": self.window, "segments": {s: len(self._prune(s, now)) for s in list(self._stamps)}}


LIMITER = OpsLimiter()
