"""In-memory token-bucket rate limiting with a bounded key table."""

import time
from collections import OrderedDict
from collections.abc import Callable


class RateLimiter:
    """``rate_per_minute`` sustained, ``burst`` at most. Least recently used keys are evicted
    beyond ``max_keys`` (an evicted key starts again with a full bucket)."""

    def __init__(
        self,
        rate_per_minute: float,
        burst: int,
        *,
        max_keys: int = 10_000,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._rate = rate_per_minute / 60.0
        self._burst = float(burst)
        self._max_keys = max_keys
        self._clock = clock
        self._buckets: OrderedDict[str, tuple[float, float]] = OrderedDict()

    def _tokens(self, key: str) -> float:
        now = self._clock()
        tokens, last = self._buckets.get(key, (self._burst, now))
        tokens = min(self._burst, tokens + (now - last) * self._rate)
        self._buckets[key] = (tokens, now)
        self._buckets.move_to_end(key)
        while len(self._buckets) > self._max_keys:
            self._buckets.popitem(last=False)
        return tokens

    def peek(self, key: str) -> float | None:
        """None if a request would be allowed, else seconds until it would be."""
        tokens = self._tokens(key)
        return None if tokens >= 1 else (1 - tokens) / self._rate

    def hit(self, key: str) -> float | None:
        """Consume one token. None if allowed, else seconds to wait (nothing consumed)."""
        tokens = self._tokens(key)
        if tokens < 1:
            return (1 - tokens) / self._rate
        self._buckets[key] = (tokens - 1, self._clock())
        return None

    def __len__(self) -> int:
        return len(self._buckets)
