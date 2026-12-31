"""Replay gamepad input edges and nearby measured haptic blocks from one segment."""

from __future__ import annotations

from bisect import bisect_left
import csv
import json
import math
from pathlib import Path

from align import read_clock, rows, ticks, number
from collectors.gamepad import Edges
from .clock import video_clock_issues


def _metadata(path):
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(data, dict):
        raise ValueError("invalid segment metadata")
    return data


def _clock(folder, warnings):
    status = {}
    clocks = [folder / p for p in ("sync.json", "clock.csv") if (folder / p).is_file()]
    if len(clocks) > 1:
        raise ValueError("ambiguous segment clock")
    try:
        manifest = folder / "session.json"
        state = _metadata(manifest) if manifest.is_file() else {}
        if "schema" in state:
            # Native runs use the exact same evidence checks as review and audio.
            from .review import _validate, _timebase
            flags = set()
            start, end = _validate(folder, state, flags)
            clock = _timebase(folder, state, flags, start, end)
            if "partial_session" in flags:
                flags.add("input_session_interrupted")
            if not clock:
                flags.add("unusable_video_clock" if clocks else "no_video_clock")
            warnings.extend(sorted(flags))
            return clock
        if state.get("error") or state.get("state", "complete") != "complete":
            warnings.append("input_session_interrupted")
            raise ValueError("incomplete session")
        if not clocks:
            warnings.append("no_video_clock")
            return None
        path = clocks[0]
        if path.name == "sync.json":
            meta = _metadata(path)
            if (meta.get("error") or meta.get("started") is False
                    or ("video" in meta and not meta["video"])):
                raise ValueError("interrupted recording")
        else:
            sidecar = folder / "obs.json"
            if manifest.is_file():
                obs = state.get("collectors", {}).get("obs", {})
                if (obs.get("state") != "stopped"
                        or "obs_segment_boundary" in obs.get("warnings", []) or not sidecar.is_file()):
                    raise ValueError("unconfirmed OBS session")
            if sidecar.is_file():
                status = _metadata(sidecar)
                if status.get("complete") is not True or status.get("stop_confirmed") is not True:
                    raise ValueError("unconfirmed OBS segment")
                if status.get("media_verified") is not True:
                    warnings.append("video_unverified")
            else:
                warnings.append("standalone_clock_unverified")
        clock = read_clock(path)
    except (ValueError, TypeError, AttributeError, OSError, csv.Error):
        warnings.append("unusable_video_clock")
        return None
    warnings.extend(clock.warnings)
    issues = video_clock_issues(clock, status)
    if issues:
        warnings.extend(sorted(issues.difference(warnings)))
        warnings.append("unusable_video_clock")
        return None
    return clock


def _blocks(path, rate):
    result = []
    missing = gaps = 0
    end_pos = last = last_end = None
    for index, row in rows(path, ["t_us", "frame_count", "status_flags", "left_peak", "right_peak"]):
        count = int(row["frame_count"])
        flags = int(row["status_flags"])
        if count <= 0 or flags < 0:
            raise ValueError("bad haptic block metadata")
        pos = int(row["device_position"]) if row.get("device_position") else None
        if pos is not None and pos < 0:
            raise ValueError("negative device position")
        jump = last is not None and (bool(flags & 1) or (end_pos is not None and end_pos != pos))
        end_pos = pos + count if pos is not None else None
        if not row["t_us"] or flags & ~3 or not row["left_peak"] or not row["right_peak"]:
            missing += 1
            continue
        tick = ticks(row["t_us"], "haptic t_us")
        if last is not None and tick < last:
            raise ValueError("haptic clock reset")
        peaks = [number(row[key], key) for key in ("left_peak", "right_peak")]
        if min(peaks) < 0:
            raise ValueError("negative absolute peak")
        if flags & 2 and any(peaks):  # A silent packet cannot vouch for nonzero peaks.
            missing += 1
            continue
        length = round(1_000_000 * count / rate)
        # Small packet timestamp jitter is common. Retain the measured times
        # and use the tolerance only to classify discontinuities.
        if last_end is not None and abs(tick - last_end) > min(1000, length / 10):
            jump = True
        gaps += int(jump)
        last, last_end = tick, tick + length
        result.append((tick, last_end, index, *peaks, jump))
    return result, missing, gaps


