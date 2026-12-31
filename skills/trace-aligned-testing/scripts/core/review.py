"""Join signal files by observed session time. Isolate unreliable clock bridges."""

from __future__ import annotations

from bisect import bisect_right
import csv
import json
import math
from pathlib import Path
import re

from align import number, read_clock, rows, safe_label, ticks
from .clock import video_clock_issues

US = 1_000_000
# Never interpret manifest filenames or an OBS output path as a file to open.
_EXPECTED = {
    "process": ("process.csv",), "hardware": ("hardware.csv",), "frames": ("frames.csv",),
    "gamepad": ("input.csv", "presses.csv"), "usb": ("usb.csv",),
    "haptics": ("haptics_blocks.csv",), "audio": ("audio.csv",),
    "usbtrace": ("usbtrace.csv",), "wpr": ("trace.etl",), "obs": ("obs.json", "clock.csv"),
}
_RATES = ("cpu_percent", "gpu_3d_percent")
_GAUGES = ("working_set_bytes", "private_bytes", "gpu_dedicated_bytes", "gpu_shared_bytes")


def _file(root, name):
    path = root / name
    if path.is_symlink() or (path.exists() and not path.is_file()):
        raise ValueError("review requires regular files in the run folder")
    return path


def read_session(root):
    return json.loads(_file(root, "session.json").read_text(encoding="utf-8"))


def _validate(root, manifest, warnings):
    if not isinstance(manifest, dict) or manifest.get("schema") != 1:
        raise ValueError("unsupported session manifest")
    parts = manifest.get("collectors", {})
    requested = manifest.get("requested", [])
    if (not isinstance(parts, dict) or not isinstance(requested, list)
            or any(not isinstance(x, str) for x in requested)):
        raise ValueError("invalid collector list")
    for item in (manifest, *parts.values()):
        if not isinstance(item, dict):
            raise ValueError("invalid collector metadata")
        codes = item.get("warnings", [])
        valid_code = r"[a-z0-9_]{1,96}|check_frame_session_tat-[0-9a-f]{32}"
        if not isinstance(codes, list) or any(
                not isinstance(c, str) or not re.fullmatch(valid_code, c) for c in codes):
            raise ValueError("invalid warning code")
        warnings.update(codes)
    pid = manifest.get("target_pid")
    if pid is not None and (type(pid) is not int or not 0 < pid < 2**32):
        raise ValueError("invalid session PID")
    measure = manifest.get("measurement")
    if not isinstance(measure, dict) or not {"start_us", "end_us"} <= set(measure):
        raise ValueError("no completed measurement interval")
    start, end = ticks(measure["start_us"], "start_us"), ticks(measure["end_us"], "end_us")
    if end <= start:
        raise ValueError("invalid measurement interval")
    if manifest.get("synthetic") is True:
        warnings.add("synthetic_capture")
    if manifest.get("state") != "complete" or manifest.get("error"):
        warnings.add("partial_session")
    for key in set(requested) | set(parts):
        if key not in _EXPECTED:
            continue
        if parts.get(key, {}).get("state", "stopped") != "stopped":
            warnings.add(key + "_incomplete")
        for name in _EXPECTED[key]:
            if not _file(root, name).is_file():
                warnings.add("missing_" + name.partition(".")[0] + "_file")
    return start, end


def _timebase(root, manifest, warnings, start, end):
    obs = manifest.get("collectors", {}).get("obs")
    if obs is None and "obs" not in manifest.get("requested", []):
        return None
    try:
        if (not obs or obs.get("state") != "stopped" or obs.get("error")
                or {"obs_segment_boundary", "partial_session", "obs_identity_lost",
                    "obs_check_recorder", "obs_stalled", "obs_output_unknown"} & warnings):
            raise ValueError("uncertain recording ownership or segment")
        sidecar = json.loads(_file(root, "obs.json").read_text(encoding="utf-8"))
        if (not isinstance(sidecar, dict) or sidecar.get("complete") is not True
                or sidecar.get("stop_confirmed") is not True):
            raise ValueError("unknown segment boundary")
        clock = read_clock(_file(root, "clock.csv"))
        warnings.update(clock.warnings)
        issues = video_clock_issues(clock, sidecar)
        warnings.update(issues)
        if issues or clock.zero_us > start or clock.last_us < start or clock.first_us >= end:
            raise ValueError("unreliable video alignment")
        if sidecar.get("media_verified") is not True:
            warnings.add("video_unverified")
        return clock
    except (OSError, ValueError, csv.Error):
        warnings.add("obs_not_linked")
        return None


