"""Prefer RTSS, fall back to Afterburner at preflight, then pin one source."""

from __future__ import annotations

import csv
import math
import struct
import time

from core.winmon import read_view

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
    def extent(data):
        head, count, stride, _ = _header(data)
        return head + count * stride

    with read_view(name, _HEADER.size, extent) as (copy, size):
        for _ in range(3):
            header = copy(0, _HEADER.size)
            data = copy(0, size)
            if header == data[:_HEADER.size] == copy(0, _HEADER.size):
                return data
    raise RuntimeError("MAHM layout or poll changed during read")


def _afterburner():
    return _decode(_read(), time.time())


def _usable(rows, options):
    valid = [row[2] for row in rows if row[-1] is not None]
    if not valid:
        raise ValueError("No valid hardware samples")
    if set(options.get("hardware_require") or ()) - set(valid):
        raise ValueError("Required metric unavailable. Valid: " + ", ".join(sorted(set(valid))))
    return valid


def doctor(options):
    source = options.get("hardware_source", "auto")
    checks = ("rtss", "afterburner") if source == "auto" else (source,)
    errors = []
    for name in checks:
        try:
            if name == "rtss":
                from .rtss import Reader

                _, rows = Reader(options).read()
                detail = "Read-only RTSS OverlayEditor HAL snapshot"
            elif name == "afterburner":
                _, rows = _afterburner()
                detail = "Read-only Afterburner MAHM v2 snapshot"
            else:
                raise ValueError("Unknown hardware source")
            valid = _usable(rows, options)
            result = {"available": True, "source": name, "detail": detail,
                      "sensors": len(rows), "valid": len(valid), "metrics": sorted(set(valid))}
            if errors:
                result["fallback"] = errors[0]
            return result
        except (OSError, ValueError, RuntimeError) as exc:
            reason = "Cannot read local monitor files" if isinstance(exc, OSError) else str(exc)
            errors.append(f"{name}: {reason}")
    return {"available": False, "detail": " / ".join(errors)}


def run(ctx):
    interval = float(ctx.options.get("interval", 0.5))
    if not math.isfinite(interval) or interval <= 0:
        raise ValueError("Expected a positive sampling interval")
    source = ctx.options.get("hardware_source", "auto")
    if source == "auto":
        probe = doctor(ctx.options)
        if not probe["available"]:
            raise RuntimeError(probe["detail"])
        source = probe["source"]
    if source == "rtss":
        from .rtss import Reader

        reader = Reader(ctx.options)
        read = reader.read
    elif source == "afterburner":
        read = _afterburner
    else:
        raise ValueError("Unknown hardware source")

    path = ctx.root / "hardware.csv"
    count = polls = missing = 0
    with path.open("x", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(FIELDS)
        while not ctx.stop.is_set():
            start = ctx.elapsed_us()
            try:
                age, rows = read()
                if not polls:
                    _usable(rows, ctx.options)
            except (OSError, ValueError, RuntimeError):
                ctx.warn("hardware_source_unavailable")
                raise
            end = ctx.elapsed_us()
            signature = [row[:-1] for row in rows]
            if polls and signature != layout:
                ctx.warn("hardware_layout_changed")
                raise RuntimeError("Hardware sensor selection changed. Start a new segment")
            layout = signature
            for row in rows:
                writer.writerow(((start + end) // 2, end - start, age, *row))
                if row[-1] is None:
                    missing += 1
            count += len(rows)
            polls += 1
            stream.flush()
            if polls == 1:
                ctx.ready()
            ctx.stop.wait(max(0, interval - (ctx.elapsed_us() - start) / 1e6))
    if source == "rtss" and not reader.refreshed:
        ctx.warn("rtss_refresh_unconfirmed")
    if missing:
        ctx.warn("hardware_metrics_incomplete")
    return {"files": [path.name], "source": source, "samples": count, "polls": polls, "missing": missing}
