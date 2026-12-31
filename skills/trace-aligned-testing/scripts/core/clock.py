"""Bridge one monotonic session clock to native QPC and UTC without mixing units."""

from __future__ import annotations

from dataclasses import asdict, dataclass
import sys
import time


def video_clock_issues(clock, sidecar):
    """Do not give the same unreliable clock two verdicts in different reports."""
    issues = {"offset_spread", "slow_probe", "single_anchor", "anchor_past_end"} & set(clock.warnings)
    if "samples" in sidecar:
        count = sidecar["samples"]
        if type(count) is not int or count != clock.anchors:
            issues.add("obs_anchor_count_mismatch")
    return issues


def windows_counter():
    """Return the native QueryPerformanceCounter reader and its measured frequency."""
    if sys.platform != "win32":
        return None, None
    import ctypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    for func in (kernel.QueryPerformanceFrequency, kernel.QueryPerformanceCounter):
        func.argtypes = [ctypes.POINTER(ctypes.c_longlong)]
        func.restype = ctypes.c_int

    def read(func=kernel.QueryPerformanceCounter):
        ticks = ctypes.c_longlong()
        if not func(ctypes.byref(ticks)):
            raise ctypes.WinError(ctypes.get_last_error())
        return ticks.value

    freq = read(kernel.QueryPerformanceFrequency)
    if freq <= 0:
        raise ValueError("invalid performance counter frequency")
    return read, freq


@dataclass(frozen=True)
class Point:
    origin_ns: int
    qpc0: int | None
    qpc_hz: int | None
    utc_ns: int
    bracket_ns: int

    def fields(self):
        return asdict(self)

    def elapsed_us(self):
        return (time.monotonic_ns() - self.origin_ns) // 1000

    def compare(self, later: Point):
        """Measure consistency at the other end. Never stretch a recording to fit."""
        delta = later.origin_ns - self.origin_ns
        result = {"elapsed_us": delta // 1000,
                  "wall_residual_us": (later.utc_ns - self.utc_ns - delta) // 1000}
        if self.qpc_hz and later.qpc_hz == self.qpc_hz:
            scaled = (later.qpc0 - self.qpc0) * 1_000_000_000
            result["qpc_residual_us"] = (scaled // self.qpc_hz - delta) // 1000
        return result


def anchor():
    read, freq = windows_counter()
    points = []
    for _ in range(7):
        before = time.monotonic_ns()
        ticks = read() if read else None
        wall = time.time_ns()
        after = time.monotonic_ns()
        points.append(Point((before + after) // 2, ticks, freq, wall, after - before))
    return min(points, key=lambda p: p.bracket_ns)
