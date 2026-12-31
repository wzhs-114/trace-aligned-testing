"""Session-meter evidence from live rows or existing Web Audio QA exports."""

from __future__ import annotations

import csv
import json
import math
from pathlib import Path
import re

from align import number, read_clock, rows, ticks
from .clock import video_clock_issues
from .review import US, _file, _timebase, _validate, read_session

NATIVE = ("id", "role", "present", "active", "volume", "muted", "peak")
ROLES = ("target", "game", "web")


def _id(row):
    value = row["id"].strip()
    if not re.fullmatch(r"[1-9][0-9]{0,8}", value):
        raise ValueError("expected a positive local audio session number")
    return int(value)


def _bit(row, name, *, optional=False):
    raw = row[name].strip()
    if optional and not raw:
        return None
    if raw not in ("0", "1"):
        raise ValueError(f"invalid audio {name} flag")
    return bool(int(raw))


def _level(row, field):
    if not row[field].strip():
        return None
    value = number(row[field], field)
    if value < 0 or (field == "volume" and value > 1):
        raise ValueError(f"audio {field} must be normalized")
    return value


def _timed(path, field, fields, scale):
    previous = -1
    for record, row in rows(path, [field, *fields]):
        tick = ticks(row[field], field, scale)
        if tick < previous:
            raise ValueError("audio rows out of time order")
        previous = tick
        yield tick, record, row


def _export(folder, warnings):
    """As-of join. A later mixer setting must never be applied to an earlier peak."""
    columns = ("id", "role", "active", "volume", "muted", "present")
    changes = _timed(_file(folder, "sessions.csv"), "t_s", columns, US)
    peaks = _timed(_file(folder, "peaks.csv"), "t_s", ("id", "peak"), US)
    change = next(changes, None)
    states = {}
    for tick, record, row in peaks:
        while change is not None and change[0] <= tick:
            state = change[2]
            idx = _id(state)
            if _bit(state, "present"):
                states[idx] = state
            else:
                states.pop(idx, None)
            change = next(changes, None)
        state = states.get(_id(row))
        if not state:
            warnings.add("audio_unassigned_peaks")
            continue
        yield tick, record, dict(state, peak=row["peak"])


def _empty():
    return dict(valid=0, above=0, missing=0, max_peak=None, muted_samples=0,
                zero_volume_samples=0, above_while_muted=0)


def _count(target, peak, volume, muted, above):
    target["muted_samples"] += int(muted is True)
    target["zero_volume_samples"] += int(volume == 0)
    if peak is None:
        target["missing"] += 1
    else:
        target["valid"] += 1
        target["max_peak"] = max(target["max_peak"] or 0, peak)
        target["above"] += int(above)
        target["above_while_muted"] += int(above and muted is True)


def analyze(observations, source, threshold, start, end, warnings, gap_us=100_000):
    """Return compact transitions and per-session facts, never a claim of audibility."""
    if not math.isfinite(threshold) or not 0 <= threshold <= 1:
        raise ValueError("audio threshold must be between 0 and 1")
    sessions, roles, previous, identities, last_tick = {}, {}, {}, {}, {}
    events = []
    for tick, record, row in observations:
        if tick < start or (end is not None and tick >= end):
            continue
        idx = _id(row)
        role = row["role"]
        if role not in ROLES or identities.setdefault(idx, role) != role:
            raise ValueError("invalid or changing audio session role")
        if tick <= last_tick.get(idx, -1):
            raise ValueError("duplicate or decreasing audio timestamp within a session")
        last_tick[idx] = tick
        base = dict(t_us=tick, source=source, record=record, role=role, session=idx)
        if not _bit(row, "present"):
            if previous.pop(idx, None) is not None:
                events.append(dict(base, kind="audio_removed"))
            continue
        active = _bit(row, "active")
        muted = _bit(row, "muted", optional=True)
        volume, peak = _level(row, "volume"), _level(row, "peak")
        if muted is None or volume is None:
            warnings.add("audio_mixer_unavailable")
        if peak is not None and peak > 1:
            warnings.add("audio_peak_above_one")
        key = str(idx)
        mixer = {"active": active, "volume": volume, "muted": muted}
        if key not in sessions:
            sessions[key] = dict(_empty(), role=role, first_record=record, max_interval_us=0,
                                 first_mixer=mixer, mixer_changes=0, mixer_missing=0, active_samples=0)
        item = sessions[key]
        item["last_record"] = record
        item["last_mixer"] = mixer
        item["mixer_missing"] += int(volume is None or muted is None)
        item["active_samples"] += int(active)
        above = peak is not None and peak > threshold
        if role not in roles:
            roles[role] = _empty()
        for target in (roles[role], item):
            _count(target, peak, volume, muted, above)
        prior = previous.get(idx)
        if prior:
            interval = tick - prior[0]
            item["max_interval_us"] = max(item["max_interval_us"], interval)
            if interval > gap_us:
                warnings.add("audio_sampling_gap")
                events.append(dict(base, kind="audio_gap", interval_start_us=prior[0],
                                   host_interval_us=interval))
                prior = None
        if (prior and None not in (volume, muted, prior[1], prior[2])
                and (abs(prior[1] - volume) > 1e-5 or prior[2] != muted)):
            item["mixer_changes"] += 1
            events.append(dict(base, kind="audio_mixer_change", volume=volume, muted=muted))
        if peak is None:
            warnings.add("audio_peak_unavailable")
            if prior is None or prior[3] is not None:
                events.append(dict(base, kind="audio_peak_missing"))
        elif above and (prior is None or prior[3] is not True):
            events.append(dict(base, kind="audio_above", peak=peak, active=active, volume=volume,
                               muted=muted, baseline=prior is None or prior[3] is None))
        previous[idx] = tick, volume, muted, above if peak is not None else None
    if not any(item["valid"] for item in sessions.values()):
        warnings.add("audio_no_valid_meter")
    if ("game" in roles) != ("web" in roles):
        warnings.add("audio_one_role_only")
    if len(sessions) > len(roles):
        warnings.add("audio_multiple_sessions_per_role")
    return {"threshold": threshold, "roles": roles, "sessions": sessions}, events


