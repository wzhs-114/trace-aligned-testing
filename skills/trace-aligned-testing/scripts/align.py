#!/usr/bin/env python3
"""Map events from one monotonic clock onto a single continuous video segment."""

from __future__ import annotations

import argparse
import csv
import json
import math
import statistics
import sys
import unicodedata
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Iterator

US = 1_000_000
SCALES = {"s": US, "ms": 1000, "us": 1, "ns": 0.001}


def number(value, field: str) -> float:
    """Reject booleans, non-finite numbers and blanks without echoing private values."""
    try:
        if isinstance(value, bool):
            raise ValueError()
        result = float(value)
        if math.isfinite(result):
            return result
    except (TypeError, ValueError, OverflowError):
        pass
    raise ValueError(f"{field} must be a finite number")


def ticks(value, field: str, scale=1) -> int:
    n = number(value, field)
    if n < 0 or n * scale >= 2**53:
        raise ValueError(f"{field} must be a nonnegative run-relative time, check units")
    return round(n * scale)


def rows(path: Path, required: list[str]) -> Iterator[tuple[int, dict]]:
    """Yield CSV record numbers, counting the header as record 1."""
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream, strict=True)
        names = reader.fieldnames or []
        if not names or len(set(names)) != len(names) or any(not n.strip() for n in names):
            raise ValueError("CSV requires a header with unique, nonempty names")
        for col in required:
            if col not in names:
                raise ValueError(f"CSV is missing column {col!r}")
        for index, row in enumerate(reader, 2):
            if None in row or None in row.values():
                raise ValueError(f"CSV record {index} has a different width than its header")
            yield index, row


@dataclass(frozen=True)
class Clock:
    zero_us: int
    anchors: int
    startup_zeros: int
    spread_us: int
    max_rtt_us: int | None
    first_us: int
    last_us: int
    duration_us: int | None
    warnings: list[str]


def read_clock(path: Path, duration_s=None, review_ms=100) -> Clock:
    limit = ticks(review_ms, "review-ms", 1000)
    warnings = []
    if path.suffix.lower() == ".csv":
        samples = [row for _, row in rows(path, ["mid_us", "obs_ms"])]
        meta = {}
    else:
        with path.open(encoding="utf-8-sig") as stream:
            meta = json.load(stream)
        if not isinstance(meta, dict):
            raise ValueError("expected a JSON object with a clock array")
        samples = meta.get("clock")
    if not isinstance(samples, list) or not samples:
        raise ValueError("no clock samples, keep the event timeline separate")
    if meta.get("warnings") or meta.get("error"):
        warnings.append("source_flagged")
    probe = meta.get("probe") or {}
    if not isinstance(probe, dict):
        raise ValueError("probe must be an object")
    if probe.get("track_verified") is False:
        warnings.append("track_unverified")
    measured = meta.get("duration_s")
    if measured is None and probe.get("track_verified") is not False:
        measured = probe.get("duration_s")
    duration = ticks(measured, "duration_s", US) if measured is not None else None
    if duration_s is not None:
        chosen = ticks(duration_s, "duration-s", US)
        if duration is not None and chosen != duration:
            warnings.append("duration_overridden")
        duration = chosen
    if duration is None:
        warnings.append("unknown_duration")
    elif not duration:
        raise ValueError("video duration must be positive")

    offsets, mids, rtts = [], [], []
    first_obs = None
    previous_mid = previous_obs = -1
    for index, sample in enumerate(samples, 1):
        tag = f"anchor {index}"
        if not isinstance(sample, dict):
            raise ValueError(f"{tag} must be an object")
        for key in ("paused", "outputPaused"):
            if key in sample and str(sample[key]).strip().lower() not in ("false", "0"):
                raise ValueError(f"{tag} is paused or ambiguous, split and re-anchor each segment")
        mid = ticks(sample.get("mid_us"), f"{tag} mid_us")
        obs = ticks(sample.get("obs_ms"), f"{tag} obs_ms", 1000)
        if mid <= previous_mid or obs < previous_obs:
            raise ValueError(f"{tag} clock reset or out of order, split and re-anchor")
        previous_mid, previous_obs = mid, obs
        if obs == 0:
            continue
        if first_obs is None:
            first_obs = obs
        offsets.append(mid - obs)
        mids.append(mid)
        if sample.get("rtt_us") not in (None, ""):
            rtts.append(ticks(sample["rtt_us"], f"{tag} rtt_us"))
    if not offsets:
        raise ValueError("no positive OBS duration, keep the event timeline separate")
    if len(offsets) == 1:
        warnings.append("single_anchor")
    elif first_obs == previous_obs:
        raise ValueError("OBS clock never advanced, check for a pause or failed capture")
    if len(rtts) != len(offsets):
        warnings.append("missing_rtt")
    spread = max(offsets) - min(offsets)
    if spread > limit:
        warnings.append("offset_spread")
    if rtts and max(rtts) > limit:
        warnings.append("slow_probe")
    if duration is not None and previous_obs > duration + limit:
        warnings.append("anchor_past_end")
    zero = round(statistics.median(offsets))
    for key in ("zero_us", "video_zero_us"):
        if meta.get(key) is not None and abs(number(meta[key], key) - zero) > 1:
            warnings.append("stored_offset_differs")
            break
    return Clock(zero, len(offsets), len(samples) - len(offsets), spread,
                 max(rtts, default=None), mids[0], mids[-1], duration, warnings)


