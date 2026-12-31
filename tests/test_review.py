"""Cross-source replay using real importers and synthetic, local-only files."""

import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills/trace-aligned-testing/scripts"))
from collectors import frames, procmon  # noqa: E402
from core.review import report  # noqa: E402


class ReviewTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.run = {"schema": 1, "state": "complete", "target_pid": 7,
                    "measurement": {"start_us": 1000000, "end_us": 2000000},
                    "collectors": {}, "warnings": []}

    def write(self, name, data):
        path = self.root / name
        path.write_text(data, encoding="utf-8")
        return path

    def review(self, **options):
        self.write("session.json", json.dumps(self.run))
        return report(self.root, **options)

    def obs(self):
        self.run["collectors"]["obs"] = {"state": "stopped"}
        self.write("obs.json", json.dumps({"complete": True, "stop_confirmed": True,
                                           "output_path": "PRIVATE"}))
        self.write("clock.csv", "mid_us,obs_ms,rtt_us\n900000,400,700\n2100000,1600,400\n")

    def frames(self):
        src = self.write("present.csv", "ProcessID,SwapChainAddress,TimeInQPC,MsBetweenPresents\n"
                         "7,0x42,10100000,80\n8,0x43,15200000,90\n7,0x42,15300000,72.5\n"
                         "7,0x42,16400000,10\n7,0x42,20100000,55\n")
        meta = frames.normalize(src, self.root / "frames.csv", pid=7, qpc0=100000, qpc_hz=10000000)
        self.run["collectors"]["frames"] = dict(meta, state="stopped")

    def test_multisource_offsets_merge_and_record_identity(self):
        self.obs()
        self.frames()
        src = self.write("monitor.csv", "Time of Day,PID,Operation,Result,Path\n"
                         "23:59:59.800,7,Open,OK,PRIVATE\n00:00:00.100,7,Read,OK,PRIVATE\n")
        procmon.normalize(src, self.root / "procmon.csv", pid=7, anchor_record=2,
                          anchor_us=1210000, check_record=3, check_us=1510000)
        self.write("presses.csv", "t_us,button\n999999,discard\n1510000,cross\n2000000,end\n")
        self.write("input.csv", "t_us,seq\n1510000,1\n")
        self.write("hardware.csv", "t_us,slot\n1510000,4\n1510000,5\n")
        self.write("usbtrace.csv", "t_us,provider\n1510000,hub\n1985000,bus\n")
        self.write("process.csv", "t_us,pid,window_us,cpu_percent,gpu_3d_percent\n"
                   "1520000,7,10000,60,0\n")
        result = self.review(before=.05, after=.05, cpu=50)
        self.assertEqual(result["timebase"], "estimated_video")
        self.assertEqual(result["events"], 4)
        self.assertNotIn("PRIVATE", json.dumps(result))
        first, second = result["windows"]
        self.assertEqual(first["start_s"], .5)
        self.assertEqual(second["start_s"], .96)
        self.assertEqual(second["end_s"], 1.07)
        self.assertEqual([e["kind"] for e in second["events"]],
                         ["button", "cpu_window", "slow_frame"])
        frame = second["events"][-1]
        self.assertEqual((frame["record"], frame["raw_record"]), (3, 4))
        ctx = second["context"]
        self.assertEqual(ctx["process.csv"]["max_gpu_3d_percent"], 0)
        self.assertEqual(ctx["hardware.csv"]["rows"], 2)
        self.assertEqual(ctx["procmon.csv"]["first_record"], 3)
        self.assertEqual(ctx["usbtrace.csv"]["rows"], 1)
        self.assertNotIn("procmon_single_marker", result["warnings"])

    def test_warmup_and_narrow_window_keep_gauges_but_exclude_rates(self):
        self.write("process.csv", "t_us,window_us,cpu_percent,gpu_3d_percent,working_set_bytes\n"
                   "510000,,,,6\n1010000,500000,95,99,12\n1510000,500000,3,56,24\n")
        self.write("frames.csv", "t_us,frame_ms,swap_chain\n1020000,82,1\n1511000,60,1\n")
        r = self.review(before=.02, after=.02, cpu=80)
        self.assertEqual(r["events"], 2)
        self.assertIn("rate_overlaps_warmup", r["warnings"])
        for win, memory in zip(r["windows"], [12, 24]):
            ctx = win["context"]["process.csv"]
            self.assertEqual(ctx["max_working_set_bytes"], memory)
            self.assertEqual(ctx["excluded_rate_rows"], 1)
            self.assertNotIn("max_cpu_percent", ctx)
            self.assertNotIn("max_gpu_3d_percent", ctx)
        wide = self.review(cpu=3)
        self.assertEqual(wide["events"], 3)
        self.assertEqual(wide["windows"][0]["context"]["process.csv"]["max_cpu_percent"], 3)

    def test_missing_intervals_and_missing_files_cannot_look_clean(self):
        self.run["requested"] = ["frames", "process", "gamepad", "hardware"]
        self.run["collectors"]["frames"] = {"files": ["unrelated.csv"], "state": "failed"}
        self.write("unrelated.csv", "not,a,stream\n")
        r = self.review()
        self.assertEqual(r["streams"], {})
        for name in ("frames", "input", "presses", "hardware", "process"):
            self.assertIn("missing_" + name + "_file", r["warnings"])
        self.write("process.csv", "t_us,cpu_percent\n1400000,80\n")
        result = self.review(cpu=20)
        self.assertEqual(result["events"], 0)
        self.assertIn("unknown_rate_window", result["warnings"])

    def test_unreliable_qpc_keeps_frame_locators_without_projecting_to_video(self):
        self.obs()
        self.frames()
        self.write("presses.csv", "t_us,button\n1520000,cross\n")
        for warning in ("qpc_clock_shift", "end_clock_unavailable"):
            self.run["warnings"] = [warning]
            r = self.review()
            self.assertEqual(r["timebase"], "estimated_video")
            self.assertEqual(r["events"], 1)
            self.assertIn("frames_not_linked", r["warnings"])
            self.assertEqual([e["raw_record"] for e in r["unlinked_frames"]], [2, 4, 6])
            self.assertTrue(all("at_s" not in e and "t_us" not in e for e in r["unlinked_frames"]))

    def test_bad_obs_clocks_keep_nonvideo_evidence(self):
        self.obs()
        self.write("presses.csv", "t_us,button\n1500000,cross\n")
        for body in ('"broken\n', "1100000,900,10\n", "1100000,900,10\n1600000,920,20\n",
                     "1100000,900,200000\n1600000,1400,40\n", "1100000,900,10\n1200000,10,10\n"):
            self.write("clock.csv", "mid_us,obs_ms,rtt_us\n" + body)
            r = self.review()
            self.assertEqual(r["timebase"], "session")
            self.assertIn("obs_not_linked", r["warnings"])
            self.assertEqual(r["windows"][0]["events"][0]["at_s"], 1.5)

    def test_wrong_origin_or_trailing_clock_mismatch_rejects_entire_frame_join(self):
        self.frames()
        self.run["clock"] = {"qpc0": 100000, "qpc_hz": 10000000}
        self.assertEqual(self.review()["events"], 2)
        self.run["clock"]["qpc0"] = 0
        wrong = self.review()
        self.assertIn("frame_qpc_mismatch", wrong["warnings"])
        self.assertEqual(wrong["events"], 0)
        self.run["clock"]["qpc0"] = 100000
        path = self.root / "frames.csv"
        data = path.read_text(encoding="utf-8").replace("20100000", "20100550")
        path.write_text(data, encoding="utf-8")
        late = self.review()
        self.assertEqual(late["windows"], [])
        self.assertEqual(len(late["unlinked_frames"]), 3)

    def test_usb_etw_and_procmon_are_context_only(self):
        self.write("usbtrace.csv", "t_us,provider\n1210000,hub\n")
        self.write("procmon.csv", "t_us,pid,marker_count\n1210000,7,1\n1215000,70,1\n")
        self.assertEqual(self.review()["windows"], [])
        self.write("usb.csv", "t_us,event,device\n1100000,watch_start,\n1210000,removed,pad\n")
        r = self.review()
        self.assertEqual(r["events"], 1)
        self.assertIn("procmon_single_marker", r["warnings"])
        self.assertIn("procmon_pid_mismatch", r["warnings"])
        self.assertEqual(r["windows"][0]["context"]["procmon.csv"]["rows"], 1)
        self.run["warnings"] = ["wall_clock_shift"]
        r = self.review()
        self.assertEqual(r["windows"][0]["context"], {})
        self.assertIn("usbtrace_not_linked", r["warnings"])

    def test_gamepad_gap_is_not_an_inferred_press_or_usb_change(self):
        self.run["requested"] = ["gamepad", "usb"]
        self.write("usb.csv", "t_us,event,device\n900000,initial,usb-1\n2000100,watch_stop,\n")
        self.write("input.csv", "t_us,seq,buttons\n998000,253,\n1002000,254,cross\n"
                   "1042000,255,square\n1046000,0,\n1050000,2,triangle\n")
        for file in ("t_us,button\n1002000,cross\n1042000,square\n", None):
            with self.subTest(press_file=file):
                if file:
                    self.write("presses.csv", file)
                else:
                    (self.root / "presses.csv").unlink()
                r = self.review()
                self.assertIn("presses_reconstructed_from_input", r["warnings"])
                self.assertIn("gamepad_sequence_gap", r["warnings"])
                self.assertIn("gamepad_time_gap", r["warnings"])
                press, late, skipped = r["windows"][0]["events"]
                self.assertEqual((press["button"], press["source"], press["record"]), ("cross", "input.csv", 3))
                self.assertEqual((late["kind"], late["host_interval_us"]), ("report_gap", 40000))
                self.assertTrue(late["time_gap"] and not late["sequence_gap"])
                self.assertTrue(skipped["sequence_gap"] and not skipped["time_gap"])

    def test_clock_sidecar_must_agree_with_the_observed_anchor_count(self):
        self.obs()
        for count in (True, 1, 3):
            self.write("obs.json", json.dumps(dict(samples=count, complete=True, stop_confirmed=True)))
            r = self.review()
            self.assertIn("obs_anchor_count_mismatch", r["warnings"])
            self.assertEqual(r["timebase"], "session")

    def test_malformed_or_untrusted_metadata_is_rejected(self):
        original = self.run
        for key, bad in (("warnings", ["bad\x1b[0m"]), ("warnings", [{}]), ("collectors", None),
                         ("collectors", {"obs": []}), ("requested", [None]), ("target_pid", True)):
            self.run = {**original, key: bad}
            with self.subTest(key=key, bad=bad), self.assertRaises(ValueError):
                self.review()


if __name__ == "__main__":
    unittest.main()
