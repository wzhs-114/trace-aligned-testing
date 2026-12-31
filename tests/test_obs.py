"""Local protocol tests. All peers use a temporary loopback port and fake media."""

import csv
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest import mock

SCRIPTS, = (Path(__file__).resolve().parents[1] / "skills").glob("*/scripts")
sys.path.insert(0, str(SCRIPTS))
from collectors import obs  # noqa: E402


class Context:
    def __init__(self, root, **options):
        self.root = root
        self.options = {"allow_obs": True, "duration": 0.1, "obs_interval": 0.01, **options}
        self.origin_ns = time.monotonic_ns()
        self.stop = threading.Event()
        self.calls = 0
        self.warnings = []

    def ready(self):
        self.calls += 1

    def warn(self, code):
        self.warnings.append(code)


class Guards(unittest.TestCase):
    def test_doctor_never_connects_and_explains_optional_dependency(self):
        with mock.patch.object(obs.socket, "create_connection") as connect:
            with mock.patch.object(obs.metadata, "version", return_value="14.2"):
                self.assertFalse(obs.doctor({})["available"])
            obs.doctor({})
            connect.assert_not_called()

    def test_reject_before_network_or_writes(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(obs, "_connection") as connect:
            for options in ({"allow_obs": False}, {"allow_obs": 1}, {"obs_port": 0},
                            {"obs_port": "host:1"}, {"obs_scene": "  "}, {"duration": -1},
                            {"obs_interval": float("nan")}, {"obs_interval": 0}):
                with self.subTest(options=options), self.assertRaises(obs.ObsError):
                    obs.run(Context(Path(tmp), **options))
            ctx = Context(Path(tmp))
            ctx.stop.set()
            with self.assertRaises(obs.ObsError):
                obs.run(ctx)
            connect.assert_not_called()
            self.assertEqual(list(Path(tmp).iterdir()), [])

    def test_exclusive_output(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(obs, "_connection") as connect:
            path = Path(tmp) / "clock.csv"
            path.write_text("keep", encoding="utf-8")
            with self.assertRaises(FileExistsError):
                obs.run(Context(Path(tmp)))
            self.assertEqual(path.read_text(encoding="utf-8"), "keep")
            connect.assert_not_called()


class Peer:
    """A small OBS 5 RPC peer. No real recorder, credentials or external services."""

    def __init__(self, mode, ctx):
        self.mode = mode
        self.ctx = ctx
        self.requests = []
        self.active = mode == "busy"
        self.queries = 0
        self.identity = None
        self.connections = 0

    def serve(self, ws):
        from websockets.exceptions import ConnectionClosed
        self.connections += 1
        self.ws = ws
        try:
            self._dialogue()
        except ConnectionClosed:
            pass

    def send(self, op, **data):
        self.ws.send(json.dumps({"op": op, "d": data}))

    def event(self, state):
        data = {"outputState": "OBS_WEBSOCKET_OUTPUT_" + state}
        if self.mode == "new_path" and state == "STARTED":
            data["outputPath"] = "PRIVATE/different.mkv"
        self.send(5, eventType="RecordStateChanged", eventData=data)

    def _dialogue(self):
        hello = {"rpcVersion": 1}
        if self.mode != "open":
            hello["authentication"] = {"salt": "salt", "challenge": "challenge"}
        if self.mode == "invalid_auth":
            hello["authentication"] = None
        self.send(0, **hello)
        self.identity = json.loads(self.ws.recv(timeout=3))["d"]
        self.send(2, negotiatedRpcVersion=1)
        for line in self.ws:
            request = json.loads(line)["d"]
            name = request["requestType"]
            self.requests.append(name)
            result = {}
            if name == "GetVersion":
                version = "5.4.2" if self.mode == "legacy" else "5.5.2"
                result = {"obsWebSocketVersion": version, "availableRequests": sorted(obs._REQUIRED)}
            elif name == "GetCurrentProgramScene":
                result = {"sceneName": "Sample"}
            elif name == "GetRecordStatus":
                result = self.status()
                if result is None:
                    return
            elif name == "StartRecord":
                if self.mode == "denied":
                    self.send(7, **request, requestStatus={"result": False, "comment": "PRIVATE"})
                    continue
                self.active = True
                if self.mode != "no_start_event":
                    self.event("STARTING")
                    self.event("STARTED")
            elif name == "StopRecord":
                self.active = False
                self.event("STOPPING")
                self.event("STOPPED")
                result = {"outputPath": "PRIVATE/clip.mkv"} if self.mode != "missing_path" else {}
            self.send(7, **request, requestStatus={"result": True}, responseData=result)

    def status(self):
        if not self.active or self.mode == "busy":
            return {"outputActive": self.active}
        self.queries += 1
        i = self.queries
        ms = max(0, 10 * (i - 2))
        if i == 1 and self.mode == "delayed":
            return {"outputActive": False}
        if i == 4:
            if self.mode == "disconnect":
                self.ws.close()
                return None
            if self.mode == "timeout":
                self.ws.recv(timeout=2)
                return None
            if self.mode == "restart":
                self.event("STOPPED")
                self.event("STARTED")
            elif self.mode in ("STARTED", "STARTING", "RECONNECTING", "STOPPED", "PAUSED"):
                self.event(self.mode)
            elif self.mode in ("RecordFileChanged", "CurrentProgramSceneChanged"):
                self.send(5, eventType=self.mode, eventData={"newOutputPath": "PRIVATE"})
            elif self.mode == "regress":
                ms = 1
            elif self.mode == "stall":
                ms = 10
            elif self.mode == "inactive":
                return {"outputActive": False}
            elif self.mode == "wrong_reply":
                self.send(7, requestType="GetRecordStatus", requestId="different")
                return None
            if self.mode != "no_start_event":
                self.ctx.stop.set()
        if i == 5 and self.mode == "lost_at_finish":
            self.event("STOPPED")
            self.event("STARTED")
        return {"outputActive": True, "outputPaused": self.mode == "paused" and i == 4,
                "outputDuration": ms}


@contextmanager
def fixture(mode, password="fake-local-only", **options):
    from websockets.sync.server import serve
    with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(
            os.environ, {"OBS_WEBSOCKET_PASSWORD": password}):
        ctx = Context(Path(tmp), **options)
        peer = Peer(mode, ctx)
        with serve(peer.serve, "127.0.0.1", 0, open_timeout=2, close_timeout=0.5) as server:
            ctx.options["obs_port"] = server.socket.getsockname()[1]
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                yield ctx, peer
            finally:
                server.shutdown()
                thread.join(timeout=2)


@unittest.skipUnless(obs.doctor({})["available"], "optional websockets>=15 unavailable")
class Protocol(unittest.TestCase):
    def test_authenticated_round_trip_and_output_privacy(self):
        with fixture("delayed") as (ctx, peer):
            report = obs.run(ctx)
            self.assertEqual(ctx.calls, 1)
            self.assertEqual(peer.connections, 1)
            self.assertEqual(peer.requests.count("StartRecord"), 1)
            self.assertEqual(peer.requests.count("StopRecord"), 1)
            self.assertEqual(peer.identity["eventSubscriptions"], 68)
            self.assertEqual(peer.identity["authentication"],
                             "ytjVrLbx7Kml2lq9Vs1P8Wivq1PFuhUGfEzWfJ3VgWQ=")
            self.assertNotIn("PRIVATE", json.dumps(report))
            self.assertEqual(report["samples"], 2)
            with (ctx.root / "clock.csv").open(encoding="utf-8") as stream:
                rows = list(csv.DictReader(stream))
            self.assertEqual([int(row["obs_ms"]) for row in rows], [10, 20])
            self.assertGreater(int(rows[0]["mid_us"]), 0)
            data = json.loads((ctx.root / "obs.json").read_text(encoding="utf-8"))
            self.assertEqual(data["output_path"], "PRIVATE/clip.mkv")
            self.assertTrue(data["complete"])
            self.assertFalse(data["media_verified"])

    def test_open_server_requires_matching_explicit_scene_no_credentials_sent(self):
        with fixture("open", obs_scene="Sample") as (ctx, peer):
            obs.run(ctx)
            self.assertNotIn("authentication", peer.identity)
            self.assertIn("obs_unauthenticated_loopback", ctx.warnings)

    def test_preflight_refuses_existing_recording_or_unverified_target(self):
        for mode, extras in (("busy", {}), ("normal", {"obs_scene": "Not Sample"}),
                             ("open", {}), ("open", {"obs_scene": "wrong"}),
                             ("normal", {"password": ""}), ("legacy", {}),
                             ("invalid_auth", {"obs_scene": "Sample"})):
            with self.subTest(mode=mode), fixture(mode, **extras) as (ctx, peer):
                with self.assertRaises(obs.ObsError):
                    obs.run(ctx)
                self.assertNotIn("StartRecord", peer.requests)
                self.assertNotIn("StopRecord", peer.requests)
                self.assertFalse(ctx.calls)

    def test_denied_start_never_sends_stop_or_exposes_backend_errors(self):
        with fixture("denied") as (ctx, peer):
            with self.assertRaises(obs.ObsError) as raised:
                obs.run(ctx)
            self.assertNotIn("PRIVATE", str(raised.exception))
            self.assertNotIn("StopRecord", peer.requests)

    def test_response_timeout_prevents_an_unverified_stop(self):
        with fixture("timeout") as (ctx, peer), mock.patch.object(obs, "_RPC_SECONDS", 0.2):
            with self.assertRaises(obs.ObsError):
                obs.run(ctx)
            self.assertIn("obs_timeout", ctx.warnings)
            self.assertIn("obs_check_recorder", ctx.warnings)
            self.assertNotIn("StopRecord", peer.requests)

    def test_seal_on_boundary_preserve_prefix_and_close_only_owned_recording(self):
        for mode in ("RecordFileChanged", "CurrentProgramSceneChanged", "PAUSED", "paused",
                     "new_path"):
            with self.subTest(mode=mode), fixture(mode) as (ctx, peer):
                with self.assertRaises(obs.ObsError):
                    obs.run(ctx)
                self.assertIn("obs_segment_boundary", ctx.warnings)
                self.assertEqual(peer.requests.count("StopRecord"), 1)
                sidecar = json.loads((ctx.root / "obs.json").read_text(encoding="utf-8"))
                self.assertFalse(sidecar["complete"])
                self.assertEqual(sidecar["samples"], 2 if mode == "new_path" else 1)

    def test_no_reconnect_or_takeover_on_ambiguous_ownership(self):
        for mode in ("restart", "RECONNECTING", "STOPPED", "STARTING", "STARTED", "regress",
                     "inactive", "wrong_reply", "disconnect", "lost_at_finish"):
            with self.subTest(mode=mode), fixture(mode) as (ctx, peer):
                with self.assertRaises(obs.ObsError):
                    obs.run(ctx)
                self.assertEqual(peer.connections, 1)
                self.assertNotIn("StopRecord", peer.requests)
                self.assertIn("obs_check_recorder", ctx.warnings)
                self.assertTrue((ctx.root / "clock.csv").read_text(encoding="utf-8").strip())
                self.assertFalse(json.loads((ctx.root / "obs.json").read_text())["complete"])

    def test_unconfirmed_start_has_a_deadline(self):
        with fixture("no_start_event") as (ctx, peer), mock.patch.object(obs, "_START_SECONDS", 0.35):
            before = time.monotonic()
            with self.assertRaises(obs.ObsError):
                obs.run(ctx)
            self.assertLess(time.monotonic() - before, 2)
            self.assertNotIn("StopRecord", peer.requests)
            self.assertFalse(ctx.calls)

    def test_missing_output_or_nonadvancing_timer_is_not_success(self):
        for mode in ("missing_path", "stall"):
            with self.subTest(mode=mode), fixture(mode) as (ctx, peer):
                with self.assertRaises(obs.ObsError):
                    obs.run(ctx)
                self.assertEqual(peer.requests.count("StopRecord"), 1)
                self.assertFalse(json.loads((ctx.root / "obs.json").read_text())["complete"])

    def test_session_coordinator_records_usable_anchors_without_private_data(self):
        import align
        from core.session import record
        with fixture("normal", startup_timeout=5, interval=0.5) as (ctx, peer):
            dest = ctx.root / "run"
            manifest = record(dest, ["obs"], ctx.options)
            self.assertEqual(manifest["state"], "complete", manifest)
            self.assertNotIn("PRIVATE", json.dumps(manifest))
            clock = align.read_clock(dest / "clock.csv")
            self.assertGreaterEqual(clock.anchors, 2)
            self.assertLessEqual(clock.first_us, manifest["measurement"]["start_us"])
            self.assertEqual(peer.requests.count("StopRecord"), 1)


if __name__ == "__main__":
    unittest.main()
