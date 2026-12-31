"""Per-PID Windows measurements. No driver, admin restart or process injection."""

from __future__ import annotations

import csv
import ctypes as ct
import math
import os
from contextlib import ExitStack
from dataclasses import dataclass

U32, U64 = ct.c_uint32, ct.c_uint64
HANDLE, TEXT = ct.c_void_p, ct.c_wchar_p
GPU_FIELDS = ("gpu_dedicated_bytes", "gpu_shared_bytes", "gpu_3d_percent")
FIELDS = ("t_us", "sample_us", "window_us", "pid", "cpu_percent", "working_set_bytes",
          "private_bytes", "io_read_bytes", "io_write_bytes", *GPU_FIELDS)


def _dll(name, functions):
    library = ct.WinDLL(name, use_last_error=True)
    for fn, signature in functions.items():
        call = getattr(library, fn)
        call.restype, call.argtypes = signature[0], signature[1:]
    return library


class _Memory(ct.Structure):
    # PROCESS_MEMORY_COUNTERS_EX. The six intermediate counters are not exported.
    _fields_ = [("cb", U32), ("faults", U32), ("peak", ct.c_size_t),
                ("working", ct.c_size_t), ("unused", ct.c_size_t * 6),
                ("private", ct.c_size_t)]


@dataclass(frozen=True)
class _Snapshot:
    us: int
    cpu_ticks: int
    working: int | None
    private: int | None
    read: int | None
    written: int | None


class _Target:
    def __init__(self, pid):
        if os.name != "nt":
            raise RuntimeError("Process counters require Windows")
        if type(pid) is not int or not 0 < pid < 2**32:
            raise ValueError("Select a positive Windows process ID")
        self.api = _dll("kernel32.dll", {
            "OpenProcess": (HANDLE, U32, ct.c_int, U32),
            "CloseHandle": (ct.c_int, HANDLE),
            "WaitForSingleObject": (U32, HANDLE, U32),
            "GetProcessTimes": (ct.c_int, HANDLE, HANDLE, HANDLE, HANDLE, HANDLE),
            "GetProcessIoCounters": (ct.c_int, HANDLE, HANDLE),
            "K32GetProcessMemoryInfo": (ct.c_int, HANDLE, HANDLE, U32),
            "GetActiveProcessorCount": (U32, ct.c_uint16),
        })
        self.cpus = self.api.GetActiveProcessorCount(0xffff) or os.cpu_count() or 1
        # SYNCHRONIZE | PROCESS_QUERY_LIMITED_INFORMATION. Pin identity across PID reuse.
        self.handle = self.api.OpenProcess(0x100000 | 0x1000, 0, pid)
        if not self.handle:
            raise RuntimeError("Target absent or query access denied")

    def close(self):
        self.api.CloseHandle(self.handle)

    def check(self):
        if self.api.WaitForSingleObject(self.handle, 0) != 0x102:  # WAIT_TIMEOUT
            raise RuntimeError("Target exited or handle no longer valid")

    def read(self, now):
        self.check()
        memory = _Memory(cb=ct.sizeof(_Memory))
        io = (U64 * 6)()
        start, end, kernel, user = U64(), U64(), U64(), U64()
        before = now()
        if not self.api.GetProcessTimes(self.handle, ct.byref(start), ct.byref(end),
                                        ct.byref(kernel), ct.byref(user)):
            raise RuntimeError("Process timing data unavailable")
        mem_ok = self.api.K32GetProcessMemoryInfo(self.handle, ct.byref(memory), memory.cb)
        io_ok = self.api.GetProcessIoCounters(self.handle, io)
        return _Snapshot((before + now()) // 2, kernel.value + user.value,
                         memory.working if mem_ok else None, memory.private if mem_ok else None,
                         io[3] if io_ok else None, io[4] if io_ok else None)


class _Formatted(ct.Structure):
    _fields_ = [("status", U32), ("value", ct.c_double)]


class _Item(ct.Structure):
    _fields_ = [("name", TEXT), ("reading", _Formatted)]


def _reduce_gpu(items, pid, engine):
    """Keep exact PID matches. Never turn no matching instance into a measured zero."""
    values = []
    for name, status, value in items:
        name = (name or "").casefold().partition("#")[0]
        if not name.startswith(f"pid_{pid}_"):
            continue
        if engine and name.partition("_engtype_")[2].split()[-1:] != ["3d"]:
            continue
        if status not in (0, 1) or not math.isfinite(value) or value < 0:
            return None
        values.append(value)
    if not values:
        return None
    return round(max(values), 4) if engine else int(sum(values))


