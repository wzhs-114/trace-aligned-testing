"""Coordinate independent collectors. An observation run owns exactly one directory."""

from __future__ import annotations

import importlib
import json
import math
from pathlib import Path
import threading
import time
from typing import Callable
import uuid

from .clock import Point, anchor

COLLECTORS = ("process", "frames", "hardware", "usb", "gamepad", "haptics", "audio", "usbtrace", "wpr", "obs")
PERMISSIONS = {"obs": "allow_obs", "gamepad": "allow_gamepad", "wpr": "allow_system_trace",
               "usbtrace": "allow_system_trace", "haptics": "allow_haptics", "audio": "allow_audio"}


def load(name):
    if name not in COLLECTORS:
        raise ValueError(f"unknown collector {name!r}")
    return importlib.import_module("collectors." + name)


def inspect(names, options, loader=load):
    result = {}
    for name in names:
        try:
            result[name] = loader(name).doctor(options)
        except Exception as exc:
            result[name] = {"available": False, "detail": type(exc).__name__ + " during probe"}
    return result


def check_options(names, options):
    if not names or len(names) != len(set(names)):
        raise ValueError("select one or more collectors without duplicates")
    if any(n not in COLLECTORS for n in names):
        raise ValueError("unknown collector, run doctor for the supported list")
    for name in names:
        flag = PERMISSIONS.get(name)
        if flag and options.get(flag) is not True:
            raise ValueError(f"{name} needs explicit --{flag.replace('_', '-')}")
    if {"process", "frames", "audio"}.intersection(names):
        pid = options.get("pid")
        if type(pid) is not int or not 0 < pid < 2**32:
            raise ValueError("choose one positive target --pid")
    if "audio" in names:
        if options.get("audio_profile", "pid") not in ("pid", "arknights", "endfield"):
            raise ValueError("invalid audio profile")
        if not 0.005 <= options.get("audio_interval", 0.025) <= 1:
            raise ValueError("--audio-interval must be between 0.005 and 1 second")
    if "haptics" in names and options.get("usb_id") and "gamepad" not in names:
        raise ValueError("the haptic endpoint cannot be selected by --usb-id. Select gamepad for a paired scan")
    for key in ("duration", "interval", "startup_timeout", "obs_interval"):
        value = options[key]
        if not math.isfinite(value) or not 0 < value < threading.TIMEOUT_MAX:
            raise ValueError(f"{key} must be a positive, finite time in seconds")
    if "obs" in names and not 0 < options["obs_port"] < 65536:
        raise ValueError("invalid OBS port")
    if "frames" in names and (options["duration"] > 86400 or options["startup_timeout"] > 3600):
        raise ValueError("PresentMon expects up to 86400 s of capture and 3600 s startup")
    if "usbtrace" in names and (options["duration"] > 300 or options["startup_timeout"] > 120):
        raise ValueError("USB ETW expects up to 300 s of capture and 120 s startup")
    if "usbtrace" in names and options.get("usb_id"):
        raise ValueError("USB ETW covers the system. Use usb without usbtrace to filter a device.")


def write_new(file: Path, data: dict):
    with file.open("x", encoding="utf-8", newline="\n") as handle:
        json.dump(data, handle, indent=2, allow_nan=False, ensure_ascii=False)
        handle.write("\n")


def save_state(root, data):
    # Only the main thread writes manifests in this new directory. Interrupted
    # writes leave the preceding valid snapshot and a recognizable .part file.
    tmp = root / f"session-{uuid.uuid4().hex}.json.part"
    write_new(tmp, data)
    tmp.replace(root / "session.json")


class Context:
    """Minimal adapter contract. Never hand a worker a different clock origin."""

    def __init__(self, root: Path, options: dict, start: Point, cancel: threading.Event):
        self.root = root
        self.options = options.copy()
        self.origin_ns = start.origin_ns
        self.utc_ns = start.utc_ns
        self.qpc0, self.qpc_hz = start.qpc0, start.qpc_hz
        self.elapsed_us = start.elapsed_us
        self.stop = cancel
        self.started = threading.Event()
        self.ready_us = None
        self.warnings = []

    def ready(self):
        if not self.started.is_set():
            self.ready_us = self.elapsed_us()
            self.started.set()

    def warn(self, code):
        if code not in self.warnings:
            self.warnings.append(code)


class Worker:
    def __init__(self, name, adapter, ctx, keep_watching=None):
        self.name, self.adapter, self.ctx = name, adapter, ctx
        self.keep_watching = keep_watching
        self.details = {}
        self.error = None
        self.failed_us = None
        self.thread = threading.Thread(target=self._run, name="capture-" + name, daemon=True)

    def _run(self):
        try:
            result = self.adapter.run(self.ctx)
            if not self.ctx.stop.is_set() or not self.ctx.started.is_set():
                raise RuntimeError("collector exited before the end of its measurement")
            if (not isinstance(result, dict) or type(result.get("samples")) is not int
                    or result["samples"] <= 0):
                self.ctx.warn("no_valid_samples")
                raise RuntimeError("no usable samples")
            self.details = result
        except BaseException as exc:
            # Record only the type on disk. A vendor error may contain private fields.
            self.error = exc
            self.failed_us = self.ctx.elapsed_us()
            if (self.keep_watching is not None and self.keep_watching.is_set()
                    and not self.ctx.stop.is_set()):
                # The removal or later reconnection can itself be the evidence.
                # Never reopen the device or stitch the next stream onto this one.
                self.ctx.warn(self.name + "_stopped_watch_continues")
            else:
                self.ctx.stop.set()

    def info(self, final=False):
        data = dict(self.details)
        data.update(ready_us=self.ctx.ready_us, warnings=list(self.ctx.warnings))
        if self.error:
            data.update(state="failed", error=type(self.error).__name__, failed_us=self.failed_us)
        elif final and self.thread.is_alive():
            data.update(state="unfinished", error="CleanupTimeout")
        elif final:
            data["state"] = "stopped"
        else:
            data["state"] = "ready" if self.ctx.started.is_set() else "starting"
        return data


