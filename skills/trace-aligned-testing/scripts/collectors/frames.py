"""Capture an explicitly selected process with the Windows PresentMon console."""

from __future__ import annotations

import csv
import hashlib
import math
import re
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path

_COLUMNS = ("t_us", "frame_ms", "pid", "swap_chain", "raw_record", "frame_clock",
            "qpc", "cpu_busy_ms", "gpu_busy_ms", "gpu_ms", "display_ms")
# Each pair denotes the SAME event. CPUStartQPC is not interchangeable with TimeInQPC.
_FORMATS = (("timeinqpc", "msbetweenpresents", "present"),
            ("qpctime", "msbetweenpresents", "present"),
            ("cpustartqpc", "frametime", "cpu_start"))
# Only auto-select verified x64 console binaries from a registered RTSS install.
# An explicitly supplied, trusted 2.x binary can be selected independently.
_KNOWN = {
    "2.6.0": "b2a706bc6ad475749e3b7e3409263aa1e6906d45bdcf993f6dbc0f660188f1af",
    "2.3.1": "364e5d98d4d134bd54dd25c22ed2ca2f4883f8bc3ed6502bee0c151e3436d30c",
}


def _executable(options: dict) -> Path | None:
    override = options.get("presentmon")
    if override is not None:
        path = Path(override)
        if not path.is_absolute() or path.drive.startswith("\\"):
            return None
        path = path.resolve()
        if path.drive.startswith("\\"):
            return None
        return path if path.is_file() and path.suffix.lower() == ".exe" else None
    if sys.platform != "win32":
        return None
    import winreg

    key = r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\RTSS"
    for view in (winreg.KEY_WOW64_32KEY, winreg.KEY_WOW64_64KEY):
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, key, 0, winreg.KEY_READ | view) as h:
                value = winreg.QueryValueEx(h, "UninstallString")[0]
            uninstaller = Path(value.split('"')[1] if value.startswith('"') else value)
            if not uninstaller.is_absolute() or uninstaller.drive.startswith("\\"):
                continue
            directory = uninstaller.parent / "Plugins/Client/PresentMonDataProvider"
            for version, digest in _KNOWN.items():
                path = directory / f"PresentMon-{version}-x64.exe"
                if path.is_file() and path.stat().st_size < 4_000_000:
                    if hashlib.sha256(path.read_bytes()).hexdigest() == digest:
                        return path
        except (IndexError, OSError, TypeError):
            continue
    return None


def doctor(options: dict) -> dict:
    """Inspect the installation without launching tools or starting an ETW session."""
    if sys.platform != "win32":
        return {"available": False, "detail": "Live frames require Windows. CSV conversion is portable."}
    path = _executable(options)
    if path is None:
        return {"available": False, "detail": "Provide a trusted PresentMon 2.x console executable."}
    source = "Explicit" if options.get("presentmon") else "Verified RTSS-bundled"
    return {"available": True, "detail": f"{source} executable found. ETW access untested."}


def _require_int(value: int, name: str, minimum=1) -> None:
    if type(value) is not int or value < minimum:
        raise ValueError(f"invalid {name}")
    if name == "pid" and value > 0xFFFFFFFF:
        raise ValueError("invalid pid")


def _duration(row: dict, *names: str) -> float | str:
    value = next((row[n].strip() for n in names if n in row), "")
    if value.upper() in ("", "NA", "N/A"):
        return ""
    try:
        ms = float(value)
    except ValueError:
        raise ValueError(f"invalid {names[0]} duration") from None
    if not math.isfinite(ms) or ms < 0:
        raise ValueError(f"invalid {names[0]} duration")
    return ms


def _encoding(prefix: bytes) -> str:
    # Intel builds may switch from narrow output to UTF-16 when stdout
    # is redirected to a real file handle rather than a pipe.
    return "utf-16" if prefix[:2] in (b"\xff\xfe", b"\xfe\xff") else "utf-8-sig"