class _Streams:
    def __init__(self, root, manifest, warnings):
        self.root = root
        self.warnings = warnings
        self.start, self.end = _validate(root, manifest, warnings)
        self.pid = manifest.get("target_pid")
        self.native_gamepad = ("gamepad" in manifest.get("requested", [])
                               or "gamepad" in manifest.get("collectors", {}))
        self.clock = manifest.get("clock", {})
        if not isinstance(self.clock, dict):
            raise ValueError("invalid session clock")
        self.info = {}

    def read(self, file, *fields):
        path = _file(self.root, file)
        if not path.is_file():
            return
        info = self.info[file] = {"rows": 0, "in_measurement": 0}
        previous = -1
        for record, row in rows(path, ["t_us", *fields]):
            tick = ticks(row["t_us"], f"{file} record {record}")
            if tick < previous:
                raise ValueError(f"{file} clock went backwards")
            previous = tick
            info["rows"] += 1
            if self.start <= tick < self.end:
                info["in_measurement"] += 1
                yield tick, record, row
        if not info["in_measurement"] and file in ("process.csv", "hardware.csv", "input.csv"):
            self.warnings.add("no_" + file.partition(".")[0] + "_in_measurement")

    def target_matches(self, row, source):
        pid = row.get("pid", "").strip()
        if not pid:
            return True  # Legacy fixture without a PID column.
        if not re.fullmatch(r"[0-9]{1,10}", pid) or not 0 < int(pid) < 2**32:
            raise ValueError(f"invalid PID in {source}")
        if self.pid is None and source in ("process", "frames"):
            self.pid = int(pid)
        if self.pid is None or self.pid == int(pid):
            return True
        self.warnings.add(source + "_pid_mismatch")
        return False

    def rate_start(self, tick, row):
        """Interval readings are valid only if both ends belong to the comparison."""
        if not any(row.get(field, "").strip() for field in _RATES):
            return None
        raw = row.get("window_us", "").strip()
        if not raw or not (span := ticks(raw, "window_us")):
            self.warnings.add("unknown_rate_window")
            return None
        if tick - span < self.start:
            self.warnings.add("rate_overlaps_warmup")
            return None
        return tick - span


