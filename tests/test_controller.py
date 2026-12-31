"""Gamepad and haptic review with synthetic inputs only."""

import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

SCRIPTS, = (Path(__file__).resolve().parents[1] / "skills").glob("*/scripts")
sys.path.insert(0, str(SCRIPTS))
from collectors import gamepad  # noqa: E402
from core.controller import review_controller  # noqa: E402


def packet(seq, pressed=False):
    data = bytearray(64)
    data[0], data[7], data[8] = 1, seq, 0x28 if pressed else 8
    return data


class Gamepad(unittest.TestCase):
    def test_doctor_binds_only_one_wired_gamepad_and_emits_no_device_path(self):
        wired = dict(vendor_id=0x054c, product_id=0x0ce6, usage_page=1, usage=5, bus_type=1,
                     path=b"PRIVATE")
        devices = [wired, {**wired, "bus_type": 2}, {**wired, "usage": 6}]
        hid = SimpleNamespace(enumerate=lambda *_: devices)
        with patch.dict(sys.modules, {"hid": hid}):
            result = gamepad.doctor({})
            self.assertTrue(result["available"])
            self.assertEqual(result["usb_id"], "054c:0ce6")
            self.assertNotIn("PRIVATE", str(result))
            self.assertFalse(gamepad.doctor({"usb_id": "054c:0df2"})["available"])
            devices.append(wired)
            self.assertFalse(gamepad.doctor({})["available"])

    def test_no_unauthorized_read(self):
        with patch.object(gamepad, "_select") as select, self.assertRaises(PermissionError):
            gamepad.run(SimpleNamespace(options={}))
        select.assert_not_called()

    def test_input_selector_cannot_resolve_two_controllers_for_feedback(self):
        pad = {"vendor_id": 0x054c, "product_id": 0x0ce6, "usage_page": 1, "usage": 5, "bus_type": 1}
        hid = SimpleNamespace(enumerate=lambda *_: [pad, {**pad, "product_id": 0x0df2}])
        with patch.dict(sys.modules, {"hid": hid}):
            opts = {"usb_id": "054c:0ce6"}
            self.assertTrue(gamepad.doctor(opts)["available"])
            opts["collect"] = ("gamepad", "haptics")
            self.assertFalse(gamepad.doctor(opts)["available"])

    def test_decoding_and_wraparound(self):
        report = packet(255, pressed=True)
        report[10] = 0x10
        self.assertEqual(gamepad.decode(report, 0x0ce6)[-1], "cross")
        self.assertEqual(gamepad.decode(report, 0x0df2)[-1], "cross|fn_left")
        for invalid in (report[:8], bytes(64), report + b"x"):
            with self.assertRaises(ValueError):
                gamepad.decode(invalid, 0x0ce6)
        edges = gamepad.Edges()
        self.assertEqual(edges.update(255, "", 0), [])
        self.assertEqual(edges.update(0, "cross", 4000), ["cross"])
        self.assertEqual(edges.update(2, "l1", 12000), [])
        self.assertEqual(edges.gaps, 1)

    def test_read_after_stop_is_dropped_and_long_gap_resets_edges(self):
        stop = threading.Event()
        warnings = []
        reads = iter([packet(8), packet(9, True), packet(10)])
        closed = []

        def read(*_):
            try:
                return next(reads)
            except StopIteration:
                stop.set()
                return packet(11, True)

        device = SimpleNamespace(read=read, close=lambda: closed.append(True), open_path=lambda _: None)
        selected = (SimpleNamespace(device=lambda: device), {"path": b"PRIVATE", "product_id": 0x0ce6})
        with tempfile.TemporaryDirectory() as tmp, patch.object(gamepad, "_select", return_value=selected):
            ctx = SimpleNamespace(root=Path(tmp), options={"allow_gamepad": True}, stop=stop,
                                  elapsed_us=iter([0, 10000, 1038000, 1042000, 1046000]).__next__,
                                  ready=lambda: None, warn=warnings.append)
            result = gamepad.run(ctx)
            self.assertEqual(result["samples"], 3)
            self.assertEqual(result["button_presses"], 0)
            self.assertEqual(result["time_gaps"], 1)
            self.assertIn("gamepad_time_gap", warnings)
            self.assertNotIn("PRIVATE", (ctx.root / "input.csv").read_text())
            self.assertEqual(closed, [True])


