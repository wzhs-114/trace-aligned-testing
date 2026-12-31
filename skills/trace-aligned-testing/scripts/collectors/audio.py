"""Read scoped Windows session levels. No PCM, mute changes, hotkeys or OBS control."""

from __future__ import annotations

from contextlib import contextmanager
import csv
import ctypes as ct
from importlib.util import find_spec
import math
import sys
import threading
import time

from core import providers
from . import process

FIELDS = ("t_us", "id", "role", "present", "active", "volume", "muted", "peak")
PROFILES = ("pid", "arknights", "endfield")


def doctor(options):
    profile = options.get("audio_profile", "pid")
    if profile not in PROFILES:
        return {"available": False, "detail": "Unsupported audio profile."}
    result = {"profile": profile, "available": False}
    if profile != "pid":
        verified = providers.status("audio_qa", options)
        if not verified["available"]:
            return dict(verified, profile=profile)
        result.update(version=verified["version"], source=verified["source"])
    if sys.platform != "win32":
        return dict(result, detail="Live audio meters require Windows. Export review is portable.")
    missing = [pkg for pkg in ("pycaw", "comtypes", "psutil") if not find_spec(pkg)]
    if missing:
        return dict(result, detail="Missing in this Python environment: " + ", ".join(missing) +
                    ". Run doctor and record with the same prepared interpreter, e.g. the audio QA venv.")
    target = process.doctor(options)
    if not target["available"]:
        return dict(result, detail=target["detail"])
    return dict(result, available=True, requires_pid=True,
                detail="Meter dependencies found. Session ownership and availability checked at capture.")


@contextmanager
def _apartment():
    ole = ct.WinDLL("ole32")
    ole.CoInitializeEx.argtypes = (ct.c_void_p, ct.c_ulong)
    ole.CoInitializeEx.restype = ct.c_long
    if ole.CoInitializeEx(None, 0) not in (0, 1):
        raise OSError("audio worker needs an MTA")
    missing = object()
    original = getattr(sys, "coinit_flags", missing)
    try:
        # Import comtypes in the worker's multithreaded apartment.
        sys.coinit_flags = 0
        yield
    finally:
        if original is missing:
            del sys.coinit_flags
        else:
            sys.coinit_flags = original
        ole.CoUninitialize()


def _single_owner(control, pid):
    # The high-level wrapper drops AUDCLNT_S_NO_SINGLE_PROCESS. Reject shared
    # sessions instead of attributing them to their initial process.
    reported = ct.c_ulong()
    get_pid = getattr(control, "_IAudioSessionControl2__com_GetProcessId", None)
    return bool(get_pid and get_pid(ct.byref(reported)) == 0 and reported.value == pid)


def _direct(pid, warn):
    from pycaw.api.endpointvolume import IAudioMeterInformation
    from pycaw.pycaw import AudioUtilities, IAudioSessionControl2
    from pycaw.utils import AudioSession

    devices = []
    refresh = 0

    def scan():
        nonlocal devices, refresh
        if not devices or time.monotonic() >= refresh:
            devices = AudioUtilities.GetAllDevices(data_flow=0, device_state=1)
            refresh = time.monotonic() + 5
        matches = []
        for device in devices:
            try:
                enum = device.AudioSessionManager.GetSessionEnumerator()
                for i in range(enum.GetCount()):
                    control = enum.GetSession(i).QueryInterface(IAudioSessionControl2)
                    audio = AudioSession(control)
                    if audio.ProcessId != pid or audio.State == 2:
                        continue
                    if not _single_owner(control, pid):
                        warn("audio_owner_unverified")
                        continue
                    try:
                        meter = control.QueryInterface(IAudioMeterInformation)
                    except Exception:
                        meter = None
                    matches.append(((device.id, audio.InstanceIdentifier), "target",
                                    audio.State == 1, audio.SimpleAudioVolume, meter))
            except Exception:
                refresh = 0
                warn("audio_endpoint_scan_incomplete")
        return matches
    return scan


def _profiled(pid, profile, options, warn):
    api = providers.load("audio_qa", options).audio_link
    backend = api.WindowsBackend(profile=profile, metering=True)

    def scan():
        sessions = backend.scan()
        if backend.last_errors:
            warn("audio_endpoint_scan_incomplete")
        selected = backend.roles.get(pid)
        if not selected or selected[2] != "game":
            raise RuntimeError("audio profile requires the corresponding main game PID")
        # Match the selected game instance, never another copy of the same game.
        return [((s.key, s.created), s.role, s.active, s.control, s.meter)
                for s in sessions if s.profile == profile and s.group == selected[:2]
                and s.role in ("game", "web")]
    return scan


def _value(call, *, peak=False):
    value = float(call())
    if not math.isfinite(value) or value < 0 or (not peak and value > 1):
        raise ValueError("invalid normalized audio meter")
    return value


