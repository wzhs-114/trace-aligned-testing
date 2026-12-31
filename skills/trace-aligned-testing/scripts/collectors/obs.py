"""Opt-in, single-segment OBS WebSocket 5 recording over IPv4 loopback."""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import math
import os
import re
import socket
import struct
import time
from contextlib import contextmanager
from importlib import metadata

from anchors import AnchorLog, SegmentEnded

_START_SECONDS = 8.0
_RPC_SECONDS = 2.0
_FINISH_SECONDS = 6.0
_EVENTS = (1 << 2) | (1 << 6)  # Scenes and Outputs
_REQUIRED = {"GetRecordStatus", "GetCurrentProgramScene", "StartRecord", "StopRecord"}


class ObsError(RuntimeError):
    """Only locally generated descriptions may reach the session summary."""

    def __init__(self, message, code="obs_protocol_error"):
        super().__init__(message)
        self.code = code


def _connector():
    try:
        if int(metadata.version("websockets").split(".", 1)[0]) >= 15:
            from websockets.sync.client import connect
            return connect
    except (ImportError, metadata.PackageNotFoundError, ValueError):
        pass
    raise ObsError("OBS requires the optional websockets>=15 package")


def doctor(options: dict) -> dict:
    """Inspect the client only. Do not discover ports, credentials or scenes."""
    try:
        _connector()
    except ObsError as exc:
        return {"available": False, "detail": str(exc)}
    return {"available": True, "detail": "OBS client installed. Server and recording not checked."}


def _remaining(deadline: float) -> float:
    left = deadline - time.monotonic()
    if left <= 0:
        raise ObsError("OBS request timed out", "obs_timeout")
    return left


@contextmanager
def _connection(port: int, deadline: float):
    connect = _connector()
    # A pre-connected socket prevents redirects from moving the handshake off-host.
    address = ("127.0.0.1", port)
    wire_log = logging.Logger("private_obs_wire")
    wire_log.disabled = True
    with socket.create_connection(address, timeout=min(2, _remaining(deadline))) as sock:
        # Sync websockets exposes a receive deadline but uses blocking sendall.
        # Windows accepts milliseconds, POSIX expects a struct timeval.
        send_limit = 1000 if os.name == "nt" else struct.pack("@ll", 1, 0)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_SNDTIMEO, send_limit)
        sock.settimeout(None)
        with connect(f"ws://127.0.0.1:{port}", sock=sock, proxy=None, logger=wire_log,
                     open_timeout=min(2, _remaining(deadline)), close_timeout=0.5,
                     compression=None, max_size=1 << 20) as ws:
            yield ws


def _receive(ws, deadline):
    packet = json.loads(ws.recv(timeout=_remaining(deadline)))
    if not isinstance(packet, dict) or not isinstance(packet.get("d"), dict):
        raise ObsError("Invalid OBS packet")
    return packet.get("op"), packet["d"]


def _hash64(value):
    return base64.b64encode(hashlib.sha256(value.encode("utf-8")).digest()).decode("ascii")


def _identify(ws, deadline, ctx, expected_scene):
    op, hello = _receive(ws, deadline)
    if op != 0 or hello.get("rpcVersion", 0) < 1:
        raise ObsError("Expected an OBS WebSocket v5 greeting")
    identity = {"rpcVersion": 1, "eventSubscriptions": _EVENTS}
    if "authentication" in hello:
        auth = hello["authentication"]
        if not isinstance(auth, dict) or not all(
            isinstance(auth.get(k), str) and auth[k] for k in ("salt", "challenge")
        ):
            raise ObsError("Malformed OBS authentication challenge")
        password = os.environ.get("OBS_WEBSOCKET_PASSWORD")
        if not password:
            raise ObsError("Set OBS_WEBSOCKET_PASSWORD in the local environment",
                           "obs_password_required")
        secret = _hash64(password + auth["salt"])
        identity["authentication"] = _hash64(secret + auth["challenge"])
    else:
        if not expected_scene:
            raise ObsError("An unauthenticated OBS server requires an explicit program scene",
                           "obs_scene_required")
        ctx.warn("obs_unauthenticated_loopback")
    ws.send(json.dumps({"op": 1, "d": identity}))
    op, ack = _receive(ws, deadline)
    if op != 2 or ack.get("negotiatedRpcVersion") != 1:
        raise ObsError("OBS did not accept the RPC handshake", "obs_handshake_failed")


