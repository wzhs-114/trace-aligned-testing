"""Synthetic loopback packets with independently controlled QPC and observation times."""

from contextlib import nullcontext
import csv
import json
from pathlib import Path
import sys
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

SCRIPTS, = (Path(__file__).resolve().parents[1] / "skills").glob("*/scripts")
sys.path.insert(0, str(SCRIPTS))
from collectors import haptics
from core.controller import review_controller
from core.review import report

FREQUENCY = 3_000_000
ORIGIN = 3 * 2**53
EPOCH = 10 * 2**53


def packet(us=100_000, *, pos=0, flags=0, sound=True, frames=480):
    return SimpleNamespace(qpc_100ns=EPOCH + us * 10, device_position=pos, flags=flags, frames=frames,
                           payload=(b"\x01" if sound else b"\0") * frames * 8)


class HapticTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.warnings = []
        self.ctx = SimpleNamespace(root=self.root, options={"allow_haptics": True}, ready=Mock(),
                                   stop=threading.Event(), warn=self.warnings.append, elapsed_us=lambda: 900000,
                                   qpc0=ORIGIN, qpc_hz=FREQUENCY)
        self.fmt = SimpleNamespace(rate=48000, block_align=8, require_haptics_layout=Mock())

        def decode(payload, fmt):
            return b"DISCARD", (0.1, 0.3) if payload[0] else (0, 0), (0, 0)

        self.engine = SimpleNamespace(signals=SimpleNamespace(extract_haptics=decode))

    def stream(self, packets):
        def generate():
            yield from packets
            self.ctx.stop.set()
        return SimpleNamespace(fmt=self.fmt, packets=generate)

    def record(self, *packets):
        return haptics._record(self.ctx, self.engine, self.stream(packets))

    def manifest(self, **fields):
        data = {"schema": 1, "state": "complete", "requested": ["haptics"],
                "measurement": {"start_us": 95000, "end_us": 159000},
                "collectors": {"haptics": {"state": "stopped", "sample_rate_hz": 48000}}}
        path = self.root / "session.json"
        path.write_text(json.dumps(dict(data, **fields)), encoding="utf-8")

    def test_two_clocks_above_float_integer_precision_and_no_pcm(self):
        result = self.record(packet(99999, flags=2, sound=False), packet(109999, pos=480),
                             packet(119999, pos=960), packet(129999, pos=1440, flags=1))
        self.assertEqual((result["samples"], result["nonzero_packets"]), (4, 3))
        self.assertIn("haptic_discontinuity", self.warnings)
        self.assertEqual([f.name for f in self.root.iterdir()], ["haptics_blocks.csv"])
        with (self.root / "haptics_blocks.csv").open() as f:
            data = list(csv.DictReader(f))
        self.assertEqual([int(v["t_us"]) for v in data], [99999, 109999, 119999, 129999])
        self.assertEqual(float(data[1]["left_peak"]), .3)
        self.assertNotIn("DISCARD", str(data))
        self.manifest()
        r = report(self.root)
        self.assertEqual(r["haptics"]["nonzero_blocks"], 3)
        self.assertEqual([e["record"] for e in r["windows"][0]["events"]], [3, 5])
        self.assertEqual(r["windows"][0]["context"]["haptics_blocks.csv"]["rows"], 4)
        self.assertEqual(r["windows"][0]["haptic_coverage"]["observed_us"], 40000)

    def test_timing_errors_and_edge_blocks_do_not_create_activity(self):
        result = self.record(packet(-5), packet(90000), packet(100000, flags=4),
                             packet(110000, sound=False, flags=2), packet(150000, pos=940))
        self.assertEqual((result["samples"], result["omitted"]), (3, 2))
        self.assertIn("haptic_position_gap", self.warnings)
        self.manifest()
        r = report(self.root)
        self.assertEqual(r["events"], 0)
        self.assertEqual(r["haptics"]["valid_blocks"], 1)
        self.assertIn("haptic_coverage_incomplete", r["warnings"])
        self.assertIn("no_nonzero_haptic_blocks_in_measurement", r["warnings"])

    def test_qpc_drift_disconnects_haptics_in_both_reports(self):
        self.record(packet())
        self.manifest(warnings=["qpc_clock_shift"])
        (self.root / "input.csv").write_text("t_us,seq,buttons\n96000,1,\n100000,2,cross\n")
        result = report(self.root)
        self.assertFalse(result["haptics"]["linked"])
        self.assertEqual(result["events"], 0)
        pad = review_controller(self.root)
        self.assertIn("haptics_not_linked", pad["warnings"])
        self.assertIsNone(pad["events"][0]["nearby_haptics"])

    def test_missing_packet_is_not_silence(self):
        self.assertEqual(self.record()["samples"], 0)
        self.assertIn("haptic_no_timed_packets", self.warnings)
        self.manifest()
        output = report(self.root)
        self.assertIn("no_haptic_blocks_in_measurement", output["warnings"])

    def test_bad_clock_retains_previous_rows(self):
        with self.assertRaises(ValueError):
            self.record(packet(), packet(90000))
        self.assertIn("haptic_clock_unreliable", self.warnings)
        self.assertEqual(len((self.root / "haptics_blocks.csv").read_text().splitlines()), 2)

    def test_no_contradictory_silent_packets(self):
        with self.assertRaises(ValueError):
            self.record(packet(flags=2))
        self.assertIn("haptic_levels_invalid", self.warnings)

    def test_invalid_payload_is_rejected(self):
        p = packet()
        p.payload = b"short"
        with self.assertRaises(ValueError):
            self.record(p)

    def test_no_device_access_before_consent_or_after_cancel(self):
        with patch.object(haptics.providers, "load", side_effect=AssertionError):
            self.ctx.options.clear()
            with self.assertRaises(PermissionError):
                haptics.run(self.ctx)
            self.ctx.options["allow_haptics"] = True
            self.ctx.stop.set()
            with self.assertRaises(RuntimeError):
                haptics.run(self.ctx)

    def test_only_a_unique_verified_endpoint_can_be_opened(self):
        self.engine.wasapi = api = Mock()
        api.inspect_format.return_value = self.fmt
        with patch.object(haptics.sys, "platform", "win32"), \
                patch.object(haptics.providers, "load", return_value=self.engine), \
                patch.object(haptics.providers, "status", side_effect=lambda *_: {"available": True}):
            for endpoints in ([], [1, 2]):
                api.render_endpoints.side_effect = lambda: nullcontext(endpoints)
                self.assertFalse(haptics.doctor({})["available"])
                with self.assertRaises(ValueError):
                    haptics.run(self.ctx)
            api.render_endpoints.side_effect = lambda: nullcontext([42])
            self.fmt.require_haptics_layout.side_effect = ValueError
            self.assertFalse(haptics.doctor({})["available"])
            with self.assertRaises(ValueError):
                haptics.run(self.ctx)
            self.fmt.require_haptics_layout.side_effect = None
            self.assertTrue(haptics.doctor({})["available"])
            api.loopback.assert_not_called()
            api.loopback.return_value = nullcontext(self.stream([packet()]))
            self.assertEqual(haptics.run(self.ctx)["samples"], 1)
            api.loopback.assert_called_once_with(42)
        self.ctx.ready.assert_called_once()

    def test_preflight_keeps_com_objects_off_the_callers_thread(self):
        owner = threading.get_ident()
        seen = []

        def probe(options):
            seen.append(threading.get_ident())
            return None

        with patch.object(haptics.sys, "platform", "win32"), \
                patch.object(haptics.providers, "status", return_value={"available": True}), \
                patch.object(haptics, "_probe_endpoint", side_effect=probe):
            self.assertTrue(haptics.doctor({})["available"])
        self.assertEqual(len(seen), 1)
        self.assertNotEqual(seen[0], owner)


if __name__ == "__main__":
    unittest.main()
