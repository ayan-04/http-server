"""
metrics.py - Thread-Safe Metrics Collector

Tracks server-wide request statistics in memory.  Every counter mutation goes
through a single threading.Lock so readings are always consistent snapshots —
no counter can be half-updated when a reader calls snapshot().

Design note — why a dedicated module instead of putting this in main.py:
    Metrics need to be imported by both the route handlers (to record requests)
    and potentially by the thread pool (to expose queue depth).  Keeping them
    in a standalone module avoids circular imports and makes unit testing trivial.

Design note — why NOT use threading.atomic / queue-based aggregation:
    A simple lock is correct and fast enough for the request rates a development
    server will ever see.  The contention window is microseconds (two dict
    increments).  Premature optimisation here would obscure the intent.
"""

import logging
import threading
import time
from typing import Any, Dict

logger = logging.getLogger(__name__)

# Internal paths we intentionally exclude from request accounting.
# Docker HEALTHCHECK, load-balancer probes, and monitoring scrapers would
# otherwise dwarf real application traffic in the counters.
_INTERNAL_PATHS: frozenset[str] = frozenset({"/health", "/metrics"})


class MetricsCollector:
    """
    Accumulates request counts, per-status breakdowns, and per-path breakdowns.

    All public methods are thread-safe.  snapshot() returns a plain dict
    (a deep-enough copy) so callers can serialise it without holding the lock.
    """

    def __init__(self) -> None:
        # Lock guards every mutable field below.
        self._lock: threading.Lock = threading.Lock()

        # monotonic() is used for uptime because it never goes backwards
        # (unlike wall-clock time, which can jump on NTP adjustments).
        self._start_time: float = time.monotonic()

        self._requests_total: int = 0

        # {200: 42, 404: 3, 500: 1}
        self._requests_by_status: Dict[int, int] = {}

        # {"/api/hello": 38, "/": 7}  — sorted by count in snapshot()
        self._requests_by_path: Dict[str, int] = {}

        logger.debug("MetricsCollector initialised")

    # ── Write path ─────────────────────────────────────────────────────────

    def record_request(self, path: str, status_code: int) -> None:
        """
        Increment counters for one completed request.

        Paths in _INTERNAL_PATHS are skipped so health-check probes do not
        inflate application metrics.

        Args:
            path:        The request path (e.g. "/api/hello").
            status_code: The HTTP status that was returned (e.g. 200).
        """
        if path in _INTERNAL_PATHS:
            return

        with self._lock:
            self._requests_total += 1
            self._requests_by_status[status_code] = (
                self._requests_by_status.get(status_code, 0) + 1
            )
            self._requests_by_path[path] = (
                self._requests_by_path.get(path, 0) + 1
            )

    # ── Read path ──────────────────────────────────────────────────────────

    def snapshot(self) -> Dict[str, Any]:
        """
        Return a consistent point-in-time copy of all metrics.

        The returned dict is safe to mutate or serialise by the caller; it
        shares no references with the internal state.

        Returns a dict with:
            uptime_seconds      – seconds since the collector was created
            requests_total      – total recorded requests
            requests_by_status  – {"200": N, "404": N, ...}  (string keys for JSON)
            requests_by_path    – {"/path": N, ...} sorted highest-count first
        """
        with self._lock:
            return {
                "uptime_seconds": round(time.monotonic() - self._start_time, 2),
                "requests_total": self._requests_total,
                # String keys so JSON serialisation never needs int→str coercion
                "requests_by_status": {
                    str(code): count
                    for code, count in sorted(self._requests_by_status.items())
                },
                # Most-hit paths first — useful at a glance
                "requests_by_path": dict(
                    sorted(
                        self._requests_by_path.items(),
                        key=lambda item: item[1],
                        reverse=True,
                    )
                ),
            }

    @property
    def uptime_seconds(self) -> float:
        """Seconds elapsed since this collector was instantiated."""
        return round(time.monotonic() - self._start_time, 2)