def _nearby(blocks, starts, longest, tick, length):
    # A packet crossing either boundary can peak outside the interval.
    # Count its coverage, but never attribute its peak to the window.
    limit = tick + length
    first = bisect_left(starts, tick - longest)
    last = bisect_left(starts, limit)
    portion = []
    observed = excluded = discontinuities = largest_gap = 0
    cursor = tick
    for block in blocks[first:last]:
        start, end = block[:2]
        if end <= tick:
            continue
        largest_gap = max(largest_gap, start - cursor)
        observed += max(0, min(end, limit) - max(cursor, start))
        cursor = max(cursor, end)
        discontinuities += int(block[5] and start >= tick)
        if start < tick or end > limit:
            excluded += 1
        else:
            portion.append(block)
    coverage = {"window_us": length, "observed_us": observed,
                "largest_gap_us": max(largest_gap, limit - cursor),
                "boundary_blocks_excluded": excluded, "discontinuities": discontinuities}
    if not portion:
        return None, coverage
    return {"first_record": portion[0][2], "last_record": portion[-1][2],
            "blocks": len(portion), "first_us": portion[0][0], "end_us": max(v[1] for v in portion),
            "max_left_peak": max(v[3] for v in portion),
            "max_right_peak": max(v[4] for v in portion)}, coverage


def haptic_link_ok(manifest, warnings):
    problems = {"qpc_clock_shift", "end_clock_unavailable", "haptic_clock_unreliable"}
    collectors = manifest.get("collectors", {})
    if not isinstance(collectors, dict):
        raise ValueError("invalid haptic collector list")
    collector = collectors.get("haptics", {})
    if not isinstance(collector, dict):
        raise ValueError("invalid haptic collector")
    for data in (manifest, collector):
        flags = data.get("warnings", [])
        if not isinstance(flags, list) or any(not isinstance(flag, str) for flag in flags):
            raise ValueError("invalid haptic warnings")
    if (problems.intersection(manifest.get("warnings", []))
            or problems.intersection(collector.get("warnings", []))):
        return False
    return not problems.intersection(warnings)


def haptic_review(path, manifest, start, end, events, warnings):
    """Bound haptic evidence to complete packets inside the selected measurement."""
    rate = manifest.get("collectors", {}).get("haptics", {}).get("sample_rate_hz", 48000)
    if rate != 48000:
        raise ValueError("unsupported live haptic sample rate")
    if not haptic_link_ok(manifest, warnings):
        warnings.add("haptics_not_linked")
        return {"linked": False}, []
    blocks, missing, gaps = _blocks(path, rate)
    if missing or gaps:
        warnings.add("haptic_coverage_incomplete")
    valid = [b for b in blocks if start <= b[0] and b[1] <= end]
    active = None
    nonzero = 0
    for tick, limit, record, left, right, jump in valid:
        on = bool(left or right)
        nonzero += int(on)
        if on and (not active or jump):
            events.append(dict(source=path.name, record=record, t_us=tick, kind="haptic_signal",
                               block_end_us=limit, left_peak=left, right_peak=right,
                               baseline=active is None or jump))
        active = on
    if not valid:
        warnings.add("no_haptic_blocks_in_measurement")
    elif not nonzero:
        warnings.add("no_nonzero_haptic_blocks_in_measurement")
    return {"linked": True, "valid_blocks": len(valid), "nonzero_blocks": nonzero,
            "missing_in_file": missing, "gaps_in_file": gaps, "sample_rate_hz": rate}, valid


def haptic_context(blocks, windows):
    if not blocks:
        return
    starts = [b[0] for b in blocks]
    longest = max(b[1] - b[0] for b in blocks)
    for win in windows:
        summary, coverage = _nearby(blocks, starts, longest, win["start_us"],
                                    win["end_us"] - win["start_us"])
        win["haptic_coverage"] = coverage
        if summary:
            win["context"]["haptics_blocks.csv"] = {"rows": summary["blocks"], **summary}


