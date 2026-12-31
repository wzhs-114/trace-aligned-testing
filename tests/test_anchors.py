"""Exercise the sampler boundary with synthetic time and a fake OBS callback."""

import io
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT, = (ROOT / "skills").glob("*/scripts/anchors.py")
sys.path.insert(0, str(SCRIPT.parent))
from anchors import AnchorLog, SegmentEnded  # noqa: E402
import align  # noqa: E402


def status(ms, **changes):
    return {"outputActive": True, "outputPaused": False, "outputDuration": ms, **changes}


class AdapterTests(unittest.TestCase):
    def test_capture_and_replay_share_the_sampler_origin(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "clock.csv"
            origin = 800_000_000_000
            ticks = iter(origin + x * 1000 for x in (500, 900, 109800, 110200, 210000, 210000))
            with path.open("x", encoding="utf-8", newline="") as stream:
                probes = AnchorLog(stream, origin, ticks.__next__)
                for ms in (0, 100, 200):
                    self.assertEqual(probes.poll(lambda: status(ms)), ms)
            clock = align.read_clock(path, duration_s=1)
            self.assertEqual((clock.zero_us, clock.max_rtt_us), (10000, 400))
            self.assertEqual(clock.startup_zeros, 1)
            self.assertEqual(clock.warnings, [])
            events = Path(tmp) / "events.csv"
            events.write_text("t_s\n0.180\n", encoding="utf-8")
            self.assertEqual(align.review(clock, events)["events"][0]["video_s"], 0.17)

    def test_drop_pause_inactive_or_invalid_status_seals_segment(self):
        for reply in (status(5), status(60, outputPaused=True), status(60, outputActive=False),
                      status("60"), status(True), {}, status(None)):
            with self.subTest(reply=reply):
                output = io.StringIO()
                probes = AnchorLog(output, 0, iter([1000, 2000, 3000, 4000]).__next__)
                probes.poll(lambda: status(10))
                saved = output.getvalue()
                with self.assertRaises(SegmentEnded):
                    probes.poll(lambda: reply)
                with self.assertRaises(SegmentEnded):
                    probes.poll(lambda: self.fail("no more queries after interruption"))
                self.assertEqual(output.getvalue(), saved)

    def test_callback_timeout_preserves_prior_rows_and_original_error(self):
        def failed_call():
            raise TimeoutError("test")

        output = io.StringIO()
        probes = AnchorLog(output, 0, iter([1000, 3000, 4000]).__next__)
        probes.poll(lambda: status(1, private="do not write this"))
        with self.assertRaises(TimeoutError):
            probes.poll(failed_call)
        self.assertEqual(output.getvalue().splitlines(), ["mid_us,obs_ms,rtt_us", "2,1,2"])
        with self.assertRaises(SegmentEnded):
            probes.poll(failed_call)

    def test_output_rotation_during_callback(self):
        output = io.StringIO()
        probes = AnchorLog(output, 0)

        def rotated():
            probes.seal()
            return status(2000)

        with self.assertRaises(SegmentEnded):
            probes.poll(rotated)
        self.assertEqual(len(output.getvalue().splitlines()), 1)

    def test_wrong_clock_origin_or_backwards_timer(self):
        for ticks in ([1000, 2000], [4000, 3000]):
            probes = AnchorLog(io.StringIO(), 3000, iter(ticks).__next__)
            with self.assertRaises(SegmentEnded):
                probes.poll(lambda: status(10))

    def test_refuse_accidental_append(self):
        output = io.StringIO()
        output.write("keep")
        with self.assertRaises(ValueError):
            AnchorLog(output, 0)
        self.assertEqual(output.getvalue(), "keep")


if __name__ == "__main__":
    unittest.main()