class _Recorder:
    """A start acknowledgement plus a single start event establish ownership."""

    def __init__(self, ws):
        self.ws = ws
        self.sequence = 0
        self.requested = self.accepted = self.started = self.starting = False
        self.lost = self.boundary = self.stopping = self.stopped = False
        self.last_ms = None
        self.initial_output = None
        self.output = None

    def _event(self, message):
        kind = message.get("eventType")
        if kind in ("RecordFileChanged", "CurrentProgramSceneChanged"):
            self.boundary = True
        if kind != "RecordStateChanged":
            return
        state = message["eventData"]["outputState"]
        if not self.requested:
            self.lost = True
        elif state == "OBS_WEBSOCKET_OUTPUT_STARTING" and not (self.starting or self.started):
            self.starting = True
        elif state == "OBS_WEBSOCKET_OUTPUT_STARTED" and not self.started:
            self.started = True
            self.initial_output = message["eventData"].get("outputPath")
        elif state in ("OBS_WEBSOCKET_OUTPUT_PAUSED", "OBS_WEBSOCKET_OUTPUT_RESUMED"):
            self.boundary = True
        elif self.stopping and state in ("OBS_WEBSOCKET_OUTPUT_STOPPING", "OBS_WEBSOCKET_OUTPUT_STOPPED"):
            return
        else:
            # Another start, manual stop, reconnect, or unknown transition.
            self.lost = True

    def call(self, name, deadline):
        self.sequence += 1
        request = {"requestType": name, "requestId": str(self.sequence)}
        try:
            _remaining(deadline)
            self.ws.send(json.dumps({"op": 6, "d": request}))
            while True:
                op, msg = _receive(self.ws, deadline)
                if op == 5:
                    self._event(msg)
                    continue
                if op != 7 or any(msg.get(k) != v for k, v in request.items()):
                    raise ObsError("Mismatched OBS reply")
                if msg["requestStatus"].get("result") is not True:
                    raise ObsError(f"OBS rejected {name}")
                return msg.get("responseData", {})
        except Exception:
            self.lost = True
            raise

    def start(self, expected_scene, stop, deadline):
        info = self.call("GetVersion", deadline)
        version = re.match(r"^5\.(\d+)\.", info.get("obsWebSocketVersion", ""))
        if not version or int(version[1]) < 5 or not _REQUIRED.issubset(info["availableRequests"]):
            raise ObsError("Need obs-websocket 5.5+ with file change events and recording RPCs",
                           "obs_unsupported_server")
        data = self.call("GetCurrentProgramScene", deadline)
        scene = data.get("sceneName") or data.get("currentProgramSceneName")
        if not scene or (expected_scene is not None and scene != expected_scene):
            raise ObsError("Check the OBS program scene before recording", "obs_scene_mismatch")
        if self.call("GetRecordStatus", deadline).get("outputActive") is not False:
            raise ObsError("Existing or uncertain recording state. Left OBS untouched", "obs_busy")
        if self.lost or self.boundary or stop.is_set():
            raise ObsError("Cancelled or OBS changed during preflight")
        self.requested = True
        self.call("StartRecord", deadline)
        self.accepted = True

    def status(self, deadline, *, final=False):
        state = self.call("GetRecordStatus", deadline)
        active = state.get("outputActive")
        if active is False and self.last_ms is None and not self.lost and not final:
            return None  # OBS may acknowledge before the encoder is ready.
        ms = state.get("outputDuration")
        if (active is not True or type(ms) is not int or ms < (self.last_ms or 0)):
            self.lost = True
        if self.lost:
            raise ObsError("OBS recording identity lost. Check the recorder manually",
                           "obs_identity_lost")
        self.last_ms = ms
        if state.get("outputPaused") is not False:
            self.boundary = True
        if self.boundary and not final:
            raise ObsError("OBS paused, changed scene or split the recording. Keep segments separate")
        return state

    def finish(self):
        if not self.accepted or self.lost:
            return
        deadline = time.monotonic() + _FINISH_SECONDS
        self.status(min(deadline, time.monotonic() + _RPC_SECONDS), final=True)
        if not self.started:
            raise ObsError("OBS start event missing. Check the recorder manually")
        self.stopping = True
        reply = self.call("StopRecord", deadline)
        self.stopped = True
        self.output = reply.get("outputPath")
        if not isinstance(self.output, str) or not self.output:
            self.output = None
            raise ObsError("OBS did not confirm a recording file", "obs_output_unknown")
        if self.initial_output and self.output != self.initial_output:
            self.boundary = True
        if self.boundary or self.lost:
            raise ObsError("OBS segment changed during capture. Verify the original files")


