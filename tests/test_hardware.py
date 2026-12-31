"""MAHM v2 fixtures with synthetic data only. No live monitor is required."""

import csv
import itertools
import mmap
import os
from pathlib import Path
import struct
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills/trace-aligned-testing/scripts"))
from collectors import hardware  # noqa: E402


def fixture(*entries, magic=0x4D41484D, version=0x20000, count=None, poll=1200):
    # Deliberately padded entries exercise the advertised ABI stride.
    data = bytearray(40 + len(entries) * 1340)
    n = len(entries) if count is None else count
    struct.pack_into("<8I", data, 0, magic, version, 40, n, 1340, poll, 0, 0)
    for i, (source, unit, value, index) in enumerate(entries):
        start = 40 + i * 1340
        struct.pack_into("<260s260s", data, start, b"PRIVATE", unit)
        struct.pack_into("<f12xII", data, start + 1300, value, index, source)
    return bytes(data)


TEMP = (0x00, b"\xb0C", 52.5, 1)
CLOCK = (0x20, b"MHz", 1234, 1)
CPU = (0x90, b"%", 0, 0xFFFFFFFF)


class HardwareTests(unittest.TestCase):
    def test_scope_slot_units_and_zero(self):
        data = fixture(TEMP, CLOCK, CPU, (0xFF, b"unknown", 10, 0), (0x80, b"F", 110, 0))
        age, sensors = hardware._decode(data, 1202.8)
        self.assertEqual(age, 2)
        self.assertEqual(sensors, [(1, 0, "gpu_temp_c", "C", 52.5),
                                   (1, 1, "gpu_clock_mhz", "MHz", 1234.0),
                                   (None, 2, "cpu_load_percent", "%", 0)])
        self.assertNotIn("PRIVATE", str(sensors))

    def test_corrupt_stale_deallocated_and_unknown_layouts(self):
        for data in (b"", fixture(), fixture(TEMP)[:-1], fixture(TEMP, magic=0xDEAD),
                     fixture(TEMP, poll=1189), fixture(TEMP, poll=1202),
                     fixture(TEMP, count=0xFFFFFFFF), fixture(TEMP, version=0x30000),
                     fixture((0xFFF, b"unknown", 20, 0))):
            with self.subTest(size=len(data)), self.assertRaises(ValueError):
                hardware._decode(data, 1200)

    def test_missing_data_sentinels(self):
        for value in (float("nan"), float("inf"), 3.4028234663852886e38):
            data = fixture((0x61, b"W", value, 0))
            self.assertIsNone(hardware._decode(data, 1200)[1][0][-1])
            with patch.object(hardware, "_read", return_value=data), patch.object(
                    hardware.time, "time", return_value=1200):
                self.assertFalse(hardware.doctor({"hardware_source": "afterburner"})["available"])

    @unittest.skipUnless(os.name == "nt", "Windows file mappings")
    def test_temporary_windows_read_only_mapping(self):
        name = "qa-probe-" + uuid.uuid4().hex
        data = fixture(TEMP, CLOCK)
        with self.assertRaises(RuntimeError):
            hardware._read(name)
        with mmap.mmap(-1, len(data), tagname=name) as memory:
            memory[:] = data
            self.assertEqual(hardware._read(name), data)
            self.assertEqual(memory[:], data)
        with self.assertRaises(RuntimeError):
            hardware._read(name)

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.ctx = SimpleNamespace(root=Path(tmp.name), ready=Mock(), stop=Mock(), warn=Mock(),
                                   options={"hardware_source": "afterburner"},
                                   elapsed_us=itertools.count(1000, 10).__next__)
        self.ctx.stop.is_set.side_effect = [False, False, True]
        self.path = self.ctx.root / "hardware.csv"

    def test_session_preserves_unknowns_and_protects_prior_file(self):
        data = [fixture(TEMP, CPU), fixture(TEMP, (0x90, b"%", float("nan"), 0xFFFFFFFF))]
        with patch.object(hardware, "_read", side_effect=data), patch.object(
                hardware.time, "time", return_value=1200):
            result = hardware.run(self.ctx)
            raw = self.path.read_bytes()
            with self.assertRaises(FileExistsError):
                hardware.run(self.ctx)
        self.assertEqual(raw, self.path.read_bytes())
        self.assertNotIn(b"PRIVATE", raw)
        self.ctx.ready.assert_called_once_with()
        self.ctx.warn.assert_called_once_with("hardware_metrics_incomplete")
        self.assertEqual((result["samples"], result["polls"], result["missing"]), (4, 2, 1))
        with self.path.open(encoding="utf-8", newline="") as stream:
            rows = list(csv.DictReader(stream))
        self.assertEqual(rows[0]["t_us"], "1005")
        self.assertEqual(rows[1]["value"], "0.0")
        self.assertEqual(rows[3]["value"], "")

    def test_sensor_layout_change_leaves_first_record(self):
        with patch.object(hardware, "_read", side_effect=[fixture(TEMP), fixture(CLOCK)]), \
                patch.object(hardware.time, "time", return_value=1200):
            with self.assertRaisesRegex(RuntimeError, "selection changed"):
                hardware.run(self.ctx)
        self.assertEqual(len(self.path.read_text(encoding="utf-8").splitlines()), 2)


if __name__ == "__main__":
    unittest.main()