def _read(volume, meter, warn):
    try:
        level = _value(volume.GetMasterVolume)
        muted = int(bool(volume.GetMute()))
    except Exception:
        level = muted = None
        warn("audio_mixer_unavailable")
    try:
        peak = _value(meter.GetPeakValue, peak=True)
        if peak > 1:
            warn("audio_peak_above_one")
    except Exception:
        peak = None
        warn("audio_peak_unavailable")
    return level, muted, peak


class _Inventory:
    """Enumerate away from the meter loop, in the same COM MTA. Never reuse stale readings."""

    def __init__(self, ctx, pid, profile):
        self.ctx, self.pid, self.profile = ctx, pid, profile
        self.stop = threading.Event()
        self.ready = threading.Event()
        self.thread = threading.Thread(target=self._run, name="audio-inventory", daemon=True)
        self.latest = None
        self.error = False

    def _run(self):
        try:
            with _apartment():
                scan = (_direct(self.pid, self.ctx.warn) if self.profile == "pid" else
                        _profiled(self.pid, self.profile, self.ctx.options, self.ctx.warn))
                try:
                    while not self.stop.is_set() and not self.ctx.stop.is_set():
                        observed = time.monotonic()
                        sessions = scan()
                        self.latest = (observed, sessions)
                        self.ready.set()
                        self.stop.wait(0.4)
                finally:
                    del scan
        except Exception:
            self.error = True
            self.ready.set()

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *_):
        self.stop.set()
        self.thread.join(timeout=3)
        if self.thread.is_alive():
            self.ctx.warn("audio_inventory_cleanup_timeout")
            raise RuntimeError("audio inventory did not stop")
        self.latest = None

    def get(self):
        while not self.ready.wait(0.02):
            if self.ctx.stop.is_set():
                return []
        if self.error or self.latest is None:
            self.ctx.warn("audio_inventory_failed")
            raise RuntimeError("audio inventory failed. Check PID, profile and dependencies")
        observed, sessions = self.latest
        if time.monotonic() - observed > 2:
            self.ctx.warn("audio_inventory_stale")
            raise RuntimeError("audio inventory expired")
        return sessions


def _sample(ctx, check, inventory):
    path = ctx.root / "audio.csv"
    interval_us = round(ctx.options.get("audio_interval", 0.025) * 1_000_000)
    profile = ctx.options.get("audio_profile", "pid")
    ids, previous = {}, {}
    samples = missing = changes = 0
    last = None
    flush_at = 0
    with path.open("x", encoding="utf-8", newline="") as dest:
        writer = csv.writer(dest)
        writer.writerow(FIELDS)
        dest.flush()
        while not ctx.stop.is_set():
            check()
            sessions = inventory()
            start = ctx.elapsed_us()
            if ctx.stop.is_set():
                break
            observed = {}
            for key, role, active, volume, meter in sessions:
                if key in observed or role not in ("target", "game", "web"):
                    raise ValueError("ambiguous audio session identity")
                values = _read(volume, meter, ctx.warn)
                observed[key] = (role, active, *values)
            check()
            tick = ctx.elapsed_us()
            if ctx.stop.is_set():
                break
            if last is not None and tick - last > max(100_000, interval_us * 3):
                ctx.warn("audio_sampling_gap")
            last = tick
            for key, role in previous.items():
                if key not in observed:
                    changes += 1
                    writer.writerow((tick, ids[key], role, 0, "", "", "", ""))
                    ctx.warn("audio_session_disappeared")
            previous = {}
            for key, (role, active, level, muted, peak) in observed.items():
                idx = ids.setdefault(key, len(ids) + 1)
                previous[key] = role
                writer.writerow((tick, idx, role, 1, int(active), level, muted, peak))
                if peak is None:
                    missing += 1
                else:
                    samples += 1
            if tick >= flush_at or (samples and not ctx.started.is_set()):
                dest.flush()
                flush_at = tick + 400_000
            if samples and not ctx.started.is_set():
                ctx.ready()
            ctx.stop.wait(max(0, start + interval_us - ctx.elapsed_us()) / 1_000_000)
    if not samples:
        ctx.warn("audio_no_valid_meter")
    return {"files": [path.name], "samples": samples, "profile": profile,
            "missing": missing, "sessions": len(ids), "removals": changes}


def run(ctx):
    if ctx.options.get("allow_audio") is not True:
        raise PermissionError("audio level observation requires --allow-audio")
    if ctx.stop.is_set():
        raise RuntimeError("audio observation cancelled")
    pid = ctx.options["pid"]
    profile = ctx.options.get("audio_profile", "pid")
    target = process._Target(pid)
    try:
        with _apartment(), _Inventory(ctx, pid, profile) as inventory:
            return _sample(ctx, target.check, inventory.get)
    finally:
        target.close()
