"""Test command ownership with fakes. Never start a system trace during the suite."""

from __future__ import annotations

import csv
import json
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

SCRIPTS, = (Path(__file__).resolve().parents[1] / "skills").glob("*/scripts")
sys.path.insert(0, str(SCRIPTS))
from collectors import procmon, wpr


class WprTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        stop = threading.Event()
        self.warnings = []
        self.ctx = SimpleNamespace(root=Path(tmp.name), options={"allow_system_trace": True},
                                   qpc0=1234, qpc_hz=10_000_000, stop=stop,
                                   elapsed_us=lambda: 1, ready=stop.set, warn=self.warnings.append)
        self.calls = []

    def simulate(self, failure=None):
        def invoke(exe, name, args, timeout):
            self.calls.append((name, args))
            if args[0] == failure:
                raise subprocess.TimeoutExpired("wpr", timeout)
            if args[0] == "-stop":
                Path(args[1]).write_bytes(b"synthetic trace")

        with patch.object(wpr, "executable", return_value=Path("wpr.exe")), \
             patch.object(wpr, "doctor", return_value={"available": True}), \
             patch.object(wpr, "invoke", side_effect=invoke):
            return wpr.run(self.ctx)

    def test_no_start_without_permission_and_no_global_cancel(self):
        self.ctx.options.clear()
        with self.assertRaises(PermissionError):
            self.simulate()
        self.assertEqual(self.calls, [])

    def test_named_owned_instance_only(self):
        self.ctx.options["wpr_profiles"] = "CPU,GPU.verbose"
        result = self.simulate()
        self.assertEqual(len(self.calls), 2)
        name, begin = self.calls[0]
        self.assertEqual(begin[:4], ["-start", "CPU.light", "-start", "GPU.verbose"])
        self.assertEqual(name, self.calls[-1][0])
        self.assertEqual(self.calls[-1][1][0], "-stop")
        self.assertFalse(result["events_verified"])
        saved = json.loads((self.ctx.root / "wpr-start.json").read_text())
        self.assertEqual(saved["instance"], name)

    def test_unacknowledged_start_is_not_stopped_blindly(self):
        with self.assertRaises(subprocess.TimeoutExpired):
            self.simulate("-start")
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.warnings, ["wpr_start_unconfirmed_check_named_instance"])
        self.assertTrue((self.ctx.root / "wpr-start.json").is_file())

    def test_stop_timeout_is_visible(self):
        with self.assertRaises(subprocess.TimeoutExpired):
            self.simulate("-stop")
        self.assertEqual(self.warnings, ["wpr_stop_unconfirmed_check_named_instance"])
        self.assertFalse((self.ctx.root / "wpr-stop.json").exists())

    def test_never_start_a_cancelled_trace(self):
        self.ctx.stop.set()
        with self.assertRaises(RuntimeError):
            self.simulate()
        self.assertEqual(self.calls, [])

    def test_excludes_custom_profile_injection(self):
        for value in ("CPU,CPU.light", "Custom.wprp!GPU", "", "CPU.extra", "-filemode", "CPU,"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                wpr.profiles(value)

    def test_subprocess_includes_own_name_and_does_not_ask_for_elevation(self):
        with patch.object(wpr.subprocess, "run", return_value=SimpleNamespace(returncode=0)) as run:
            wpr.invoke(Path("wpr.exe"), "owned", ["-stop", "fake.etl"], 9)
        self.assertEqual(run.call_args.args[0], ["wpr.exe", "-stop", "fake.etl", "-instancename", "owned"])
        self.assertEqual(run.call_args.kwargs["timeout"], 9)
        self.assertFalse(run.call_args.kwargs.get("shell", False))


class ProcmonTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.source = Path(tmp.name) / "export.csv"
        self.dest = Path(tmp.name) / "events.csv"
        self.log(["11:59:59.9000000 PM", "00:00:00.0250000", "12:00:00.180 AM"])

    def log(self, times):
        with self.source.open("w", encoding="utf-8-sig", newline="") as f:
            out = csv.writer(f)
            out.writerow(("Time of Day", "PID", "Operation", "Result", "Path", "Detail"))
            out.writerow(("0", "81", "other", "SUCCESS", "PRIVATE", "PRIVATE"))
            for i, ts in enumerate(times):
                out.writerow((ts, 80, "ReadFile" if i != 1 else "=PRIVATE", "SUCCESS", "PRIVATE", "PRIVATE"))

    def convert(self, **kw):
        return procmon.normalize(self.source, self.dest, pid=80, anchor_record=3, anchor_us=120000, **kw)

    def test_midnight_and_100ns_precision_metadata_only(self):
        r = self.convert(check_record=5, check_us=400000)
        self.assertEqual((r["samples"], r["check_residual_us"]), (3, 0))
        self.assertNotIn("PRIVATE", self.dest.read_text())
        with self.dest.open() as f:
            rows = list(csv.DictReader(f))
        self.assertEqual([row["t_us"] for row in rows], ["120000", "245000", "400000"])
        self.assertEqual([row["raw_record"] for row in rows], ["3", "4", "5"])
        self.assertEqual(rows[0]["marker_count"], "2")
        self.assertEqual(rows[0]["check_residual_us"], "0")

    def test_single_marker_and_decimal_comma(self):
        self.log(["0,010", "0,040"])
        r = self.convert()
        self.assertEqual(r["warnings"], ["single_marker"])
        self.assertIn("150000", self.dest.read_text())
        self.assertIn(",1,", self.dest.read_text())

    def test_missing_or_disagreeing_marker_never_creates_output(self):
        for args in ({"check_record": 6, "check_us": 1000000}, {"check_record": 5, "check_us": 9999999},
                     {"check_record": 4}, {"time_col": "PID"}, {"time_col": "Operation"}):
            with self.subTest(opts=args), self.assertRaises(ValueError):
                self.convert(**args)
            self.assertFalse(self.dest.exists())

    def test_same_marker_time_cannot_verify_offset(self):
        self.log(["0.1", "0.1"])
        with self.assertRaises(ValueError):
            self.convert(check_record=4, check_us=140000)

    def test_bad_clock_rejected(self):
        for times in (["01:00:00", "00:59:00"], ["12:10:59", "100.1"], ["NaN"], ["30:22:00"]):
            with self.subTest(times=times), self.assertRaises(ValueError):
                self.log(times)
                self.convert()

    def test_do_not_overwrite_or_mutate_source(self):
        old = self.source.read_bytes()
        self.dest.write_bytes(b"existing")
        with self.assertRaises(FileExistsError):
            self.convert()
        self.assertEqual(self.dest.read_bytes(), b"existing")
        self.assertEqual(self.source.read_bytes(), old)


if __name__ == "__main__":
    unittest.main()
