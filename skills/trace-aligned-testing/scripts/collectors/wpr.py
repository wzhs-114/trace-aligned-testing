"""Opt-in, named Windows Performance Recorder session. Never stop a global trace."""

from __future__ import annotations

import ctypes
from pathlib import Path
import subprocess
import sys
import uuid

from core.session import write_new

PROFILES = ("CPU", "GPU", "DiskIO", "FileIO", "Audio", "Video", "Registry", "Power")


def profiles(raw):
    """Accept just the named built-in profiles supported by this adapter."""
    result = []
    for arg in raw.split(","):
        name, dot, level = arg.strip().partition(".")
        normalized = next((p for p in PROFILES if p.lower() == name.lower()), None)
        if not normalized or (dot and level.lower() not in {"light", "verbose"}):
            raise ValueError("unknown WPR profile, use built-in name[.light|.verbose]")
        if any(x.partition(".")[0] == normalized for x in result):
            raise ValueError("repeated WPR profile")
        result.append(normalized + "." + (level.lower() or "light"))
    return result


def executable():
    if sys.platform != "win32":
        return None
    buf = ctypes.create_unicode_buffer(32768)
    length = ctypes.windll.kernel32.GetSystemDirectoryW(buf, len(buf))
    if not 0 < length < len(buf):
        return None
    path = Path(buf.value) / "wpr.exe"
    return path if path.is_file() else None


def doctor(options):
    selections = profiles(options.get("wpr_profiles", "CPU"))
    if not executable():
        return {"available": False, "detail": "Windows Performance Recorder not found"}
    elevated = ctypes.windll.shell32.IsUserAnAdmin() == 1
    return {"available": elevated, "profiles": selections,
            "detail": "System-wide ETL, no automatic elevation" if elevated
            else "WPR present. Use a separately authorized elevated shell for WPR"}


def invoke(exe, instance, args, timeout):
    """Discard native stdout, which can include local paths and trace contents."""
    result = subprocess.run([str(exe), *args, "-instancename", instance],
                            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL, timeout=timeout,
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if result.returncode:
        raise RuntimeError(f"WPR {args[0]} failed ({result.returncode})")


def run(ctx):
    if ctx.options.get("allow_system_trace") is not True:
        raise PermissionError("WPR needs explicit system-wide trace permission")
    exe = executable()
    if not exe or not doctor(ctx.options)["available"]:
        raise PermissionError("WPR is unavailable")
    selected = profiles(ctx.options.get("wpr_profiles", "CPU"))
    if ctx.stop.is_set():
        raise RuntimeError("cancelled before trace start")
    instance = "TAT" + uuid.uuid4().hex
    raw_dir = ctx.root / "wpr-parts"
    etl = ctx.root / "trace.etl"
    if etl.exists():
        raise FileExistsError("ETL already exists")
    raw_dir.mkdir()
    args = [part for p in selected for part in ("-start", p)]
    args += ["-filemode", "-recordtempto", str(raw_dir)]
    # No -force, global -cancel, or unscoped fallback. Keep the exact name for
    # manual recovery even when the start acknowledgement is lost.
    write_new(ctx.root / "wpr-start.json", {
        "instance": instance, "profiles": selected, "requested_us": ctx.elapsed_us(),
        "qpc0": ctx.qpc0, "qpc_hz": ctx.qpc_hz,
    })
    try:
        invoke(exe, instance, args, 15)
    except subprocess.TimeoutExpired:
        ctx.warn("wpr_start_unconfirmed_check_named_instance")
        raise
    started = ctx.elapsed_us()
    try:
        ctx.ready()
        ctx.stop.wait()
    finally:
        before = ctx.elapsed_us()
        try:
            invoke(exe, instance, ["-stop", str(etl), "Trace-aligned test", "-skipPdbGen"], 90)
        except Exception:
            ctx.warn("wpr_stop_unconfirmed_check_named_instance")
            raise
        write_new(ctx.root / "wpr-stop.json", {
            "instance": instance, "start_return_us": started,
            "stop_request_us": before, "stop_return_us": ctx.elapsed_us(),
        })
    if not etl.is_file() or etl.stat().st_size == 0:
        raise ValueError("expected a nonempty finalized trace")
    return {"files": ["wpr-start.json", "wpr-stop.json", etl.name], "samples": 1,
            "unit": "trace_file", "profiles": selected, "events_verified": False}