def _json(path):
    obj = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(obj, dict):
        raise ValueError("expected audio metadata object")
    return obj


def _export_clock(folder, warnings):
    result = _file(folder, "result.json")
    meta = _json(result) if result.is_file() else {}
    if meta.get("warnings") or meta.get("state") == "review":
        warnings.add("audio_source_flagged")
    if meta.get("demo"):
        warnings.add("synthetic_audio")
    flags = meta.get("warnings", [])
    if not isinstance(flags, list) or not all(isinstance(flag, str) for flag in flags):
        raise ValueError("invalid audio result warnings")
    recorder_failed = any(flag.startswith("请检查 OBS 状态及原片") for flag in flags)
    interrupted = meta.get("state") not in (None, "saved", "review")
    if interrupted:
        warnings.add("partial_session")
    rec = _file(folder, "recording.json")
    if not rec.is_file():
        warnings.add("no_video_clock")
        return None
    try:
        info = _json(rec)
        if (interrupted or recorder_failed or info.get("requested") is False or info.get("error")
                or info.get("changed") or info.get("paused") or info.get("split")):
            raise ValueError("unconfirmed recording")
        clock = read_clock(rec)
        warnings.update(clock.warnings)
        if video_clock_issues(clock, {}) or "stored_offset_differs" in clock.warnings:
            raise ValueError("unreliable anchors")
        if not result.is_file():
            warnings.add("standalone_clock_unverified")
        warnings.add("video_unverified")
        return clock
    except (OSError, ValueError, csv.Error):
        warnings.add("obs_not_linked")
        return None


def audio_report(folder: Path, threshold=1e-5, video_range=None):
    native = _file(folder, "audio.csv").is_file()
    legacy = any(_file(folder, name).is_file() for name in ("peaks.csv", "sessions.csv"))
    if native == legacy:
        raise ValueError("select one run containing audio.csv or the peaks.csv and sessions.csv pair")
    warnings = set()
    gap_us = 100_000
    if native:
        manifest = read_session(folder)
        start, end = _validate(folder, manifest, warnings)
        clock = _timebase(folder, manifest, warnings, start, end)
        gap_us = native_gap(manifest)
        source = "audio.csv"
        observations = _timed(_file(folder, source), "t_us", NATIVE, 1)
    else:
        source, start, end = "peaks.csv", 0, None
        clock = _export_clock(folder, warnings)
        observations = _export(folder, warnings)
    zero = clock.zero_us if clock else 0
    if video_range is not None:
        if not clock:
            raise ValueError("a video range requires a reliable recording clock")
        left, right = (ticks(v, "video range", US) for v in video_range)
        if right <= left or (clock.duration_us is not None and right > clock.duration_us):
            raise ValueError("video range outside the recording or empty")
        if zero + left < start or (end is not None and zero + right > end):
            raise ValueError("video range outside the measurement")
        start, end = zero + left, zero + right
        if start < clock.first_us or end > clock.last_us:
            warnings.add("extrapolated_range")
    data, events = analyze(observations, source, threshold, start, end, warnings, gap_us)
    for event in events:
        tick = event["t_us"]
        event["at_s"] = (tick - zero) / US
        if clock:
            if tick < zero or (clock.duration_us is not None and tick - zero >= clock.duration_us):
                event["outside_video"] = True
            elif not clock.first_us <= tick <= clock.last_us:
                event["extrapolated"] = True
    return dict(data, events=events, timebase="estimated_video" if clock else "session",
                video_zero_us=zero if clock else None, video_range=video_range, warnings=sorted(warnings))


def native_gap(manifest):
    sampling = manifest.get("sampling", {})
    if not isinstance(sampling, dict):
        raise ValueError("invalid sampling metadata")
    return max(100_000, 3 * ticks(sampling.get("audio_interval", 0.025), "audio interval", US))


def describe(data):
    lines = [f"Time base: {data['timebase']}   |   session meter > {data['threshold']:g}"]
    for name, item in data["roles"].items():
        lines.append(f"{name}: {item['above']}/{item['valid']} above threshold, "
                     f"{item['missing']} missing, max {item['max_peak']}, "
                     f"{item['above_while_muted']} above while muted")
    if not data["roles"]:
        lines.append("No session readings in this interval.")
    for idx, item in data["sessions"].items():
        first = item["first_mixer"]
        vol = "unknown" if first["volume"] is None else f"{first['volume']:.1%}"
        mute = {True: "yes", False: "no", None: "unknown"}[first["muted"]]
        lines.append(f"  {item['role']} #{idx}: initial volume {vol}, muted {mute}, "
                     f"{item['mixer_changes']} observed mixer changes")
    if data["warnings"]:
        lines.append("Check: " + ", ".join(data["warnings"]))
    return "\n".join(lines)