def _sample(ctx, rec, probes, start_deadline, interval, duration, report):
    # Do not pass an inactive startup response to AnchorLog, which intentionally
    # seals on the first invalid observation.
    while not ctx.stop.is_set():
        if rec.status(start_deadline) is not None and rec.started:
            break
        ctx.stop.wait(min(0.05, _remaining(start_deadline)))
    else:
        raise ObsError("Capture cancelled before OBS became ready")
    hard_end = None
    first_positive = None
    last_advance = time.monotonic()
    previous = 0
    while True:
        deadline = time.monotonic() + _RPC_SECONDS
        if hard_end is None:
            deadline = min(deadline, start_deadline)
        ms = probes.poll(lambda: rec.status(deadline))
        if ms > 0:
            report["samples"] += 1
            if ms > previous:
                last_advance, previous = time.monotonic(), ms
            if hard_end is None:
                first_positive = ms
                hard_end = time.monotonic() + duration + 2
                ctx.ready()
        if ctx.stop.is_set():
            if hard_end is None:
                raise ObsError("Capture ended without a positive OBS clock")
            if ms == first_positive:
                raise ObsError("Insufficient progress on the recording clock", "obs_stalled")
            return
        if hard_end is None:
            ctx.stop.wait(min(0.05, _remaining(start_deadline)))
        else:
            if time.monotonic() - last_advance > max(2, interval * 3):
                raise ObsError("OBS duration stopped advancing", "obs_stalled")
            if time.monotonic() >= hard_end:
                raise ObsError("Coordinator did not signal the end of capture")
            # One last probe after stop covers the tail of short runs.
            ctx.stop.wait(min(interval, _remaining(hard_end)))


def run(ctx) -> dict:
    """Start exactly one authorized recording. Never reconnect or issue ToggleRecord."""
    opts = ctx.options
    if opts.get("allow_obs") is not True:
        raise ObsError("Starting OBS recording requires --allow-obs")
    port = opts.get("obs_port", 4455)
    scene = opts.get("obs_scene")
    interval = opts.get("obs_interval", 0.5)
    duration = opts["duration"]
    if type(port) is not int or not 1 <= port <= 65535:
        raise ObsError("Invalid OBS port")
    if scene is not None and (not isinstance(scene, str) or not scene.strip()):
        raise ObsError("Invalid OBS scene")
    if not all(type(v) in (float, int) and math.isfinite(v) and v > 0 for v in (duration, interval)):
        raise ObsError("Invalid OBS sampling interval or duration")
    if ctx.stop.is_set():
        raise ObsError("Capture already cancelled")
    report = {"files": ["clock.csv", "obs.json"], "samples": 0}
    deadline = time.monotonic() + _START_SECONDS
    with (ctx.root / "clock.csv").open("x", encoding="utf-8", newline="") as stream, \
            (ctx.root / "obs.json").open("x", encoding="utf-8") as sidecar:
        probes = AnchorLog(stream, ctx.origin_ns)
        rec = None
        completed = False
        try:
            with _connection(port, deadline) as ws:
                _identify(ws, deadline, ctx, scene)
                rec = _Recorder(ws)
                try:
                    rec.start(scene, ctx.stop, deadline)
                    _sample(ctx, rec, probes, deadline, interval, duration, report)
                finally:
                    probes.seal()
                    rec.finish()
                completed = True
        except ObsError as exc:
            ctx.warn(exc.code)
            raise
        except SegmentEnded:
            ctx.warn("obs_segment_boundary")
            raise
        except TimeoutError:
            ctx.warn("obs_timeout")
            raise ObsError("OBS did not respond in time") from None
        except Exception:
            # Keep server-provided errors, filenames, and wire data out of summaries.
            ctx.warn("obs_communication_or_capture_error")
            raise ObsError("Local OBS communication or capture failed. Check the recorder") from None
        finally:
            if rec and rec.requested and not rec.stopped:
                ctx.warn("obs_check_recorder")
            if rec and rec.boundary:
                ctx.warn("obs_segment_boundary")
            json.dump({"complete": completed, "samples": report["samples"],
                       "stop_confirmed": bool(rec and rec.stopped),
                       "output_path": rec.output if rec else None,
                       "last_status_ms": rec.last_ms if rec else None,
                       "media_verified": False}, sidecar, indent=2)
    return report