class _Gpu:
    """An optional PDH query scoped at source and filtered again on read."""

    def __init__(self, pid):
        self.pid = pid
        self.api = _dll("pdh.dll", {
            "PdhOpenQueryW": (U32, TEXT, HANDLE, HANDLE),
            "PdhAddEnglishCounterW": (U32, HANDLE, TEXT, HANDLE, HANDLE),
            "PdhCollectQueryData": (U32, HANDLE),
            "PdhGetFormattedCounterArrayW": (U32, HANDLE, U32, HANDLE, HANDLE, HANDLE),
            "PdhCloseQuery": (U32, HANDLE),
        })
        self.query = HANDLE()
        if self.api.PdhOpenQueryW(None, None, ct.byref(self.query)):
            raise OSError("PDH query unavailable")
        self.counters = []
        try:
            for path in (fr"\GPU Process Memory(pid_{pid}_*)\Dedicated Usage",
                         fr"\GPU Process Memory(pid_{pid}_*)\Shared Usage",
                         fr"\GPU Engine(pid_{pid}_*)\Utilization Percentage"):
                handle = HANDLE()
                result = self.api.PdhAddEnglishCounterW(self.query, path, None, ct.byref(handle))
                self.counters.append(None if result else handle)
        except BaseException:
            self.close()
            raise
        self.primed = False

    def close(self):
        self.api.PdhCloseQuery(self.query)

    def _value(self, handle, is_engine):
        if handle is None:
            return None
        read = self.api.PdhGetFormattedCounterArrayW
        # Instance lists can grow between the size and data queries.
        for _ in range(3):
            size, count = U32(), U32()
            params = (handle, 0x200, ct.byref(size), ct.byref(count))  # PDH_FMT_DOUBLE
            if read(*params, None) != 0x800007D2 or not 0 < size.value <= 8 * 1024**2:
                return None
            buffer = ct.create_string_buffer(size.value)
            status = read(*params, buffer)
            if status == 0x800007D2:  # PDH_MORE_DATA
                continue
            if status or count.value * ct.sizeof(_Item) > len(buffer):
                return None
            entries = ct.cast(buffer, ct.POINTER(_Item))
            items = ((x.name, x.reading.status, x.reading.value) for x in entries[:count.value])
            return _reduce_gpu(items, self.pid, is_engine)
        return None

    def sample(self):
        if self.api.PdhCollectQueryData(self.query):
            self.primed = False
            return (None,) * 3
        data = [self._value(h, i == 2) if i < 2 or self.primed else None
                for i, h in enumerate(self.counters)]
        self.primed = True
        return tuple(data)


def _deltas(prev, cur, cpus):
    if prev is None:
        return None, None, None, None
    elapsed = cur.us - prev.us
    if elapsed <= 0:
        raise RuntimeError("Process sample clock did not advance")

    def diff(a, b):
        return b - a if None not in (a, b) and b >= a else None

    ticks = diff(prev.cpu_ticks, cur.cpu_ticks)
    # GetProcessTimes uses 100 ns ticks. 100% is all active logical CPUs.
    cpu = None if ticks is None else round(ticks * 10 / (elapsed * cpus), 5)
    return elapsed, cpu, diff(prev.read, cur.read), diff(prev.written, cur.written)


def doctor(options):
    """No enumeration. An optional PID check never starts recording."""
    if os.name != "nt":
        return {"available": False, "detail": "Windows process counters required"}
    if options.get("pid") is None:
        return {"available": True, "detail": "Windows available. Select a PID for recording",
                "requires_pid": True}
    try:
        with ExitStack() as stack:
            target = _Target(options["pid"])
            stack.callback(target.close)
            target.check()
    except (OSError, RuntimeError, ValueError):
        return {"available": False, "detail": "Target absent or query access unavailable"}
    return {"available": True, "detail": "Target accessible. GPU metrics depend on driver and workload"}


def run(ctx):
    interval = float(ctx.options.get("interval", 0.5))
    if not math.isfinite(interval) or interval <= 0:
        raise ValueError("Expected a positive sampling interval")
    pid = ctx.options.get("pid")
    with ExitStack() as stack:
        target = _Target(pid)
        stack.callback(target.close)
        gpu = None
        if ctx.options.get("gpu", True):
            try:
                gpu = _Gpu(pid)
                stack.callback(gpu.close)
            except (OSError, AttributeError):
                ctx.warn("gpu_backend_unavailable")
        path = ctx.root / "process.csv"
        stream = stack.enter_context(path.open("x", newline="", encoding="utf-8"))
        writer = csv.writer(stream)
        writer.writerow(FIELDS)
        previous = None
        count = 0
        missing = set()
        while not ctx.stop.is_set():
            begin = ctx.elapsed_us()
            cur = target.read(ctx.elapsed_us)
            window, cpu, read, written = _deltas(previous, cur, target.cpus)
            counters = gpu.sample() if gpu else (None,) * 3
            target.check()
            cost = ctx.elapsed_us() - begin
            row = (cur.us, cost, window, pid, cpu, cur.working, cur.private, read, written, *counters)
            for name, value in zip(FIELDS, row):
                if value is None and (name not in GPU_FIELDS or gpu):
                    if count or name in ("working_set_bytes", "private_bytes"):
                        missing.add(name)
            writer.writerow(row)
            stream.flush()
            previous = cur
            count += 1
            if count == 1:
                ctx.ready()
            ctx.stop.wait(max(0, interval - cost / 1e6))
        if count == 1:
            ctx.warn("no_rate_sample")
        if missing:
            ctx.warn("process_metrics_incomplete")
        return {"files": [path.name], "samples": count, "logical_cpus": target.cpus,
                "missing_fields": sorted(missing)}