def record(root: Path, names, options, *, loader=load, on_ready: Callable | None = None):
    """Preflight before creating files. Return a manifest, even on partial capture."""
    check_options(names, options)
    options = dict(options, collect=tuple(names))
    adapters = {n: loader(n) for n in names}
    probes = inspect(names, options, adapters.__getitem__)
    missing = [f"{n}: {s['detail']}" for n, s in probes.items() if not s["available"]]
    if missing:
        raise ValueError("Unavailable. " + " / ".join(missing))
    # Pin the winning monitor before any worker starts. A live run must
    # never splice readings from two applications into one sensor series.
    monitor = probes.get("hardware", {}).get("source")
    if monitor:
        options["hardware_source"] = monitor
    if "gamepad" in probes and not options.get("usb_id"):
        # Scope only the connection watcher and input reader. ETW is system-wide.
        options = dict(options, paired_usb_id=probes["gamepad"].get("usb_id"))
    root = root.resolve()
    root.mkdir(parents=True, exist_ok=False)
    start = anchor()
    manifest = {
        "schema": 1, "state": "starting", "clock": start.fields(), "requested": list(names),
        "duration_s": options["duration"], "measurement": {}, "warnings": [],
        "sampling": {k: options[k] for k in ("interval", "gpu", "obs_interval", "audio_interval", "audio_profile")
                     if k in options and (not k.startswith("audio_") or "audio" in names)},
        "selection": {k: options[k] for k in ("frame_ms", "before", "after", "cpu_at_least", "audio_threshold")
                      if k in options},
    }
    if monitor:
        manifest["sampling"]["hardware_source"] = monitor
        if options.get("hardware_require"):
            manifest["sampling"]["hardware_require"] = sorted(set(options["hardware_require"]))
        if probes["hardware"].get("fallback"):
            manifest["warnings"].append("hardware_fallback_afterburner")
    if {"process", "frames", "audio"}.intersection(names):
        manifest["target_pid"] = options["pid"]
    if "usbtrace" in names:
        manifest["warnings"].append("systemwide_usb_headers")
    save_state(root, manifest)
    cancel = threading.Event()
    measuring = threading.Event()
    workers = {}
    error = None
    ready = False
    try:
        # Don't start an owned recording until the requested samplers are healthy.
        for phase in ([n for n in names if n != "obs"], [n for n in names if n == "obs"]):
            if not phase:
                continue
            deadline = time.monotonic() + options["startup_timeout"]
            for name in phase:
                if cancel.is_set():
                    break
                ctx = Context(root, options, start, cancel)
                if name in {"gamepad", "usb"} and options.get("paired_usb_id"):
                    ctx.options["usb_id"] = options["paired_usb_id"]
                observe_disconnect = name in {"gamepad", "haptics"} and {"usb", "usbtrace"}.intersection(names)
                worker = Worker(name, adapters[name], ctx, measuring if observe_disconnect else None)
                worker.thread.start()
                workers[name] = worker
            while not cancel.is_set() and not all(workers[n].ctx.started.is_set() for n in phase):
                if time.monotonic() >= deadline:
                    manifest["not_ready"] = [n for n in phase if not workers[n].ctx.started.is_set()]
                    raise TimeoutError("startup timeout")
                cancel.wait(0.01)
            if cancel.is_set():
                break
            manifest["collectors"] = {n: w.info() for n, w in workers.items()}
            save_state(root, manifest)
        if not cancel.is_set():
            manifest["state"] = "measuring"
            save_state(root, manifest)
            if not cancel.is_set():
                if on_ready:
                    on_ready()
                manifest["measurement"]["start_us"] = start.elapsed_us()
                measuring.set()
                ready = True
                deadline = time.monotonic() + options["duration"]
                save_state(root, manifest)
                if cancel.wait(max(0, deadline - time.monotonic())):
                    error = "early_stop"
    except KeyboardInterrupt:
        error = "interrupted"
    except Exception as exc:
        error = type(exc).__name__
    finally:
        measuring.clear()
        if "start_us" in manifest["measurement"]:
            manifest["measurement"]["end_us"] = start.elapsed_us()
        cancel.set()
        # Adapters have their own I/O timeouts. Join concurrently stopping workers
        # against one budget, including finalization of a potentially large ETL.
        until = time.monotonic() + (115 if {"wpr", "usbtrace"}.intersection(workers) else 30)
        for worker in workers.values():
            worker.thread.join(max(0, until - time.monotonic()))
        manifest["collectors"] = {n: w.info(True) for n, w in workers.items()}
        try:
            end = manifest["end_clock"] = start.compare(anchor())
            if abs(end["wall_residual_us"]) > 100_000:
                manifest["warnings"].append("wall_clock_shift")
            if abs(end.get("qpc_residual_us", 0)) > 1000:
                manifest["warnings"].append("qpc_clock_shift")
        except (OSError, ValueError):
            manifest["warnings"].append("end_clock_unavailable")
            error = error or "end_clock_unavailable"
        if error:
            manifest["error"] = error
        ok = ready and not error and all(w["state"] == "stopped" for w in manifest["collectors"].values())
        manifest["state"] = "complete" if ok else "partial"
        save_state(root, manifest)
    return manifest
