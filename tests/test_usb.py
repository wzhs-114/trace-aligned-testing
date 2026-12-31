"""Synthetic Windows USB notification and teardown races. No device calls."""

import csv
import itertools
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

SCRIPTS, = (Path(__file__).resolve().parents[1] / "skills").glob("*/scripts")
sys.path.insert(0, str(SCRIPTS))
from collectors import usb  # noqa: E402

PAD = "USB#VID_054C&PID_0CE6#PRIVATE"
OTHER = "USB#VID_BEEF&PID_CAFE#UNRELATED"


class Interfaces:
    def __init__(self, initial, early=()):
        self.initial = initial
        self.early = early
        self.closed = False

    def subscribe(self, callback):
        self.emit = callback

    def snapshot(self):
        for pair in self.early:
            self.emit(*pair)
        return self.initial

    def close(self):
        self.closed = True
        self.emit("removed", PAD)  # A callback arriving during teardown must be ignored.


class UsbWatch(unittest.TestCase):
    def watch(self, backend, *, target=None, events=()):
        with tempfile.TemporaryDirectory() as tmp, patch.object(usb, "_Interfaces", return_value=backend):
            stop = threading.Event()
            warnings = []

            def ready():
                for event in events:
                    backend.emit(*event)
                stop.set()
                backend.emit("removed", PAD)

            ctx = SimpleNamespace(root=Path(tmp), options={"usb_id": target}, warn=warnings.append,
                                  ready=ready, elapsed_us=itertools.count(10, 10).__next__, stop=stop)
            result = usb.run(ctx)
            self.assertTrue(backend.closed)
            with (ctx.root / "usb.csv").open(encoding="utf-8") as f:
                rows = list(csv.DictReader(f))
            ticks = [int(r["t_us"]) for r in rows]
            self.assertEqual(ticks, sorted(ticks))
            self.assertEqual(rows[0]["event"], "watch_start")
            self.assertEqual(rows[-1]["event"], "watch_stop")
            self.assertNotIn("private", str(rows).lower())
            self.assertNotIn("unrelated", str(rows).lower())
            self.assertNotIn("beef", str(rows).lower())
            return rows[1:-1], result, warnings

    def test_unfiltered_rows_have_no_stable_device_identity(self):
        rows, result, _ = self.watch(Interfaces([PAD, OTHER]), events=[("removed", PAD.lower())])
        self.assertEqual([r["vid_pid"] for r in rows], ["", "", ""])
        self.assertEqual([r["device"] for r in rows], ["usb-1", "usb-2", "usb-1"])
        self.assertEqual((result["devices_seen"], result["present_at_end"]), (2, 1))

    def test_target_filters_both_initial_membership_and_callbacks(self):
        rows, result, _ = self.watch(Interfaces([PAD, OTHER]), target="054C:0CE6",
                                     events=[("removed", OTHER), ("removed", PAD), ("arrived", PAD)])
        self.assertEqual([r["event"] for r in rows], ["initial", "removed", "arrived"])
        self.assertTrue(all(r["vid_pid"] == "054c:0ce6" for r in rows))
        self.assertEqual((result["devices_seen"], result["transitions"]), (1, 2))

    def test_arrival_during_snapshot_has_no_backdated_initial_membership(self):
        rows, result, warnings = self.watch(Interfaces([PAD, OTHER], [("arrived", PAD.lower())]))
        self.assertEqual([(r["device"], r["event"]) for r in rows],
                         [("usb-1", "arrived"), ("usb-2", "initial")])
        self.assertEqual(result["present_at_end"], 2)
        self.assertIn("usb_changed_during_inventory", warnings)

    def test_removal_during_snapshot_beats_stale_inventory(self):
        rows, result, _ = self.watch(Interfaces([PAD], [("removed", PAD)]))
        self.assertEqual([r["event"] for r in rows], ["removed"])
        self.assertEqual(result["present_at_end"], 0)

    def test_empty_filtered_run_warns_instead_of_claiming_stability(self):
        rows, _, warnings = self.watch(Interfaces([OTHER]), target="054c:0ce6")
        self.assertFalse(rows)
        self.assertIn("usb_target_not_observed", warnings)

    def test_multiple_units_of_same_model_are_ambiguous(self):
        rows, result, warnings = self.watch(Interfaces([PAD, PAD + "-second"]), target="054c:0ce6")
        self.assertEqual(len(rows), 2)
        self.assertEqual(result["present_at_end"], 2)
        self.assertIn("usb_multiple_matching_interfaces", warnings)

    def test_invalid_selector_rejected_before_enumeration(self):
        with patch.object(usb, "_Interfaces") as backend, self.assertRaises(ValueError):
            usb.doctor({"usb_id": "unrelated serial"})
        backend.assert_not_called()


if __name__ == "__main__":
    unittest.main()
