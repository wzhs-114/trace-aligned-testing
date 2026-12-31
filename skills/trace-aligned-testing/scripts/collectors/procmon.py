"""Import an operator-filtered Process Monitor CSV. Never control a global instance."""

from __future__ import annotations

import csv
import math
from pathlib import Path
import re
from decimal import Decimal, InvalidOperation

DAY = 86_400_000_000
CLOCK = re.compile(r"(\d{1,2}):(\d{2}):(\d{2})(?:[.,](\d{1,9}))?\s*(AM|PM)?", re.I)


def _timestamp(raw):
    """Allow a ProcMon time of day or an explicit numeric relative time in seconds."""
    match = CLOCK.fullmatch(raw.strip())
    if not match:
        try:
            seconds = Decimal(raw.strip().replace(",", "."))
            if seconds.is_finite() and 0 <= seconds < 1_000_000_000:
                return int(seconds * 1_000_000), False
        except (InvalidOperation, ValueError):
            pass
        raise ValueError("use HH:MM:SS.fffffff or seconds, without a date")
    hour, minute, second = map(int, match.group(1, 2, 3))
    frac, meridiem = match.group(4, 5)
    if meridiem:
        if not 1 <= hour <= 12:
            raise ValueError("invalid 12-hour clock")
        hour = hour % 12 + (12 if meridiem.upper() == "PM" else 0)
    if hour >= 24 or minute >= 60 or second >= 60:
        raise ValueError("invalid time of day")
    return (hour * 3600 + minute * 60 + second) * 1_000_000 + int(((frac or "") + "000000")[:6]), True


def _events(source, time_col, pid):
    with source.open("r", encoding="utf-8-sig", newline="") as stream:
        table = csv.DictReader(stream, strict=True)
        fields = table.fieldnames or []
        if len(fields) != len(set(fields)) or not {time_col, "PID", "Operation", "Result"} <= set(fields):
            raise ValueError("need a unique timestamp, PID, Operation and Result header")
        previous = None
        rollover = 0
        kind = None
        for record, row in enumerate(table, 2):
            if None in row or None in row.values():
                raise ValueError(f"invalid width at record {record}")
            if row["PID"].strip() != str(pid):
                continue
            cur, is_clock = _timestamp(row[time_col])
            if kind is not None and kind != is_clock:
                raise ValueError("mixed clock formats")
            kind = is_clock
            if previous is not None and cur < previous:
                if not is_clock or previous < DAY * 3 // 4 or cur >= DAY // 4 or rollover:
                    raise ValueError("time moved backwards, check the segment and local clock")
                rollover = DAY
            previous = cur
            yield record, cur + rollover, row


def _field(text):
    # CSV is commonly opened in a spreadsheet. Do not pass through formulas,
    # untrusted details, command lines, names, registry keys or paths.
    value = " ".join(text.split())
    return value if re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_ ()/-]{0,95}", value) else "other"


def normalize(source: Path, dest: Path, *, pid: int, anchor_record: int, anchor_us: int,
              time_col="Time of Day", check_record=None, check_us=None, tolerance_ms=100):
    """Require an observed marker, never infer time zero from the first row."""
    if (check_record is None) != (check_us is None):
        raise ValueError("provide both check-record and check-us")
    if time_col.strip().casefold() in {"pid", "operation", "process name", "result", "path", "detail",
                                       "duration", "thread id", "sequence"}:
        raise ValueError("select a column containing event timestamps")
    if not 0 < pid < 2**32 or anchor_us < 0 or anchor_record < 2:
        raise ValueError("invalid PID or marker")
    if check_record is not None and (check_record <= anchor_record or check_us <= anchor_us):
        raise ValueError("second marker must be later")
    if not math.isfinite(tolerance_ms) or tolerance_ms < 0:
        raise ValueError("invalid tolerance")
    markers = {i: t for i, t, _ in _events(source, time_col, pid)
               if i in {anchor_record, check_record}}
    if anchor_record not in markers or (check_record is not None and check_record not in markers):
        raise ValueError("marker missing from target PID")
    offset = anchor_us - markers[anchor_record]
    residual = None
    if check_record is not None:
        if markers[check_record] <= markers[anchor_record]:
            raise ValueError("source markers must advance")
        residual = markers[check_record] + offset - check_us
        if abs(residual) > tolerance_ms * 1000:
            raise ValueError("second marker disagrees, split and re-anchor")
    count = skipped = 0
    with dest.open("x", encoding="utf-8", newline="") as out:
        writer = csv.writer(out)
        writer.writerow(("t_us", "pid", "operation", "result", "raw_record", "marker_count",
                         "check_residual_us"))
        for index, stamp, row in _events(source, time_col, pid):
            if stamp + offset < 0:
                skipped += 1
                continue
            writer.writerow((stamp + offset, pid, _field(row["Operation"]), _field(row["Result"]),
                             index, len(markers), residual))
            count += 1
    return {"files": [dest.name], "samples": count, "before_origin": skipped,
            "check_residual_us": residual, "warnings": ["single_marker"] if residual is None else []}