def normalize(source: Path, dest: Path, *, pid: int, qpc0: int, qpc_hz: int) -> dict:
    """Convert one run. Retain distinct swap chains, source record numbers and ticks."""
    _require_int(pid, "pid")
    _require_int(qpc0, "qpc0", 0)
    _require_int(qpc_hz, "qpc_hz")
    records = []
    last_tick = {}
    warnings = set()
    usable = 0
    # Application names in Windows console output can use the local code page.
    # Never export them. All selected fields must pass independent numeric checks.
    with source.open("rb") as binary:
        encoding = _encoding(binary.read(2))
    with source.open("r", encoding=encoding, errors="replace", newline="") as f:
        reader = csv.DictReader(f, strict=True)
        keys = [name.strip().lower() for name in reader.fieldnames or []]
        if not keys or len(set(keys)) != len(keys) or not all(keys):
            raise ValueError("missing or ambiguous PresentMon CSV header")
        if not {"processid", "swapchainaddress"}.issubset(keys):
            raise ValueError("missing ProcessID or SwapChainAddress")
        schema = next((pair for pair in _FORMATS if set(pair[:2]).issubset(keys)), None)
        if schema is None:
            raise ValueError("need raw QPC ticks and matching frame interval, use --qpc_time")
        tick_name, interval, clock = schema
        reader.fieldnames = keys
        for index, row in enumerate(reader, 2):
            if None in row or None in row.values():
                raise ValueError(f"invalid PresentMon record width at {index}")
            target = row["processid"].strip()
            if not re.fullmatch(r"[0-9]+", target):
                raise ValueError(f"invalid ProcessID at record {index}")
            if int(target) != pid:
                continue
            stamp = row[tick_name].strip()
            if not re.fullmatch(r"[0-9]+", stamp):
                raise ValueError(f"expected integer QPC ticks at record {index}")
            tick = int(stamp)
            if tick < qpc0:
                warnings.add("before_origin")
                continue
            address = row["swapchainaddress"].strip().lower()
            if not re.fullmatch(r"(?:0x[0-9a-f]+|[0-9]+)", address):
                raise ValueError(f"invalid swap chain at record {index}")
            chain = hex(int(address, 16 if address.startswith("0x") else 10))
            if tick < last_tick.get(chain, 0):
                raise ValueError(f"frame clock moved backwards on one swap chain at record {index}")
            last_tick[chain] = tick
            frame = _duration(row, interval) or ""
            usable += bool(frame)
            t_us = ((tick - qpc0) * 1_000_000 + qpc_hz // 2) // qpc_hz
            records.append((t_us, frame, pid, chain, index, clock, tick,
                            _duration(row, "mscpubusy", "cpubusy"),
                            _duration(row, "msgpubusy", "gpubusy"),
                            _duration(row, "msgputime", "gputime"),
                            _duration(row, "msbetweendisplaychange", "displayedtime")))
    if not usable:
        raise ValueError("no usable frame intervals for this PID and QPC origin")
    if len(last_tick) > 1:
        warnings.add("multiple_swap_chains")
    if usable < len(records):
        warnings.add("missing_frame_intervals")
    if "displayedtime" in keys and "msbetweendisplaychange" not in keys:
        display_metric = "displayed_duration"
    else:
        display_metric = "between_display_changes" if "msbetweendisplaychange" in keys else None
    records.sort(key=lambda item: item[6])
    with dest.open("x", encoding="utf-8", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(_COLUMNS)
        writer.writerows(records)
    return {"files": [dest.name], "samples": len(records), "usable_frames": usable,
            "swap_chains": len(last_tick), "frame_clock": clock,
            "display_metric": display_metric, "warnings": sorted(warnings)}


def _flags() -> int:
    return getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _help(exe: Path) -> str:
    # Both tested console releases send help to stderr and exit with status 1.
    info = subprocess.run([str(exe), "--help"], stdin=subprocess.DEVNULL,
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                          timeout=5, creationflags=_flags())
    usage = info.stdout.decode("utf-8", errors="replace")
    version = re.search(r"^PresentMon (2\.\d+\.\d+)", usage)
    required = {"--process_id", "--qpc_time", "--output_stdout", "--no_track_input",
                "--terminate_on_proc_exit",
                "--timed", "--terminate_after_timed", "--session_name",
                "--terminate_existing_session"}
    if not version or not required.issubset(usage.split()):
        raise RuntimeError("expected a supported PresentMon 2.x console executable")
    return version.group(1)


def _stop(process, exe: Path, name: str) -> None:
    """Stop only our randomized ETW session, keeping the writer alive to flush."""
    if process.poll() is not None:
        return
    try:
        for _ in range(2):
            # A cancellation can race initial ETW registration. Retry only our name.
            result = subprocess.run([str(exe), "--session_name", name,
                                     "--terminate_existing_session"],
                                    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                    stderr=subprocess.DEVNULL, timeout=3, creationflags=_flags())
            if result.returncode == 0 or process.poll() is not None:
                break
            time.sleep(0.2)
        process.wait(timeout=4)
    except (OSError, subprocess.TimeoutExpired):
        if process.poll() is None:
            process.terminate()
            process.wait(timeout=2)
        raise RuntimeError("frame recorder shutdown unverified, check the run's ETW session") from None


def _has_frame(path: Path) -> bool:
    if path.stat().st_size == 0:
        return False
    with path.open("rb") as f:
        chunk = f.read(16384)
    return chunk.decode(_encoding(chunk), errors="ignore").count("\n") >= 2


def run(ctx) -> dict:
    """Run until the coordinator stops. A separate timer bounds abandoned runs."""
    if sys.platform != "win32":
        raise RuntimeError("live PresentMon capture requires Windows")
    pid = ctx.options.get("pid")
    _require_int(pid, "pid")
    _require_int(ctx.qpc0, "qpc0", 0)
    _require_int(ctx.qpc_hz, "qpc_hz")
    exe = _executable(ctx.options)
    if exe is None:
        raise RuntimeError("provide a trusted PresentMon 2.x console executable")
    raw, dest = ctx.root / "frames.raw.csv", ctx.root / "frames.csv"
    if raw.exists() or dest.exists():
        raise FileExistsError("use an empty capture directory")
    startup = float(ctx.options.get("startup_timeout", 20))
    duration = float(ctx.options["duration"])
    if not (0 < startup <= 3600 and 0 < duration <= 86400):
        raise ValueError("invalid frame capture duration or startup timeout")
    if ctx.stop.is_set():
        raise RuntimeError("frame capture cancelled before startup")
    version = _help(exe)
    if ctx.stop.is_set():
        raise RuntimeError("frame capture cancelled during capability check")
    session = "tat-" + uuid.uuid4().hex
    limit = math.ceil(duration + 2 * startup + 5)
    args = [str(exe), "--process_id", str(pid), "--qpc_time", "--output_stdout",
            "--no_track_input", "--session_name", session, "--timed", str(limit),
            "--terminate_after_timed", "--terminate_on_proc_exit"]
    with raw.open("xb") as output, tempfile.TemporaryFile(dir=ctx.root) as stderr:
        proc = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=output,
                                stderr=stderr, creationflags=_flags())
        try:
            deadline = time.monotonic() + startup
            ready = False
            while proc.poll() is None:
                if ctx.stop.wait(0.05):
                    break
                if not ready:
                    if _has_frame(raw):
                        ctx.ready()
                        ready = True
                    elif time.monotonic() >= deadline:
                        raise RuntimeError("no frames before startup deadline, check PID and ETW access")
            else:
                raise RuntimeError(f"PresentMon exited early ({proc.returncode}), check ETW access")
        finally:
            try:
                _stop(proc, exe, session)
            except Exception:
                ctx.warn("check_frame_session_" + session)
                raise
        if proc.returncode != 0:
            raise RuntimeError(f"PresentMon exited with status {proc.returncode}")
        stderr.seek(0)
        data = stderr.read()
        messages = data.decode(_encoding(data), errors="replace").lower()
    result = normalize(raw, dest, pid=pid, qpc0=ctx.qpc0, qpc_hz=ctx.qpc_hz)
    if "lost" in messages or "overflowed" in messages:
        result["warnings"].append("frame_trace_loss")
    if "terminate_on_proc_exit" in messages:
        result["warnings"].append("frame_pid_exit_detection_limited")
    for warning in result["warnings"]:
        ctx.warn(warning)
    result["files"].insert(0, raw.name)
    result["presentmon_version"] = version
    return result
