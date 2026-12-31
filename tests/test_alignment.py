"""Offline acceptance and failure cases. All inputs are generated or synthetic."""

import csv
import json
import random
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT, = (ROOT / "skills").glob("*/scripts/align.py")
sys.path.insert(0, str(SCRIPT.parent))
import align  # noqa: E402

EXAMPLE = ROOT / "examples" / "hitch"
CLOCK = EXAMPLE / "clock.json"
FRAMES = EXAMPLE / "frames.csv"


class Fixture(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.work = Path(tmp.name)

    def write(self, name, data):
        path = self.work / name
        path.write_text(data, encoding="utf-8")
        return path

    def clock(self, anchors, **extra):
        path = self.write("clock.json", json.dumps({"clock": anchors, **extra}))
        return align.read_clock(path)

    def event_report(self, data, **options):
        return align.review(align.read_clock(CLOCK), self.write("events.csv", data), **options)


def anchor(mid, obs, rtt=800, **other):
    return dict(mid_us=mid, obs_ms=obs, rtt_us=rtt, **other)


class ClockTests(Fixture):
    def test_skip_initial_zero_and_tolerate_repeated_positive_duration(self):
        c = self.clock([anchor(1, 0, 200000), anchor(9000, 0), anchor(110000, 10),
                        anchor(110500, 10), anchor(200000, 100)], duration_s=1)
        self.assertEqual((c.zero_us, c.anchors, c.startup_zeros), (100000, 3, 2))
        self.assertEqual(c.warnings, [])

    def test_probe_duration_and_preserved_source_flags(self):
        c = self.clock([anchor(99000, 100), anchor(299000, 300)],
                       warnings=["PRIVATE: do not forward"], probe={"duration_s": 3.5},
                       zero_us=0)
        self.assertEqual(c.zero_us, -1000)
        self.assertEqual(c.duration_us, 3500000)
        self.assertEqual(c.warnings, ["source_flagged", "stored_offset_differs"])

    def test_probe_unverified_does_not_clip_events(self):
        c = self.clock([anchor(100, 1)], probe={"track_verified": False, "duration_s": 0})
        self.assertIsNone(c.duration_us)
        self.assertIn("track_unverified", c.warnings)

    def test_even_median_and_stored_audio_zero(self):
        c = self.clock([anchor(111011, 11), anchor(210002, 110)],
                       video_zero_us=100006, duration_s=5)
        # (100011 + 100002) / 2 = 100006.5, rounded to the nearest even microsecond.
        self.assertEqual(c.zero_us, 100006)
        self.assertEqual(c.warnings, [])

    def test_reject_missing_anchors_missing_fields_and_invalid_numbers(self):
        for data in ([], [anchor(0, 0)], [{}], [None], [anchor(-1, 3)],
                     [anchor(True, 2)], [anchor(100, "NaN")], [anchor(200, 4, -2)]):
            with self.subTest(data=data), self.assertRaises(ValueError):
                self.clock(data)

    def test_reset_pause_and_stalled_clocks_require_segmentation(self):
        for bad in (anchor(900, 2), anchor(1000, 2), anchor(3000, 0),
                    anchor(3000, 1), anchor(3000, 2, paused=True),
                    anchor(3000, 2, outputPaused="true")):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.clock([anchor(1000, 1), bad])

    def test_csv_false_pause_bom_and_unknown_rtt(self):
        path = self.write("clock.csv", "\ufeffmid_us,obs_ms,paused\n1000,1,false\n2000,2,0\n")
        c = align.read_clock(path)
        self.assertEqual(c.warnings, ["unknown_duration", "missing_rtt"])
        self.assertIsNone(c.max_rtt_us)

    def test_single_anchor_is_flagged(self):
        c = self.clock([anchor(1200, 1)], duration_s=3)
        self.assertEqual(c.warnings, ["single_anchor"])

    def test_high_spread_slow_probe_and_video_length_mismatch(self):
        c = self.clock([anchor(100000, 100), anchor(900000, 600, 150000)], duration_s=0.4)
        self.assertEqual(c.warnings, ["offset_spread", "slow_probe", "anchor_past_end"])

    def test_duration_override_and_review_policy(self):
        c = align.read_clock(CLOCK, duration_s=32, review_ms=1.7)
        self.assertEqual(c.warnings, ["duration_overridden", "offset_spread"])
        for bad in [0, -1, float("nan"), float("inf")]:
            with self.subTest(duration=bad), self.assertRaises(ValueError):
                align.read_clock(CLOCK, duration_s=bad)


class ReviewTests(Fixture):
    def test_demo_windows_and_csv_provenance(self):
        report = align.review(align.read_clock(CLOCK), FRAMES, label_col="phase",
                              metric="frame_ms", minimum=50)
        self.assertEqual(report["warnings"], [])
        self.assertEqual(report["windows"], [
            {"id": 1, "start_s": 7.4, "end_s": 9.62},
            {"id": 2, "start_s": 17.25, "end_s": 19.25}])
        self.assertEqual([e["record"] for e in report["events"]], [4, 5, 7])
        self.assertEqual([e["window"] for e in report["events"]], [1, 1, 2])
        self.assertEqual(report["review_s"], 4.22)

    def test_input_fixture_and_segment_boundaries(self):
        folder = ROOT / "examples" / "input"
        c = align.read_clock(folder / "clock.csv", duration_s=6)
        r = align.review(c, folder / "presses.csv", time_col="pad_us", unit="us")
        self.assertEqual([e["position"] for e in r["events"]],
                         ["before_start", "extrapolated", "bracketed",
                          "bracketed", "extrapolated", "past_end"])
        self.assertEqual(r["windows"][0]["start_s"], 0)
        self.assertEqual(r["windows"][-1]["end_s"], 6)
        self.assertNotIn("window", r["events"][0])

    def test_zero_is_valid_end_is_exclusive_and_equal_times_survive(self):
        r = self.event_report("t_s\n2\n2\n32\n")
        self.assertEqual([e["video_s"] for e in r["events"]], [0, 0, 30])
        self.assertEqual(r["events"][-1]["position"], "past_end")
        self.assertEqual(r["review_s"], 1)

    def test_explicit_units_agree(self):
        for unit, time in (("s", 2.15), ("ms", 2150), ("us", 2150000), ("ns", 2150000000)):
            with self.subTest(unit=unit):
                r = self.event_report(f"time\n{time}\n", time_col="time", unit=unit)
                self.assertEqual(r["events"][0]["video_s"], 0.15)

    def test_missing_metric_is_not_zero_and_cutoff_is_inclusive(self):
        r = self.event_report("t_s,level\n3,\n4,0\n5,-1\n", metric="level", minimum=0)
        self.assertEqual(r["missing_metrics"], 1)
        self.assertEqual(r["warnings"], ["missing_metrics"])
        self.assertEqual([e["record"] for e in r["events"]], [3])

    def test_empty_and_filtered_out_are_distinct(self):
        self.assertEqual(self.event_report("t_s\n")["warnings"], ["empty_log"])
        r = self.event_report("t_s,x\n3,1\n", metric="x", minimum=2)
        self.assertEqual(r["warnings"], ["no_review_windows"])

    def test_csv_mistakes_fail_without_silent_sort_or_coercion(self):
        for csv_text in ("", "ms\n1\n", "t_s,t_s\n3,4\n", "t_s\n3\n2\n", "t_s\nInf\n",
                         "t_s\n2,3\n", "t_s,x\n3\n", "t_s\n-1\n", 't_s\n"3'):
            with self.subTest(csv_text=csv_text), self.assertRaises((ValueError, csv.Error)):
                self.event_report(csv_text)

    def test_unselected_fields_stay_private_and_labels_are_opt_in(self):
        log = 't_s,action,detail\n3,"Jump\nagain",PRIVATE\n'
        r = self.event_report(log)
        self.assertNotIn("Jump", json.dumps(r))
        r = self.event_report(log, label_col="action")
        self.assertEqual(r["events"][0]["label"], "Jump again")
        self.assertNotIn("PRIVATE", json.dumps(r))
        self.assertNotIn("PRIVATE", align.render(r))

    def test_random_window_union_matches_grid_oracle(self):
        # Times lie on a tenth-second grid. Compare coverage with an independent set union.
        rng = random.Random(114)
        for _ in range(50):
            times = sorted(rng.randrange(-20, 325) for _ in range(40))
            r = self.event_report("t_s\n" + "".join(f"{(t + 20) / 10}\n" for t in times),
                                  before=0.2, after=0.5)
            expected = {i for t in times if 0 <= t < 300
                        for i in range(max(0, t - 2), min(300, t + 5))}
            actual = {i for w in r["windows"]
                      for i in range(round(w["start_s"] * 10), round(w["end_s"] * 10))}
            self.assertEqual(actual, expected)
            self.assertEqual(r["review_s"], len(expected) / 10)


class CliTests(Fixture):
    def cli(self, *args):
        return subprocess.run([sys.executable, "-I", "-B", str(SCRIPT), *args],
                              capture_output=True, text=True, encoding="utf-8", cwd=self.work,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), timeout=10)

    def test_json_runs_outside_checkout_and_leaves_inputs_untouched(self):
        log = self.write("events.csv", "t_s,event\n3,开始\n")
        before = log.read_bytes()
        result = self.cli(CLOCK, log, "--label-col", "event", "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["events"][0]["label"], "开始")
        self.assertEqual(log.read_bytes(), before)
        self.assertEqual(list(self.work.iterdir()), [log])

    def test_no_traceback_or_partial_stdout_on_invalid_input(self):
        for args in (("--after", "-2"), ("--metric", "phase"), ("--at-least", "NaN"),
                     ("--time-col", "absent"), ("--unit", "seconds")):
            with self.subTest(args=args):
                result = self.cli(CLOCK, FRAMES, *args)
                self.assertEqual(result.returncode, 2)
                self.assertEqual(result.stdout, "")
                self.assertNotIn("Traceback", result.stderr)


if __name__ == "__main__":
    unittest.main()
