"""LRU-with-cooldown Groq API key selection for the pool built in app.config
(GROQ_KEY_POOL) — repurposes whichever GROQ_API_KEY_ZONE_N slots are filled
in as one rotation pool for the single managed zone. Plain round-robin would
re-offer a key that just 429'd on its very next turn; this instead always
prefers the least-recently-acquired key that isn't in cooldown, and pushes a
key that just failed to the back of eligibility for GROQ_KEY_POOL_COOLDOWN_SECONDS
so the rest of the pool gets first refusal while it recovers.

Deliberately synchronous (no `await` inside acquire/report) — safe to call
from either the combined single-call path or, in principle, several
concurrent per-agent calls, since there's no yield point inside acquire()
for another task to interleave on."""
import time
from collections import deque

from app.config import GROQ_KEY_POOL_COOLDOWN_SECONDS


class KeyPool:
    def __init__(self, keys: list[str]):
        self._order: deque[str] = deque(keys)
        self._cooldown_until: dict[str, float] = {}

    def acquire(self) -> str:
        now = time.time()
        for _ in range(len(self._order)):
            key = self._order[0]
            self._order.rotate(-1)  # whoever we hand out moves to the back (LRU)
            if self._cooldown_until.get(key, 0.0) <= now:
                return key
        # Every key is in cooldown — fail open: return whichever recovers
        # soonest rather than raising. A zone with a configured pool should
        # never be worse off than one with a single dedicated key.
        return min(self._order, key=lambda k: self._cooldown_until.get(k, 0.0))

    def report_failure(self, key: str) -> None:
        self._cooldown_until[key] = time.time() + GROQ_KEY_POOL_COOLDOWN_SECONDS

    def report_success(self, key: str) -> None:
        self._cooldown_until.pop(key, None)


# Keyed by the pool's own identity (id()) rather than a single module-level
# singleton, so tests can construct independent pools without cross-
# contaminating global state; app.agents.combined_call holds the one real
# pool instance used by the live system.