def _qpc_matches(clock, raw, tick):
    """A manual import must have used this session's origin and frequency."""
    origin = clock.get("qpc0")
    hz = clock.get("qpc_hz")
    if raw is None or (origin is None and hz is None):
        return True  # Earlier, already normalized input without native clock metadata.
    if (type(origin) is not int or type(hz) is not int or origin < 0 or hz <= 0
            or not re.fullmatch(r"[0-9]{1,20}", raw.strip())):
        return False
    # Use integer arithmetic for large native tick counts.
    return ((int(raw) - origin) * US + hz // 2) // hz == tick


def _frames(streams, threshold, events):
    """Keep raw row locators from a suspect QPC bridge, without assigning video times."""
    path = _file(streams.root, "frames.csv")
    if not path.is_file():
        return []
    warnings = streams.warnings
    linked = not {"qpc_clock_shift", "end_clock_unavailable", "frames_incomplete"} & warnings
    info = streams.info["frames.csv"] = {"rows": 0, "in_measurement": 0}
    candidates = []
    previous = -1
    for record, row in rows(path, ["t_us", "frame_ms", "swap_chain"]):
        tick = ticks(row["t_us"], "frame time")
        if tick < previous:
            raise ValueError("frames.csv clock went backwards")
        previous = tick
        info["rows"] += 1
        if not streams.target_matches(row, "frames"):
            continue
        if linked and not _qpc_matches(streams.clock, row.get("qpc"), tick):
            warnings.add("frame_qpc_mismatch")
            linked = False
        if streams.start <= tick < streams.end:
            info["in_measurement"] += 1
        if not row["frame_ms"].strip():
            warnings.add("missing_frame_intervals")
            continue
        frame = number(row["frame_ms"], "frame_ms")
        if frame < 0:
            raise ValueError("negative frame duration")
        if frame >= threshold:
            candidate = dict(source="frames.csv", record=record, kind="slow_frame", frame_ms=frame,
                             swap_chain=safe_label(row["swap_chain"]),
                             clock=safe_label(row.get("frame_clock", "")))
            if row.get("raw_record"):
                candidate["raw_record"] = ticks(row["raw_record"], "raw_record")
            candidates.append((tick, candidate))
    # Validate the entire file before joining even its first row.
    if not linked:
        warnings.add("frames_not_linked")
        info["in_measurement"] = None
        return [candidate for _, candidate in candidates]
    if not info["in_measurement"]:
        warnings.add("no_frames_in_measurement")
    events.extend(dict(item, t_us=tick) for tick, item in candidates if streams.start <= tick < streams.end)
    return []


def _input_events(streams, events):
    logged = [dict(source="presses.csv", record=record, t_us=tick, kind="button",
                   button=safe_label(row["button"]))
              for tick, record, row in streams.read("presses.csv", "button")]
    source = _file(streams.root, "input.csv")
    if not streams.native_gamepad or not source.is_file():
        events.extend(logged)
        return
    from collectors.gamepad import Edges

    # Use the same continuity policy as live capture. Warmup can establish a
    # baseline but must never contribute an event outside the measurement.
    edges = Edges()
    derived = []
    for record, row in rows(source, ["t_us", "seq", "buttons"]):
        tick = ticks(row["t_us"], "controller time")
        keys = edges.update(int(row["seq"]), row["buttons"], tick)
        if not streams.start <= tick < streams.end:
            continue
        if edges.gap:
            events.append(dict(source="input.csv", record=record, t_us=tick, kind="report_gap", **edges.gap))
            if edges.gap["sequence_gap"]:
                streams.warnings.add("gamepad_sequence_gap")
            if edges.gap["time_gap"]:
                streams.warnings.add("gamepad_time_gap")
        derived.extend(dict(source="input.csv", record=record, t_us=tick, kind="button", button=key)
                       for key in keys)
    if [(e["t_us"], e["button"]) for e in logged] != [(e["t_us"], e["button"]) for e in derived]:
        streams.warnings.add("presses_reconstructed_from_input")
        events.extend(derived)
    else:
        for key, raw in zip(logged, derived):
            key["input_record"] = raw["record"]
        events.extend(logged)


def _collect(streams, threshold, cpu):
    events = []
    if cpu is not None:
        if not _file(streams.root, "process.csv").is_file():
            streams.warnings.add("missing_process_file")
        for tick, record, row in streams.read("process.csv", "cpu_percent"):
            if not streams.target_matches(row, "process") or not row["cpu_percent"].strip():
                continue
            rate_start = streams.rate_start(tick, row)
            value = number(row["cpu_percent"], "cpu_percent")
            if rate_start is not None and value >= cpu:
                events.append(dict(source="process.csv", record=record, t_us=tick, kind="cpu_window",
                                   cpu_percent=value, interval_start_us=rate_start))
    separate = _frames(streams, threshold, events)
    _input_events(streams, events)
    for tick, record, row in streams.read("usb.csv", "event", "device"):
        if row["event"] in ("arrived", "removed"):
            events.append(dict(source="usb.csv", record=record, t_us=tick, kind=row["event"],
                               device=safe_label(row["device"])))
    return sorted(events, key=lambda e: e["t_us"]), separate


def _windows(events, left, right, start, end, clock):
    zero = clock.zero_us if clock else 0
    windows = []
    for event in events:
        tick = event["t_us"]
        event["at_s"] = (tick - zero) / US
        if clock and not clock.first_us <= tick <= clock.last_us:
            event["extrapolated"] = True
        a, b = max(start, tick - left), min(end, tick + right)
        if windows and a <= windows[-1]["end_us"]:
            w = windows[-1]
            w["end_us"] = max(w["end_us"], b)
        else:
            w = {"start_us": a, "end_us": b, "events": [], "context": {}}
            windows.append(w)
        w["events"].append(event)
    for w in windows:
        w["start_s"] = (w["start_us"] - zero) / US
        w["end_s"] = (w["end_us"] - zero) / US
        if clock and (w["start_us"] < clock.first_us or w["end_us"] > clock.last_us):
            w["extrapolated"] = True
    return windows


def _context(streams, windows):
    # USB ETW is contextual only. A provider event by itself is not a hitch.
    starts = [w["start_us"] for w in windows]
    warnings = streams.warnings
    for key in ("process", "hardware", "usbtrace", "procmon", "input", "audio"):
        file = key + ".csv"
        if key in ("usbtrace", "procmon") and _file(streams.root, file).is_file():
            unsafe = {"wall_clock_shift", "end_clock_unavailable"}
            if key == "usbtrace":
                unsafe.update(("usb_utc_drift", "usbtrace_incomplete"))
            if warnings & unsafe:
                warnings.add(key + "_not_linked")
                continue
        for tick, index, row in streams.read(file):
            if key in ("process", "procmon") and not streams.target_matches(row, key):
                continue
            if key == "procmon":
                if row.get("marker_count") == "1":
                    warnings.add("procmon_single_marker")
                elif row.get("marker_count") != "2" or not row.get("check_residual_us"):
                    warnings.add("procmon_unknown_markers")
            n = bisect_right(starts, tick) - 1
            if n < 0 or tick > windows[n]["end_us"]:
                continue
            context = windows[n]["context"].setdefault(file, {"first_record": index, "rows": 0})
            context["last_record"] = index
            context["rows"] += 1
            if key == "audio" and row["present"] == "1" and row["peak"].strip():
                field = "max_" + row["role"] + "_peak"
                peak = number(row["peak"], "peak")
                context[field] = max(peak, context.get(field, peak))
            if key == "process":
                rate_start = streams.rate_start(tick, row)
                include_rates = rate_start is not None and rate_start >= starts[n]
                if not include_rates and any(row.get(f, "").strip() for f in _RATES):
                    context["excluded_rate_rows"] = context.get("excluded_rate_rows", 0) + 1
                for field in (_GAUGES + _RATES if include_rates else _GAUGES):
                    if row.get(field, "").strip():
                        value = number(row[field], field)
                        metric = "max_" + field
                        context[metric] = max(value, context.get(metric, value))


def report(root: Path, *, frame_ms=50, before=1, after=1, cpu=None, audio_threshold=1e-5):
    """Build navigation aids only for the confirmed measurement interval."""
    if not math.isfinite(frame_ms) or frame_ms <= 0:
        raise ValueError("frame-ms must be positive")
    if cpu is not None and (not math.isfinite(cpu) or not 0 <= cpu <= 100):
        raise ValueError("cpu-at-least must be a percentage")
    if not 0 <= audio_threshold <= 1:
        raise ValueError("audio threshold must be a normalized level")
    left, right = ticks(before, "before", US), ticks(after, "after", US)
    manifest = read_session(root)
    warnings = set()
    streams = _Streams(root, manifest, warnings)
    start, end = streams.start, streams.end
    clock = _timebase(root, manifest, warnings, start, end)
    events, separate = _collect(streams, frame_ms, cpu)
    extra, blocks = {}, []
    if _file(root, "audio.csv").is_file():
        from .audio_review import NATIVE, analyze, native_gap
        extra["audio"], levels = analyze(streams.read("audio.csv", *NATIVE), "audio.csv",
                                         audio_threshold, start, end, warnings, native_gap(manifest))
        events.extend(levels)
    haptic_file = _file(root, "haptics_blocks.csv")
    if haptic_file.is_file() and ("haptics" in manifest.get("requested", [])
                                  or "haptics" in manifest.get("collectors", {})):
        from .controller import haptic_context, haptic_review
        extra["haptics"], blocks = haptic_review(haptic_file, manifest, start, end, events, warnings)
    events.sort(key=lambda event: event["t_us"])
    windows = _windows(events, left, right, start, end, clock)
    _context(streams, windows)
    if blocks:
        haptic_context(blocks, windows)
    selection = {"frame_ms": frame_ms, "cpu_at_least": cpu, "before_s": before, "after_s": after}
    if "audio" in extra:
        selection["audio_threshold"] = audio_threshold
    return {"timebase": "estimated_video" if clock else "session",
            "measurement": {"start_us": start, "end_us": end},
            "review_s": sum(w["end_us"] - w["start_us"] for w in windows) / US,
            "selection": selection, **extra,
            "events": len(events), "windows": windows, "unlinked_frames": separate,
            "streams": streams.info, "warnings": sorted(warnings)}
