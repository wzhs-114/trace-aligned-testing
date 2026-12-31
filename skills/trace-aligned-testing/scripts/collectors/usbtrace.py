"""Short, explicitly authorized Windows USB ETW transfer-header observations."""

from __future__ import annotations

import csv
import ctypes
import math
import os
from pathlib import Path
import re
import subprocess
import sys
import time
import uuid

from core.session import write_new

_PROVIDERS = {
    "USBXHCI": "30e1d284-5d88-459c-83fd-6345b39b19ec",
    "UCX": "36da592d-e43a-4e28-af6f-4bc57c5a11e8",
    "USBHUB3": "ac52ad17-cc01-4f85-8df5-4dce4333c99b",
}
_PREFIX = "Microsoft-Windows-USB-"
_MAX_MB = 128
_MAX_EVENTS = 200_000
_EPOCH = 116444736000000000  # 100 ns Windows FILETIME ticks before Unix epoch


def _tools():
    if sys.platform != "win32":
        return None
    buf = ctypes.create_unicode_buffer(32768)
    if not 0 < ctypes.windll.kernel32.GetSystemDirectoryW(buf, len(buf)) < len(buf):
        return None
    system = Path(buf.value)
    tools = (system / "logman.exe", system / "WindowsPowerShell/v1.0/powershell.exe")
    return tools if all(p.is_file() for p in tools) else None


def _invoke(exe, *args, timeout=8, env=None):
    result = subprocess.run([str(exe), *args], timeout=timeout, env=env,
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL)
    if result.returncode:
        raise RuntimeError(f"USB trace operation failed (status {result.returncode})")
    return result.stdout


def _providers(logman):
    for name, guid in _PROVIDERS.items():
        try:
            data = _invoke(logman, "query", "providers", _PREFIX + name, timeout=3)
        except (OSError, subprocess.SubprocessError, RuntimeError):
            continue
        text = data.replace(b"\0", b"").decode("ascii", errors="ignore").lower()
        if guid in text and re.search(r"(?m)^\s*0x0*40\s+headersbustrace\b", text):
            yield name


def doctor(options: dict) -> dict:
    tools = _tools()
    if not tools:
        return {"available": False, "detail": "Need Windows logman and the Windows Event Log reader."}
    names = list(_providers(tools[0]))
    if not names:
        return {"available": False, "detail": "No verified USB HeadersBusTrace provider."}
    elevated = ctypes.windll.shell32.IsUserAnAdmin() == 1
    return {"available": elevated, "providers": names,
            "detail": "System-wide USB header ETW, no payload keywords." if elevated else
                      "USB headers supported. Requires a separately authorized elevated shell."}


# Read only system metadata via the Windows Event Log API. Never render EventData,
# XML, formatted messages, device IDs, paths or packet bytes. The ETL path and cap
# are data passed in the child environment, never interpolated into a shell command.
_READ = r"""
$ErrorActionPreference = "Stop"
$reader = [Diagnostics.Eventing.Reader.EventLogReader]::new(
    $env:TAT_USB_INPUT, [Diagnostics.Eventing.Reader.PathType]::FilePath)
try {
    $remaining = [int]$env:TAT_USB_LIMIT
    while ($null -ne ($evt = $reader.ReadEvent())) {
        try {
            # UCX event definitions can carry several keyword bits. Test
            # membership here. The capture request itself is strictly 0x40.
            if (($evt.Keywords -band 0x40) -eq 0) {continue}
            if ($remaining-- -le 0) {throw "Event budget exhausted"}
            $ticks = $evt.TimeCreated.ToUniversalTime().ToFileTimeUtc()
            [Console]::WriteLine("$ticks,$($evt.ProviderId),$($evt.Id),$($evt.Opcode)")
        } finally { $evt.Dispose() }
    }
} finally { $reader.Dispose() }
"""


