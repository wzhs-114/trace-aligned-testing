"""Read a running MSI Afterburner monitor. Never create a mapping or set controls."""

from __future__ import annotations

import csv
import ctypes as ct
import math
import os
import struct
import time

FIELDS = ("t_us", "sample_us", "poll_age_s", "gpu_index", "slot", "metric", "unit", "value")
_HEADER = struct.Struct("<8I")
_MAX_VIEW = 16 * 1024**2
# Fixed source IDs from the MAHM v2 monitor ABI. Never export free-form device names.
_METRICS = {
    0x00: ("gpu_temp_c", "C"),
    0x02: ("gpu_memory_temp_c", "C"),
    0x10: ("gpu_fan_percent", "%"),
    0x11: ("gpu_fan_rpm", "RPM"),
    0x20: ("gpu_clock_mhz", "MHz"),
    0x22: ("gpu_memory_clock_mhz", "MHz"),
    0x30: ("gpu_load_percent", "%"),
    0x31: ("gpu_memory_mb", "MB"),
    0x60: ("gpu_power_percent", "%"),
    0x61: ("gpu_power_w", "W"),
    0x80: ("cpu_temp_c", "C"),
    0x90: ("cpu_load_percent", "%"),
    0x91: ("ram_mb", "MB"),
    0xA0: ("cpu_clock_mhz", "MHz"),
    0x100: ("cpu_power_w", "W"),
}


def _header(data):
    if len(data) < _HEADER.size:
        raise ValueError("Short MAHM header")
    magic, version, head, count, stride, poll, _, _ = _HEADER.unpack_from(data)
    if magic != 0x4D41484D or version >> 16 != 2:
        raise ValueError("Inactive or unsupported MAHM mapping")
    if head < _HEADER.size or not count or stride < 1324 or head + count * stride > _MAX_VIEW:
        raise ValueError("Invalid MAHM layout")
    return head, count, stride, poll


def _decode(data, now_s):
    head, count, stride, poll = _header(data)
    if len(data) != head + count * stride:
        raise ValueError("Truncated or changed MAHM layout")
    age = int(now_s) - poll
    if not 0 <= age <= 10:
        raise ValueError("Stale or future MAHM poll")
    readings = []
    for slot in range(count):
        base = head + slot * stride
        # Value follows five 260-byte strings. Skip limits and presentation flags.
        value, gpu, source = struct.unpack_from("<f12xII", data, base + 1300)
        if source not in _METRICS:
            continue
        metric, unit = _METRICS[source]
        raw_unit = data[base + 260:base + 520].partition(b"\0")[0].strip()
        if unit == "C":
            raw_unit = raw_unit.removeprefix(b"\xc2\xb0").removeprefix(b"\xb0")
        if raw_unit.lower() != unit.lower().encode("ascii"):
            continue
        # FLT_MAX is a missing measurement in this ABI. Zero is valid.
        if not math.isfinite(value) or abs(value) > 3.4e38:
            value = None
        readings.append((None if gpu == 0xFFFFFFFF else gpu, slot, metric, unit, value))
    if not readings:
        raise ValueError("No supported monitor sources with recognized units")
    return age, readings


def _read(name="MAHMSharedMemory"):
    """Ask Windows for each exact view size, so a corrupt length cannot overread it."""
    if os.name != "nt":
        raise RuntimeError("MSI Afterburner monitoring requires Windows")
    kernel = ct.WinDLL("kernel32.dll", use_last_error=True)
    ptr, u32 = ct.c_void_p, ct.c_uint32
    kernel.OpenFileMappingW.argtypes = [u32, ct.c_int, ct.c_wchar_p]
    kernel.OpenFileMappingW.restype = ptr
    kernel.MapViewOfFile.argtypes = [ptr, u32, u32, u32, ct.c_size_t]
    kernel.MapViewOfFile.restype = ptr
    kernel.UnmapViewOfFile.argtypes = [ptr]
    kernel.CloseHandle.argtypes = [ptr]
    read_only = 4  # FILE_MAP_READ
    handle = kernel.OpenFileMappingW(read_only, 0, name)
    if not handle:
        raise RuntimeError("MAHM unavailable. Check that Afterburner monitoring is active")

    def copy(size):
        address = kernel.MapViewOfFile(handle, read_only, 0, 0, size)
        if not address:
            raise RuntimeError("Cannot map the requested MAHM range")
        try:
            return ct.string_at(address, size)
        finally:
            kernel.UnmapViewOfFile(address)

    try:
        for _ in range(3):
            header = copy(_HEADER.size)
            head, count, stride, _ = _header(header)
            data = copy(head + count * stride)
            if header == data[:_HEADER.size] == copy(_HEADER.size):
                return data
        raise RuntimeError("MAHM layout or poll changed during read")
    finally:
        kernel.CloseHandle(handle)


def doctor(options):
    try:
        _, readings = _decode(_read(), time.time())
    except (ValueError, RuntimeError, OSError) as error:
        return {"available": False, "detail": str(error)}
    valid = sum(row[-1] is not None for row in readings)
    return {"available": bool(valid), "detail": "Read-only MAHM v2 snapshot",
            "sensors": len(readings), "valid": valid}


def run(ctx):
    interval = float(ctx.options.get("interval", 0.5))
    if not math.isfinite(interval) or interval <= 0:
        raise ValueError("Expected a positive sampling interval")
    path = ctx.root / "hardware.csv"
    count = polls = missing = 0
    with path.open("x", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(FIELDS)
        while not ctx.stop.is_set():
            start = ctx.elapsed_us()
            data = _read()
            end = ctx.elapsed_us()
            age, rows = _decode(data, time.time())
            signature = [row[:-1] for row in rows]
            if polls and signature != layout:
                raise RuntimeError("MAHM sensor selection changed. Start a new segment")
            layout = signature
            for row in rows:
                writer.writerow(((start + end) // 2, end - start, age, *row))
                if row[-1] is None:
                    missing += 1
            count += len(rows)
            polls += 1
            stream.flush()
            if polls == 1:
                if missing == count:
                    raise RuntimeError("No usable MAHM readings")
                ctx.ready()
            ctx.stop.wait(max(0, interval - (ctx.elapsed_us() - start) / 1e6))
    if missing:
        ctx.warn("hardware_metrics_incomplete")
    return {"files": [path.name], "samples": count, "polls": polls, "missing": missing}
