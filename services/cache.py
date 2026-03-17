"""
services/cache.py

In-memory cache for deduplicating statement analysis requests.
Keyed by SHA-256 of the scrubbed text — so two PDFs with identical
transactions deduplicate even if their raw bytes differ.

TTL: 30 minutes. Expired entries are evicted lazily on access
and proactively on a background sweep every 5 minutes.
"""

import hashlib
import time
import threading
from dataclasses import dataclass, field
from typing import Any


TTL_SECONDS = 30 * 60  # 30 minutes
SWEEP_INTERVAL = 5 * 60  # clean up every 5 minutes


@dataclass
class CacheEntry:
    result: Any
    stored_at: float = field(default_factory=time.monotonic)

    def is_expired(self) -> bool:
        return (time.monotonic() - self.stored_at) > TTL_SECONDS

    def age_seconds(self) -> int:
        return int(time.monotonic() - self.stored_at)


class AnalysisCache:
    def __init__(self) -> None:
        self._store: dict[str, CacheEntry] = {}
        self._lock = threading.Lock()
        self._start_sweep()

    # ── Public API ────────────────────────────────────────────────────────────

    @staticmethod
    def hash(scrubbed_text: str) -> str:
        """SHA-256 of the post-scrub text. Call this in the route."""
        return hashlib.sha256(scrubbed_text.encode()).hexdigest()

    def get(self, key: str) -> CacheEntry | None:
        """Return the entry if it exists and hasn't expired, else None."""
        with self._lock:
            entry = self._store.get(key)
            if entry is None:
                return None
            if entry.is_expired():
                del self._store[key]
                return None
            return entry

    def set(self, key: str, result: Any) -> None:
        """Store a result under the given hash key."""
        with self._lock:
            self._store[key] = CacheEntry(result=result)

    def size(self) -> int:
        with self._lock:
            return len(self._store)

    # ── Background sweep ──────────────────────────────────────────────────────

    def _sweep(self) -> None:
        """Remove all expired entries. Runs on a daemon thread."""
        while True:
            time.sleep(SWEEP_INTERVAL)
            with self._lock:
                expired = [k for k, v in self._store.items() if v.is_expired()]
                for k in expired:
                    del self._store[k]

    def _start_sweep(self) -> None:
        t = threading.Thread(target=self._sweep, daemon=True)
        t.start()


# Single shared instance — imported by the route
cache = AnalysisCache()