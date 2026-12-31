"""Run orchestration tests without a recorder, a driver, or a real user process."""

from __future__ import annotations

import io
import json
import sys
import tempfile
import threading
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

SCRIPTS, = (Path(__file__).resolve().parents[1] / "skills").glob("*/scripts")
sys.path.insert(0, str(SCRIPTS))
import capture
from core import session
from core.clock import Point, anchor


def options(**kw):
    return dict({"duration": .03, "interval": .01, "startup_timeout": .5, "obs_interval": .1,
                 "obs_port": 4455, "pid": 42, "allow_obs": True}, **kw)


def successful(ctx):
    ctx.ready()
    ctx.stop.wait(3)
    return {"files": [], "samples": 1}


def fixture(run=successful, available=True):
    return SimpleNamespace(run=run, doctor=lambda opts: {"available": available, "detail": "test"})


class TestSession(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dest = Path(tmp.name) / "run"

    def test_no_import_or_file_if_permission_or_pid_missing(self):
        def fail(name):
            self.fail(f"imported {name}")

        for name, opts in [("process", options(pid=None)), ("frames", options(pid=0)),
                           ("wpr", options()), ("obs", options(allow_obs=False)),
                           ("usbtrace", options()), ("gamepad", options()),
                           ("process", options(duration=float("inf")))]:
            with self.subTest(name=name), self.assertRaises(ValueError):
                session.record(self.dest, [name], opts, loader=fail)
            self.assertFalse(self.dest.exists())

    def test_preflight_failure_does_not_start_other_sources(self):
        adapters = {"process": fixture(lambda ctx: self.fail("started sampler")),
                    "hardware": fixture(available=False)}
        with self.assertRaisesRegex(ValueError, "hardware"):
            session.record(self.dest, list(adapters), options(), loader=adapters.__getitem__)
        self.assertFalse(self.dest.exists())

    def test_selected_import_only_and_no_overwrite(self):
        called = []

        def load(name):
            called.append(name)
            return fixture()

        m = session.record(self.dest, ["process"], options(), loader=load)
        self.assertEqual(called, ["process"])
        self.assertEqual(json.loads((self.dest / "session.json").read_text(encoding="utf-8")), m)
        old = (self.dest / "session.json").read_bytes()
        with self.assertRaises(FileExistsError):
            session.record(self.dest, ["process"], options(), loader=load)
        self.assertEqual((self.dest / "session.json").read_bytes(), old)

    def test_shared_clock_and_obs_starts_last(self):
        order = []
        origins = set()

        def run(ctx, name):
            origins.add((ctx.qpc0, ctx.origin_ns, ctx.utc_ns))
            if name == "process":
                time.sleep(.02)
            order.append(name)
            return successful(ctx)

        modules = {n: fixture(lambda c, n=n: run(c, n)) for n in ("obs", "process")}
        m = session.record(self.dest, ["obs", "process"], options(), loader=modules.__getitem__,
                           on_ready=lambda: order.append("measure"))
        self.assertEqual(order, ["process", "obs", "measure"])
        self.assertEqual(len(origins), 1)
        self.assertEqual(m["state"], "complete")
        self.assertGreaterEqual(m["measurement"]["start_us"], m["collectors"]["obs"]["ready_us"])
        self.assertGreaterEqual(m["measurement"]["end_us"] - m["measurement"]["start_us"], 29000)

    def test_preflight_pass_but_start_failure_keeps_prefix_and_redacts(self):
        def fails(ctx):
            (ctx.root / "diagnostic").write_bytes(b"prefix")
            ctx.warn("missing_device")
            raise RuntimeError("PRIVATE-DETAIL")

        modules = {"obs": fixture(lambda _: self.fail("started OBS")), "hardware": fixture(fails)}
        m = session.record(self.dest, list(modules), options(), loader=modules.__getitem__)
        self.assertNotIn("obs", m["collectors"])
        self.assertEqual(m["state"], "partial")
        self.assertEqual(m["collectors"]["hardware"]["warnings"], ["missing_device"])
        self.assertNotIn("PRIVATE", json.dumps(m))
        self.assertEqual((self.dest / "diagnostic").read_bytes(), b"prefix")

    def test_early_exit_or_no_rows_is_partial(self):
        def early(ctx):
            ctx.ready()
            return {"samples": 42}

        def no_rows(ctx):
            successful(ctx)
            return {"samples": 0}

        for i, run in enumerate([early, no_rows]):
            out = session.record(self.dest / str(i), ["usb"], options(), loader=lambda _: fixture(run))
            self.assertEqual(out["state"], "partial")

    def test_interrupt_stops_collector_and_preserves_partial_manifest(self):
        closed = threading.Event()

        def run(ctx):
            try:
                return successful(ctx)
            finally:
                closed.set()

        def interrupt():
            raise KeyboardInterrupt

        m = session.record(self.dest, ["usb"], options(), loader=lambda _: fixture(run), on_ready=interrupt)
        self.assertTrue(closed.is_set())
        self.assertEqual((m["state"], m["error"]), ("partial", "interrupted"))

    def test_start_timeout_cancels_workers(self):
        def slow(ctx):
            ctx.stop.wait(2)
            return {"samples": 1}

        m = session.record(self.dest, ["process"], options(startup_timeout=.025), loader=lambda _: fixture(slow))
        self.assertEqual(m["not_ready"], ["process"])
        self.assertEqual(m["error"], "TimeoutError")
        self.assertEqual(m["state"], "partial")

    def test_probe_error_is_isolated(self):
        result = session.inspect(["usb", "process"], {}, {"process": fixture()}.__getitem__)
        self.assertFalse(result["usb"]["available"])
        self.assertTrue(result["process"]["available"])

    def test_cancel_without_exception_is_not_a_complete_measurement(self):
        first = threading.Event()

        def quits(ctx):
            ctx.ready()
            first.wait(.5)
            ctx.stop.set()
            return {"samples": 1}

        m = session.record(self.dest, ["usb"], options(duration=1),
                           loader=lambda _: fixture(quits), on_ready=first.set)
        self.assertEqual(m["state"], "partial")
        self.assertEqual(m["error"], "early_stop")

    def test_save_interrupted_and_recovery_use_separate_part_files(self):
        real = session.write_new
        failed = False

        def interrupt_one(path, data):
            nonlocal failed
            if data["state"] == "measuring" and not failed:
                failed = True
                path.write_bytes(b"interrupted")
                raise KeyboardInterrupt
            real(path, data)

        with patch.object(session, "write_new", side_effect=interrupt_one):
            m = session.record(self.dest, ["usb"], options(), loader=lambda _: fixture())
        self.assertEqual(m["state"], "partial")
        self.assertEqual(json.loads((self.dest / "session.json").read_text())["error"], "interrupted")
        self.assertEqual([p.read_bytes() for p in self.dest.glob("*.part")], [b"interrupted"])

    def test_unavailable_end_clock_still_saves_session(self):
        with patch.object(session, "anchor", side_effect=[anchor(), OSError()]):
            m = session.record(self.dest, ["usb"], options(), loader=lambda _: fixture())
        self.assertEqual(m["state"], "partial")
        self.assertIn("end_clock_unavailable", m["warnings"])

    def test_handshake_filters_pnp_to_selected_pad_and_never_claims_per_device_etw(self):
        filters = {}

        def run(ctx, name):
            filters[name] = ctx.options.get("usb_id")
            return successful(ctx)

        def loader(name):
            f = fixture(lambda c: run(c, name))
            if name == "gamepad":
                f.doctor = lambda _: {"available": True, "usb_id": "054c:0ce6"}
            return f

        opts = options(allow_gamepad=True, allow_system_trace=True)
        m = session.record(self.dest, ["gamepad", "usb", "usbtrace"], opts, loader=loader)
        self.assertEqual(filters, {"usb": "054c:0ce6", "gamepad": "054c:0ce6", "usbtrace": None})
        self.assertIn("systemwide_usb_headers", m["warnings"])
        with self.assertRaises(ValueError):
            session.check_options(["usbtrace"], dict(opts, usb_id="054c:0ce6"))

    def test_actual_measurement_begins_only_after_ready_notification(self):
        m = session.record(self.dest, ["process"], options(), loader=lambda _: fixture(),
                           on_ready=lambda: time.sleep(.04))
        self.assertGreater(m["measurement"]["start_us"], 35000)
        self.assertGreaterEqual(m["measurement"]["end_us"] - m["measurement"]["start_us"], 29000)

    def test_gamepad_lost_after_ready_does_not_blind_the_connection_watcher(self):
        self.check_device_loss("gamepad")

    def test_feedback_lost_after_ready_does_not_blind_the_connection_watcher(self):
        self.check_device_loss("haptics")

    def check_device_loss(self, name):
        unplug = threading.Event()
        observations = []

        def pad(ctx):
            ctx.ready()
            self.assertTrue(unplug.wait(1))
            raise OSError("lost device")

        def watcher(ctx):
            ctx.ready()
            if unplug.wait(1) and not ctx.stop.wait(.015):
                observations.append("device removed")
            ctx.stop.wait(1)
            return {"samples": 2}

        save = session.write_new

        def snapshot(path, data):
            save(path, data)
            if data.get("measurement", {}).get("start_us") is not None:
                unplug.set()

        modules = {"usb": fixture(watcher), name: fixture(pad)}
        with patch.object(session, "write_new", side_effect=snapshot):
            m = session.record(self.dest, list(modules), options(allow_gamepad=True, allow_haptics=True,
                                                                 duration=.08),
                               loader=modules.__getitem__)
        self.assertEqual(m["state"], "partial")
        self.assertEqual(m["collectors"][name]["state"], "failed")
        self.assertIn(name + "_stopped_watch_continues", m["collectors"][name]["warnings"])
        self.assertEqual(m["collectors"]["usb"]["state"], "stopped")
        self.assertEqual(observations, ["device removed"])

    def test_compare_clocks_and_new_anchor(self):
        a = Point(0, 100, 10000000, 0, 9)
        b = Point(2000000000, 20000100, 10000000, 2500000000, 3)
        comparison = a.compare(b)
        self.assertEqual(comparison, {"elapsed_us": 2000000, "qpc_residual_us": 0, "wall_residual_us": 500000})
        with patch("core.clock.windows_counter", return_value=(None, None)):
            self.assertIsNone(anchor().qpc0)

    def test_cli_rejects_unknown_collectors_duration_and_no_permission(self):
        for args in (["--collect", "usb,usb"], ["--collect", "usb,unknown"],
                     ["--collect", "gamepad"], ["--collect", "obs"], ["--collect", "usbtrace"],
                     ["--collect", "process", "--pid", "-1"], ["--collect", "usb", "--before", "nan"]):
            with self.subTest(args=args), self.assertRaises(SystemExit), redirect_stderr(io.StringIO()):
                capture.main(["record", "--duration", "1", "--out", str(self.dest), *args])
            self.assertFalse(self.dest.exists())

    def test_cli_replay_honors_saved_settings(self):
        self.dest.mkdir()
        (self.dest / "session.json").write_text(json.dumps({
            "schema": 1, "state": "complete", "measurement": {"start_us": 0, "end_us": 2_000_000},
            "selection": {"frame_ms": 60, "before": .1, "after": .2, "cpu_at_least": None},
        }), encoding="utf-8")
        (self.dest / "frames.csv").write_text("t_us,frame_ms,swap_chain\n1000000,55,0x1\n", encoding="utf-8")
        for extra, expected in [([], 0), (["--frame-ms", "50"], .3)]:
            with redirect_stdout(io.StringIO()) as stdout:
                self.assertEqual(capture.main(["review", str(self.dest), "--json", *extra]), 0)
            self.assertEqual(json.loads(stdout.getvalue())["review_s"], expected)


if __name__ == "__main__":
    unittest.main()