def safe_label(value: str) -> str:
    clean = "".join(c if not unicodedata.category(c).startswith("C") else " " for c in value)
    return " ".join(clean.split())[:80]


def review(clock: Clock, path: Path, *, time_col="t_s", unit="s", label_col=None,
           metric=None, minimum=None, before=1.0, after=1.0) -> dict:
    if (metric is None) != (minimum is None):
        raise ValueError("use --metric and --at-least together")
    cutoff = number(minimum, "at-least") if metric is not None else None
    left = ticks(before, "before", US)
    right = ticks(after, "after", US)
    required = [name for name in (time_col, label_col, metric) if name is not None]
    events, windows = [], []
    total = missing = 0
    previous = -1
    duration = clock.duration_us
    for index, row in rows(path, required):
        total += 1
        tick = ticks(row[time_col], f"record {index} time", SCALES[unit])
        if tick < previous:
            raise ValueError(f"record {index} time moved backwards, check segment and clock")
        previous = tick
        if metric is not None:
            if not row[metric].strip():
                missing += 1
                continue
            value = number(row[metric], f"record {index} metric")
            if value < cutoff:
                continue
        t = tick - clock.zero_us
        item = {"record": index, "video_s": t / US}
        if label_col is not None:
            item["label"] = safe_label(row[label_col])
        if metric is not None:
            item["value"] = value
        events.append(item)
        if t < 0 or (duration is not None and t >= duration):
            item["position"] = "before_start" if t < 0 else "past_end"
            continue
        item["position"] = "bracketed" if clock.first_us <= tick <= clock.last_us else "extrapolated"
        start, end = max(0, t - left), t + right
        if duration is not None:
            end = min(end, duration)
        if windows and start <= windows[-1][1]:
            windows[-1][1] = max(windows[-1][1], end)
        else:
            windows.append([start, end])
        item["window"] = len(windows)
    warnings = clock.warnings.copy()
    if missing:
        warnings.append("missing_metrics")
    if not total:
        warnings.append("empty_log")
    elif not windows:
        warnings.append("no_review_windows")
    output_clock = asdict(clock)
    del output_clock["warnings"]
    return {
        "clock": output_clock, "warnings": warnings, "records": total,
        "missing_metrics": missing, "events": events,
        "windows": [{"id": i, "start_s": a / US, "end_s": b / US}
                    for i, (a, b) in enumerate(windows, 1)],
        "review_s": sum(b - a for a, b in windows) / US,
    }


def render(report: dict) -> str:
    c = report["clock"]
    rtt = "unknown" if c["max_rtt_us"] is None else f"{c['max_rtt_us']} us"
    lines = [
        f"Estimated video zero {c['zero_us']} us  |  {c['anchors']} anchors  |  "
        f"spread {c['spread_us'] / 1000:.3f} ms  |  max RTT {rtt}",
        f"{report['records']} records  |  {len(report['events'])} selected  |  "
        f"{report['missing_metrics']} missing metrics",
    ]
    if report["warnings"]:
        lines.append("Check: " + ", ".join(report["warnings"]))
    for window in report["windows"]:
        lines.append(f"W{window['id']}  {window['start_s']:.3f} - {window['end_s']:.3f} s")
    lines.append(f"Review {report['review_s']:.3f} s across {len(report['windows'])} window(s)")
    for e in report["events"]:
        tag = f"W{e['window']}" if "window" in e else "--"
        lines.append(f"{tag}  {e['video_s']:.6f} s  record {e['record']}  {e['position']}  "
                     f"{e.get('label', '')} {e.get('value', '')}".rstrip())
    return "\n".join(lines)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("clock", type=Path, help="clock JSON or CSV for one segment")
    parser.add_argument("events", type=Path, help="ordered event CSV with the same time origin")
    parser.add_argument("--time-col", default="t_s", help="event timestamp column (default t_s)")
    parser.add_argument("--unit", choices=SCALES, default="s", help="event time unit (default s)")
    parser.add_argument("--label-col", help="optional short non-sensitive event name")
    parser.add_argument("--metric", help="numeric column to filter, paired with --at-least")
    parser.add_argument("--at-least", type=float, help="inclusive lower bound in the metric's units")
    parser.add_argument("--before", type=float, default=1, help="seconds before each event (default 1)")
    parser.add_argument("--after", type=float, default=1, help="seconds after each event (default 1)")
    parser.add_argument("--duration-s", type=float, help="verified video length in seconds")
    parser.add_argument("--review-ms", type=float, default=100, help="clock warning threshold in ms")
    parser.add_argument("--json", action="store_true", help="print a machine-readable report")
    args = parser.parse_args(argv)
    try:
        clock = read_clock(args.clock, args.duration_s, args.review_ms)
        result = review(clock, args.events, time_col=args.time_col, unit=args.unit,
                        label_col=args.label_col, metric=args.metric, minimum=args.at_least,
                        before=args.before, after=args.after)
    except (OSError, ValueError, csv.Error) as exc:
        parser.error(str(exc))
    print(json.dumps(result, indent=2, allow_nan=False)
          if args.json else render(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
