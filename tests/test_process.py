"""Target process and PDH tests. The only live target is this test interpreter."""

import csv
import itertools
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills/trace-aligned-testing/scripts"))
from collectors import process  # noqa: E402


def snapshot(us, ticks, read, written):
    return process._Snapshot(us, ticks, 1280, 512, read, written)


class ProcessTests(unittest.TestCase):
    def test_rates_use_actual_intervals_and_cpu_capacity(self):
        first = snapshot(150, 20, 100, 300)
        self.assertEqual(process._deltas(None, first, 4), (None,) * 4)
        second = snapshot(1000150, 10000020, 123, 300)
        self.assertEqual(process._deltas(first, second, 4), (1000000, 25.0, 23, 0))
        with self.assertRaises(RuntimeError):
            process._deltas(first, first, 4)

    def test_missing_or_reset_counters_cannot_be_zero(self):
        a = snapshot(100, 30, 300, None)
        b = snapshot(200, 0, 200, 0)
        self.assertEqual(process._deltas(a, b, 1), (100, None, None, None))

    def test_gpu_scope_aggregation_and_valid_zero(self):
        readings = [("pid_12_luid_a", 0, 0), ("pid_120_luid_a", 0, 1000)]
        self.assertEqual(process._reduce_gpu(readings, 12, False), 0)
        self.assertIsNone(process._reduce_gpu(readings, 1, False))
        self.assertEqual(process._reduce_gpu(readings + [("pid_12_luid_b", 1, 40)], 12, False), 40)
        for status, value in ((3, 1), (0, float("nan")), (0, -1), (0, float("inf"))):
            self.assertIsNone(process._reduce_gpu(readings + [("pid_12_luid_b", status, value)],
                                                  12, False))
        engines = [("pid_7_engtype_3D", 1, 32), ("pid_7_engtype_Copy", 0, 90),
                   ("pid_7_engtype_High Priority 3D", 0, 53.75)]
        self.assertEqual(process._reduce_gpu(engines, 7, True), 53.75)

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.ctx = SimpleNamespace(root=Path(tmp.name), ready=Mock(), stop=Mock(),
                                   options={"pid": os.getpid(), "gpu": False, "interval": 0.5},
                                   elapsed_us=itertools.count(1000, 100).__next__, warn=Mock())
        self.ctx.stop.is_set.side_effect = [False, False, True]
        self.path = self.ctx.root / "process.csv"

    def rows(self):
        with self.path.open(encoding="utf-8", newline="") as stream:
            return list(csv.DictReader(stream))

    def test_baseline_only_keeps_memory_without_claiming_rates(self):
        self.ctx.options["gpu"] = True
        self.ctx.stop.is_set.side_effect = [False, True]
        with patch.object(process, "_Target") as open_target, patch.object(process, "_Gpu") as gpu:
            target = open_target.return_value
            target.cpus = 4
            target.read.return_value = snapshot(1050, 100, 40, 120)
            gpu.return_value.sample.return_value = (512, 256, None)
            result = process.run(self.ctx)
        self.ctx.ready.assert_called_once_with()
        self.ctx.warn.assert_called_once_with("no_rate_sample")
        target.close.assert_called_once_with()
        gpu.return_value.close.assert_called_once_with()
        self.assertEqual(result["samples"], 1)
        first, = self.rows()
        self.assertEqual(first["working_set_bytes"], "1280")
        self.assertEqual(first["private_bytes"], "512")
        self.assertEqual(first["gpu_dedicated_bytes"], "512")
        for key in ("window_us", "cpu_percent", "io_read_bytes", "io_write_bytes", "gpu_3d_percent"):
            self.assertEqual(first[key], "")

    def test_two_reads_and_no_gpu_probe_when_disabled(self):
        with patch.object(process, "_Target") as open_target, patch.object(process, "_Gpu") as gpu:
            target = open_target.return_value
            target.cpus = 4
            target.read.side_effect = [snapshot(1020, 0, 4, 5), snapshot(1220, 800, 4, 8)]
            result = process.run(self.ctx)
        self.ctx.ready.assert_called_once_with()
        target.close.assert_called_once_with()
        gpu.assert_not_called()
        self.ctx.warn.assert_not_called()
        self.assertEqual(result["samples"], 2)
        rows = self.rows()
        self.assertEqual(rows[0]["cpu_percent"], "")
        self.assertEqual(rows[0]["io_read_bytes"], "")
        self.assertEqual(rows[0]["io_write_bytes"], "")
        self.assertEqual(rows[1]["window_us"], "200")
        self.assertEqual(rows[1]["cpu_percent"], "10.0")
        self.assertEqual(rows[1]["io_read_bytes"], "0")
        self.assertEqual(rows[1]["io_write_bytes"], "3")
        self.assertEqual(rows[1]["gpu_dedicated_bytes"], "")

    def test_missing_gpu_backend_is_optional_and_existing_file_is_safe(self):
        self.ctx.options["gpu"] = True
        with patch.object(process, "_Target") as open_target, patch.object(
                process, "_Gpu", side_effect=OSError):
            target = open_target.return_value
            target.cpus = 1
            target.read.side_effect = [snapshot(1070, 12, 0, 0), snapshot(1270, 12, 0, 0)]
            process.run(self.ctx)
            saved = self.path.read_bytes()
            with self.assertRaises(FileExistsError):
                process.run(self.ctx)
            self.assertEqual(self.path.read_bytes(), saved)
        self.ctx.warn.assert_called_with("gpu_backend_unavailable")

    def test_target_exit_preserves_first_sample(self):
        with patch.object(process, "_Target") as open_target:
            target = open_target.return_value
            target.read.side_effect = [snapshot(1070, 0, 0, 0), RuntimeError("target exited")]
            with self.assertRaises(RuntimeError):
                process.run(self.ctx)
            self.assertEqual(len(self.rows()), 1)
            target.close.assert_called_once_with()

    @unittest.skipUnless(os.name == "nt", "Windows APIs")
    def test_self_process_real_counters_without_gpu(self):
        self.assertTrue(process.doctor({})["requires_pid"])
        self.assertFalse(process.doctor({"pid": 0})["available"])
        self.assertTrue(process.doctor(self.ctx.options)["available"])
        result = process.run(self.ctx)
        self.assertGreaterEqual(result["logical_cpus"], 1)
        first, second = self.rows()
        self.assertGreater(int(first["working_set_bytes"]), 0)
        self.assertGreaterEqual(float(second["cpu_percent"]), 0)


if __name__ == "__main__":
    unittest.main()
