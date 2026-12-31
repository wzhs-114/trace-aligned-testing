"""Record OBS time anchors through a caller-supplied status callback.

Use one instance per uninterrupted recording segment, away from the sampler's
hot path. The host owns the recorder, credentials, file and segment boundaries.
"""

from __future__ import annotations

import csv
import time
from typing import Callable, Mapping, TextIO


class SegmentEnded(RuntimeError):
    """The host must confirm recording state and start a fresh segment."""


class AnchorLog:
    """Append timing data to an empty, exclusively created CSV. Single writer."""

    def __init__(self, stream: TextIO, origin_ns: int,
                 now_ns: Callable[[], int] = time.monotonic_ns):
        if stream.tell() != 0:
            raise ValueError("use a fresh CSV for each recording segment")
        self._stream = stream
        self._writer = csv.writer(stream)
        self._origin = origin_ns
        self._now = now_ns
        self._last_ms = -1
        self._last_us = -1
        self._ended = False
        self._writer.writerow(("mid_us", "obs_ms", "rtt_us"))
        self._stream.flush()

    def seal(self) -> None:
        """Call on any output rotation, pause, reconnect or lost ownership."""
        self._ended = True

    def poll(self, read_status: Callable[[], Mapping[str, object]]) -> int:
        """Bracket one bounded GetRecordStatus call and return elapsed OBS ms."""
        if self._ended:
            raise SegmentEnded("this segment is closed")
        try:
            before = self._now()
            status = read_status()
            after = self._now()
            if self._ended or status.get("outputActive") is not True:
                raise SegmentEnded("recording ended or changed")
            if status.get("outputPaused") is not False:
                raise SegmentEnded("recording paused or pause state unavailable")
            elapsed = status.get("outputDuration")
            if type(elapsed) is not int or elapsed < 0 or elapsed < self._last_ms:
                raise SegmentEnded("invalid or decreasing OBS duration")
            mid = ((before + after) // 2 - self._origin) // 1000
            if before < self._origin or after < before or mid <= self._last_us:
                raise SegmentEnded("invalid monotonic clock or origin")
            self._writer.writerow((mid, elapsed, (after - before) // 1000))
            self._stream.flush()
            self._last_us = mid
            self._last_ms = elapsed
            return elapsed
        except BaseException:
            # Preserve earlier rows and the original exception. A missed boundary
            # during a failed request cannot be ruled out by the next timestamp.
            self.seal()
            raise