def _export(reader, source, dest, utc_ns, end_us):
    lines = _invoke(reader, "-NoProfile", "-NonInteractive", "-Command", _READ, timeout=60,
                    env={**os.environ, "TAT_USB_INPUT": str(source), "TAT_USB_LIMIT": str(_MAX_EVENTS)})
    providers = {guid: name for name, guid in _PROVIDERS.items()}
    rows = []
    for line in lines.decode("ascii").splitlines():
        fields = line.split(",")
        if len(fields) != 4:
            raise ValueError("malformed USB metadata record")
        ticks, guid, event, opcode = fields
        provider = providers.get(guid.lower())
        if not provider:
            continue
        when = ((int(ticks) - _EPOCH) * 100 - utc_ns) // 1000
        if when < 0 or when > end_us + 100_000:
            raise ValueError("ETL UTC clock falls outside the observed run")
        if not (0 <= int(event) <= 65535 and (not opcode or 0 <= int(opcode) <= 255)):
            raise ValueError("invalid USB event descriptor")
        rows.append((when, provider, int(event), int(opcode) if opcode else ""))
        if len(rows) > _MAX_EVENTS:
            raise ValueError("USB event budget exhausted, choose a shorter recording")
    if not rows:
        raise ValueError("no verified USB transfer-header events")
    rows.sort(key=lambda item: item[0])
    with dest.open("x", encoding="utf-8", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(("t_us", "provider", "event_id", "opcode"))
        writer.writerows(rows)
    return len(rows)


def run(ctx) -> dict:
    if ctx.options.get("allow_system_trace") is not True:
        raise PermissionError("USB ETW requires explicit system-wide trace permission")
    if ctx.options.get("usb_id"):
        raise ValueError("USB ETW cannot be restricted by VID:PID")
    duration = float(ctx.options["duration"])
    startup = float(ctx.options.get("startup_timeout", 20))
    if not (0 < duration <= 300 and 0 < startup <= 120):
        raise ValueError("use up to 300 s of USB tracing and up to 120 s startup time")
    if not isinstance(ctx.utc_ns, int) or ctx.utc_ns <= 0:
        raise ValueError("need an observed UTC anchor")
    capability = doctor(ctx.options)
    if not capability["available"]:
        raise PermissionError(capability["detail"])
    providers = capability["providers"]
    logman, reader = _tools()
    name = "TAT-USB-" + uuid.uuid4().hex
    etl = ctx.root / "usb.etl"
    csv_file = ctx.root / "usbtrace.csv"
    if etl.exists() or csv_file.exists():
        raise FileExistsError("USB capture files already exist")
    if ctx.stop.is_set():
        raise RuntimeError("USB capture cancelled before start")
    # Give both startup phases headroom, even when OBS is waiting for first frames.
    limit = math.ceil(duration + 2 * startup + 10)
    write_new(ctx.root / "usb-start.json", {
        "session": name, "providers": providers, "mask": "0x40", "max_mb": _MAX_MB,
        "requested_us": ctx.elapsed_us(), "utc_ns": ctx.utc_ns, "limit_s": limit,
    })
    try:
        _invoke(logman, "create", "trace", name, "-p", _PREFIX + providers[0], "0x40", "5",
                "-o", str(etl), "-ct", "perf", "-f", "bin", "-max", str(_MAX_MB),
                "-rf", f"00:{limit // 60:02}:{limit % 60:02}", "-ets")
    except subprocess.TimeoutExpired:
        ctx.warn("usb_start_unconfirmed_check_named_session")
        raise
    try:
        for provider in providers[1:]:
            _invoke(logman, "update", "trace", name, "-p", _PREFIX + provider, "0x40", "5", "-ets")
        ctx.ready()
        if not ctx.stop.wait(timeout=limit):
            raise TimeoutError("USB trace exceeded its run budget")
    finally:
        try:
            _invoke(logman, "stop", name, "-ets", timeout=15)
        except Exception:
            ctx.warn("usb_stop_unconfirmed_check_named_session")
            raise
    end_us = ctx.elapsed_us()
    if not etl.is_file() or etl.stat().st_size == 0:
        raise ValueError("USB trace file missing or empty")
    if etl.stat().st_size >= _MAX_MB * 1024**2:
        ctx.warn("usb_size_limit_check_coverage")
    ctx.warn("usb_utc_alignment")
    if abs((time.time_ns() - ctx.utc_ns) // 1000 - end_us) > 100_000:
        ctx.warn("usb_utc_drift")
        raise ValueError("UTC moved relative to the session, keep the ETL separate")
    count = _export(reader, etl, csv_file, ctx.utc_ns, end_us)
    return {"files": ["usb-start.json", etl.name, csv_file.name], "samples": count,
            "unit": "provider_events", "clock": "utc_estimate", "providers": providers}
