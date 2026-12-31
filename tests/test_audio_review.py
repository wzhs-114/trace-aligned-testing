"""Reproducible meter interpretation for the paired and Web Audio QA examples."""

import contextlib
import io
import json
from pathlib import Path
import shutil
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS, = (ROOT / "skills").glob("*/scripts")
sys.path.insert(0, str(SCRIPTS))
import capture
from core.audio_review import audio_report, describe
from core.controller import review_controller
from core.review import report


class AudioReview(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.parent = Path(tmp.name)
        self.pair = self.parent / "native"
        self.legacy = self.parent / "external"
        shutil.copytree(ROOT / "examples/feedback", self.pair)
        shutil.copytree(ROOT / "examples/audio-qa", self.legacy)

    def test_feedback_joins_three_independent_signals_on_the_video_clock(self):
        summary = report(self.pair, before=.025, after=.035)
        self.assertEqual(summary["timebase"], "estimated_video")
        self.assertEqual(summary["events"], 3)
        self.assertEqual(summary["review_s"], .07)
        self.assertEqual(summary["audio"]["roles"]["web"]["above"], 1)
        self.assertEqual(summary["audio"]["roles"]["game"]["above"], 0)
        self.assertEqual(summary["audio"]["roles"], audio_report(self.pair)["roles"])
        self.assertEqual(summary["haptics"]["nonzero_blocks"], 1)
        window, = summary["windows"]
        tags = {e["kind"]: e["at_s"] for e in window["events"]}
        self.assertEqual(tags, {"button": .14, "haptic_signal": .15, "audio_above": .15})
        self.assertEqual(window["context"]["audio.csv"]["max_web_peak"], .45)
        h = window["context"]["haptics_blocks.csv"]
        self.assertEqual(h["max_right_peak"], .125)
        self.assertEqual(h["max_left_peak"], .5)
        self.assertEqual(h["rows"], 6)
        pad, = review_controller(self.pair, window_ms=40)["events"]
        self.assertEqual(pad["video_s"], tags["button"])
        self.assertEqual(pad["nearby_haptics"]["max_left_peak"], .5)

    def test_saved_threshold_cli_override_is_read_only(self):
        folder = self.pair
        before = {p: p.read_bytes() for p in folder.iterdir()}
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            self.assertEqual(capture.main(["review", str(folder), "--audio-threshold", "0.45", "--json"]), 0)
        result = json.loads(output.getvalue())
        self.assertEqual(result["events"], 2)
        self.assertEqual(result["audio"]["roles"]["web"]["valid"], 4)
        self.assertEqual(before, {p: p.read_bytes() for p in folder.iterdir()})

    def test_export_counts_distinguish_mute_zero_missing_and_activity(self):
        data = audio_report(self.legacy)
        self.assertIn("synthetic_audio", data["warnings"])
        self.assertIn("initial volume 50.0%", describe(data))
        self.assertEqual(data["roles"]["web"]["valid"], 6)
        self.assertEqual(data["roles"]["web"]["missing"], 1)
        self.assertEqual(data["roles"]["web"]["zero_volume_samples"], 3)
        self.assertEqual(data["roles"]["game"]["above_while_muted"], 1)
        self.assertEqual(data["roles"]["game"]["zero_volume_samples"], 0)
        self.assertEqual(data["sessions"]["1"]["mixer_changes"], 1)
        self.assertTrue(data["sessions"]["1"]["last_mixer"]["muted"])
        self.assertEqual(data["roles"]["game"]["muted_samples"], 5)
        self.assertEqual(data["video_zero_us"], 1_000_000)
        self.assertIn("audio_mixer_change", [e["kind"] for e in data["events"]])
        self.assertIn("audio_peak_missing", [e["kind"] for e in data["events"]])

    def test_video_range_includes_start_and_excludes_end(self):
        data = audio_report(self.legacy, video_range=(.05, .1))
        self.assertEqual(data["roles"]["web"]["valid"], 2)
        self.assertEqual(data["roles"]["game"]["valid"], 2)
        self.assertEqual(data["roles"]["game"]["above_while_muted"], 1)
        self.assertEqual(data["roles"]["web"]["zero_volume_samples"], 0)
        self.assertEqual(data["roles"]["web"]["above"], 2)
        self.assertEqual(data["roles"]["web"]["max_peak"], .07)
        self.assertIn("initial volume 50.0%, muted yes", describe(data))
        self.assertIn("initial volume 80.0%, muted no", describe(data))
        self.assertTrue(all(.05 <= e["at_s"] < .1 for e in data["events"]))
        self.assertEqual(audio_report(self.pair, video_range=(.125, .175))["roles"]["web"]["valid"], 2)
        for limits in ((-.01, .1), (.1, .1), (.09, .05), (.04, 1)):
            with self.subTest(limits=limits), self.assertRaises(ValueError):
                audio_report(self.legacy, video_range=limits)
        with self.assertRaises(ValueError):
            audio_report(self.pair, video_range=(.09, .12))

    def test_all_native_commands_apply_the_same_recording_boundaries(self):
        path = self.pair / "session.json"
        source = json.loads(path.read_text())
        for changes in ({}, {"warnings": ["obs_segment_boundary"]}, {"state": "partial"},
                        {"measurement": {"start_us": 1300000, "end_us": 1350000}}):
            with self.subTest(changes=changes):
                path.write_text(json.dumps(dict(source, **changes)))
                results = (report(self.pair), audio_report(self.pair), review_controller(self.pair))
                for data in results:
                    self.assertIn("synthetic_capture", data["warnings"])
                for data in results[:2]:
                    self.assertEqual(data["timebase"], "session" if changes else "estimated_video")
                self.assertEqual(results[2]["video_candidates"], None if changes else 1)

    def test_invalid_obs_link_never_reuses_numeric_bounds_in_sampler_time(self):
        path = self.legacy / "recording.json"
        before = json.loads(path.read_text())
        for data in ({"clock": []}, {"error": "PRIVATE"}, {"video_zero_us": 0},
                     {"paused": True}, {"split": True}, {"clock": before["clock"][:1]}):
            path.write_text(json.dumps(dict(before, **data)))
            result = audio_report(self.legacy)
            self.assertIn("obs_not_linked", result["warnings"])
            self.assertEqual(result["timebase"], "session")
            self.assertNotIn("PRIVATE", json.dumps(result))
            self.assertEqual(result["roles"]["web"]["valid"], 6)
            with self.assertRaises(ValueError):
                audio_report(self.legacy, video_range=(.01, .1))
        path.write_text(json.dumps(before))
        (self.legacy / "result.json").write_text(json.dumps(
            {"state": "review", "warnings": ["请检查 OBS 状态及原片 · PRIVATE"]}))
        self.assertEqual(audio_report(self.legacy)["timebase"], "session")

    def test_no_future_settings_and_no_peaks_after_removal(self):
        (self.legacy / "sessions.csv").write_text(
            "t_s,id,role,pid,active,volume,muted,present\n"
            "1.025,1,game,21,1,0.7,0,1\n1.075,1,game,21,0,0.7,0,0\n")
        result = audio_report(self.legacy)
        self.assertEqual(result["roles"]["game"]["valid"], 2)
        self.assertEqual(set(result["roles"]), {"game"})
        self.assertIn("audio_unassigned_peaks", result["warnings"])
        self.assertIn("audio_one_role_only", result["warnings"])

    def test_peak_exceedance_is_preserved_and_warned(self):
        path = self.legacy / "peaks.csv"
        path.write_text(path.read_text().replace(",0.25\n", ",1.102\n"))
        result = audio_report(self.legacy)
        self.assertEqual(result["roles"]["game"]["max_peak"], 1.102)
        self.assertIn("audio_peak_above_one", result["warnings"])

    def test_invalid_levels_roles_times_and_duplicate_samples_rejected(self):
        path = self.pair / "audio.csv"
        before = path.read_text()
        for bad in ("-0.1", "NaN", "inf", "PRIVATE"):
            path.write_text(before.replace(",0.45", "," + bad))
            with self.assertRaises(ValueError):
                audio_report(self.pair)
        for bad in ("1175000,1,game,1,1,.5,0,0\n", "1176000,1,game,1,1,1.1,0,0\n",
                    "1176000,1,web,1,1,.5,0,0\n", "1176000,3,invalid,1,1,.5,0,0\n",
                    "1176000,1,game,1,1,.5,2,0\n", "1110000,1,game,1,1,.5,0,0\n"):
            path.write_text(before + bad)
            with self.assertRaises(ValueError):
                audio_report(self.pair)

    def test_multiple_sessions_missing_and_sampling_gap(self):
        (self.legacy / "recording.json").unlink()
        (self.legacy / "sessions.csv").write_text(
            "t_s,id,role,active,volume,muted,present\n0,1,game,1,1,0,1\n0,2,game,1,1,0,1\n")
        (self.legacy / "peaks.csv").write_text("t_s,id,peak\n0,1,0\n0,2,\n0.3,1,0.1\n")
        result = audio_report(self.legacy)
        self.assertEqual(result["timebase"], "session")
        self.assertEqual(result["roles"]["game"]["missing"], 1)
        self.assertEqual(result["sessions"]["2"]["max_peak"], None)
        self.assertIn("audio_multiple_sessions_per_role", result["warnings"])
        self.assertIn("audio_sampling_gap", result["warnings"])
        self.assertIn("audio_gap", [e["kind"] for e in result["events"]])

    def test_no_signal_and_no_evidence_are_different(self):
        (self.legacy / "peaks.csv").write_text("t_s,id,peak\n")
        raw = audio_report(self.legacy)
        self.assertEqual(raw["roles"], {})
        self.assertIn("audio_no_valid_meter", raw["warnings"])
        self.assertIn("No session readings", describe(raw))
        (self.legacy / "audio.csv").touch()
        with self.assertRaises(ValueError):
            audio_report(self.legacy)
        with self.assertRaises(ValueError):
            audio_report(self.parent)


if __name__ == "__main__":
    unittest.main()