class ControllerReview(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.inputs("6000,1,\n10000,2,cross\n")

    def write(self, name, text):
        (self.folder / name).write_text(text, encoding="utf-8")

    def inputs(self, text):
        self.write("input.csv", "t_us,seq,buttons\n" + text)

    def blocks(self, text):
        self.write("haptics_blocks.csv", "t_us,frame_count,status_flags,left_peak,right_peak\n" + text)

    def clock(self):
        self.write("clock.csv", "mid_us,obs_ms,rtt_us\n6000,5,30\n16000,15,40\n")

    def test_long_silence_despite_modulo_adjacent_sequence_blocks_false_press(self):
        self.inputs("10000,8,\n1038000,9,cross\n1042000,10,\n1046000,11,cross\n")
        review = review_controller(self.folder)
        self.assertEqual(review["time_gaps"], 1)
        self.assertEqual(review["sequence_gaps"], 0)
        self.assertEqual([e["t_us"] for e in review["events"]], [1046000])
        self.assertIn("gamepad_time_gap", review["warnings"])

    def test_no_clock_or_haptics_leaves_unknowns(self):
        review = review_controller(self.folder)
        event = review["events"][0]
        self.assertIn("no_video_clock", review["warnings"])
        self.assertNotIn("video_s", event)
        self.assertIsNone(event["nearby_haptics"])
        self.assertIsNone(review["video_candidates"])

    def test_broken_or_interrupted_clock_retains_input_only(self):
        self.clock()
        for state in ({"complete": False}, {"complete": True, "stop_confirmed": False}):
            self.write("obs.json", json.dumps(state))
            review = review_controller(self.folder)
            self.assertNotIn("video_s", review["events"][0])
            self.assertIn("unusable_video_clock", review["warnings"])
        self.write("obs.json", '{"complete":true,"stop_confirmed":true}')
        self.write("session.json", '{"state":"partial","collectors":{"obs":{"state":"stopped"}}}')
        self.assertNotIn("video_s", review_controller(self.folder)["events"][0])
        self.write("session.json", '{"state":"complete","collectors":{"obs":{"state":"stopped"}}}')
        self.assertEqual(review_controller(self.folder)["events"][0]["video_s"], 0.009)
        self.write("clock.csv", 'mid_us,obs_ms\n"broken')
        self.assertNotIn("video_s", review_controller(self.folder)["events"][0])

    def test_legacy_one_segment_preserves_outside_events(self):
        signals = self.folder / "signals"
        signals.mkdir()
        (self.folder / "input.csv").rename(signals / "input.csv")
        self.write("sync.json", '{"duration_s":0.02,"clock":[{"mid_us":20000,"obs_ms":1},'
                                '{"mid_us":30000,"obs_ms":11}]}')
        result = review_controller(self.folder)
        self.assertEqual(result["presses"], 1)
        self.assertEqual(result["outside_video"], 1)
        self.assertEqual(result["video_candidates"], 0)
        self.assertEqual(result["events"][0]["position"], "outside")

    def test_doubtful_clock_never_gives_a_video_timestamp(self):
        cases = [
            ("6000,5,30\n", 1, "single_anchor"),
            ("6000,5,30\n16000,15,140000\n", 2, "slow_probe"),
            ("6000,5,30\n216000,15,40\n", 2, "offset_spread"),
            ("6000,5,30\n16000,15,40\n", 4, "obs_anchor_count_mismatch"),
        ]
        for samples, count, warning in cases:
            with self.subTest(warning=warning):
                self.write("clock.csv", "mid_us,obs_ms,rtt_us\n" + samples)
                self.write("obs.json", json.dumps(dict(complete=True, stop_confirmed=True, samples=count)))
                result = review_controller(self.folder)
                self.assertIn(warning, result["warnings"])
                self.assertIsNone(result["video_candidates"])
                self.assertNotIn("video_s", result["events"][0])
                self.assertEqual(result["events"][0]["t_us"], 10000)

    def test_edges_are_excluded_and_the_coverage_is_explicit(self):
        self.blocks("5000,480,0,9,9\n15000,480,0,0,0.3\n25000,480,0,8,8\n")
        event = review_controller(self.folder, window_ms=20)["events"][0]
        region, coverage = event["nearby_haptics"], event["haptic_coverage"]
        self.assertEqual((region["max_left_peak"], region["max_right_peak"]), (0, 0.3))
        self.assertEqual(coverage["observed_us"], 20_000)
        self.assertEqual(coverage["boundary_blocks_excluded"], 2)
        self.assertEqual(coverage["largest_gap_us"], 0)

    def test_sparse_blocks_without_positions_do_not_imply_coverage(self):
        self.blocks("10600,48,0,0,0\n209900,480,0,1,1\n")
        review = review_controller(self.folder)
        self.assertEqual(review["block_gaps"], 1)
        self.assertIn("haptic_window_incomplete", review["warnings"])
        event = review["events"][0]
        self.assertEqual(event["haptic_coverage"]["observed_us"], 1100)
        self.assertEqual(event["nearby_haptics"]["max_left_peak"], 0)

    def test_invalid_silent_and_timestamp_error_blocks_are_unknown(self):
        self.blocks("10000,480,2,1,1\n20000,480,4,0,0\n")
        review = review_controller(self.folder)
        self.assertEqual(review["missing_blocks"], 2)
        self.assertIsNone(review["events"][0]["nearby_haptics"])

    def test_rate_mismatch_rejected(self):
        signals = self.folder / "signals"
        signals.mkdir()
        (self.folder / "input.csv").rename(signals / "input.csv")
        self.write("signals/session.json", '{"sample_rate_hz":44100}')
        self.write("signals/haptics_blocks.csv", "t_us,frame_count,status_flags,left_peak,right_peak\n")
        with self.assertRaises(ValueError):
            review_controller(self.folder)

    def test_incomplete_capture_without_media_keeps_the_report_in_sampler_time(self):
        self.write("session.json", '{"state":"partial","collectors":{"gamepad":{"state":"failed"}}}')
        result = review_controller(self.folder)
        self.assertIn("input_session_interrupted", result["warnings"])
        self.assertIsNone(result["video_candidates"])
        self.assertEqual(result["events"][0]["t_us"], 10000)
        self.assertNotIn("video_s", result["events"][0])


if __name__ == "__main__":
    unittest.main()