def review_controller(folder: Path, window_ms=200.0, rate=48000):
    """Read input.csv or signals/input.csv. No manual retyping or device access."""
    if (not math.isfinite(window_ms) or not 0 < window_ms <= 60_000
            or type(rate) is not int or not 0 < rate <= 1_000_000 or round(window_ms * 1000) < 1):
        raise ValueError("invalid controller review window or sample rate")
    roots = [f for f in (folder, folder / "signals") if (f / "input.csv").is_file()]
    if len(roots) != 1:
        raise ValueError("select a single input segment")
    data = roots[0]
    warnings = []
    clock = _clock(folder, warnings)

    haptics = data / "haptics_blocks.csv"
    manifest = folder / "session.json"
    if haptics.is_file() and manifest.is_file():
        meta = _metadata(manifest)
        if not haptic_link_ok(meta, warnings):
            warnings.append("haptics_not_linked")
            haptics = None
        elif meta.get("collectors", {}).get("haptics", {}).get("sample_rate_hz", rate) != rate:
            raise ValueError("use the recorded sample rate for haptic blocks")
    if data != folder and (data / "session.json").is_file():
        source = _metadata(data / "session.json")
        if source.get("error"):
            warnings.append("input_session_interrupted")
            clock = None
        if haptics and haptics.is_file() and source.get("sample_rate_hz") not in (None, rate):
            raise ValueError("use the recorded sample rate for haptic blocks")
    blocks, missing, gaps = _blocks(haptics, rate) if haptics and haptics.is_file() else ([], 0, 0)
    if not blocks:
        warnings.append("no_haptic_blocks")
    if missing or gaps:
        warnings.append("haptic_coverage_incomplete")
    starts = [s[0] for s in blocks]
    longest = max((b[1] - b[0] for b in blocks), default=0)
    edges = Edges()
    events, interruptions = [], []
    count = 0
    previous = -1
    for index, row in rows(data / "input.csv", ["t_us", "seq", "buttons"]):
        tick = ticks(row["t_us"], "controller t_us")
        if tick < previous:
            raise ValueError("controller timestamps moved backwards")
        previous = tick
        count += 1
        pressed = edges.update(int(row["seq"]), row["buttons"], tick)
        if edges.gap:
            interruptions.append({"t_us": tick, "input_record": index, **edges.gap})
        for button in pressed:
            event = {"t_us": tick, "button": button, "input_record": index}
            if clock:
                stamp = tick - clock.zero_us
                event["video_s"] = stamp / 1_000_000
                if stamp < 0 or (clock.duration_us is not None and stamp >= clock.duration_us):
                    event["position"] = "outside"
                elif clock.first_us <= tick <= clock.last_us:
                    event["position"] = "bracketed"
                else:
                    event["position"] = "extrapolated"
            event["nearby_haptics"], event["haptic_coverage"] = _nearby(
                blocks, starts, longest, tick, round(window_ms * 1000))
            events.append(event)
    if not count:
        raise ValueError("empty controller input")
    if edges.gaps:
        warnings.append("gamepad_sequence_gap")
    if edges.time_gaps:
        warnings.append("gamepad_time_gap")
    if blocks and any(not e["nearby_haptics"] for e in events):
        warnings.append("missing_haptics_in_window")
    if blocks and any(e["haptic_coverage"]["largest_gap_us"] > 1000 for e in events):
        warnings.append("haptic_window_incomplete")
    outside = sum(e.get("position") == "outside" for e in events)
    return {"reports": count, "presses": len(events), "sequence_gaps": edges.gaps,
            "time_gaps": edges.time_gaps, "outside_video": outside if clock else None,
            "video_candidates": len(events) - outside if clock else None,
            "haptic_blocks": len(blocks), "missing_blocks": missing, "block_gaps": gaps,
            "review_ms": window_ms, "sample_rate_hz": rate if blocks else None,
            "warnings": warnings, "events": events, "report_gaps": interruptions}
