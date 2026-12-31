"""No mixer writes, PCM or real audio calls in the unit suite."""

from contextlib import nullcontext
import csv
from pathlib import Path
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

SCRIPTS, = (Path(__file__).resolve().parents[1] / "skills").glob("*/scripts")
sys.path.insert(0, str(SCRIPTS))
from collectors import audio
from core import session


class FakeMeter:
    def __init__(self, peak=0, volume=.5, muted=False):
        self.peak, self.volume, self.muted = peak, volume, muted

    def GetPeakValue(self):
        return self.peak

    def GetMasterVolume(self):
        return self.volume

    def GetMute(self):
        return self.muted

    def SetMasterVolume(self, *_):
        raise AssertionError("unexpected volume change")

    def SetMute(self, *_):
        raise AssertionError("unexpected mute change")


class MeterTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.warnings = []
        started = threading.Event()
        self.ctx = SimpleNamespace(root=self.folder, warn=self.warnings.append, stop=threading.Event(),
                                   started=started, ready=started.set, elapsed_us=lambda: 0,
                                   options={"pid": 101, "allow_audio": True, "audio_interval": .005})

    def test_guarded_before_probe_and_missing_pid(self):
        opts = dict(duration=1, interval=1, obs_interval=.1, startup_timeout=1)
        for name, flags in (("audio", {}), ("haptics", {}), ("audio", {"allow_audio": True}),
                            ("audio", {"pid": 1, "allow_audio": True, "audio_interval": 0}),
                            ("haptics", {"allow_haptics": True, "usb_id": "054c:0ce6"})):
            with self.subTest(name=name, flags=flags), self.assertRaises(ValueError):
                session.record(self.folder / "run", [name], {**opts, **flags},
                               loader=Mock(side_effect=AssertionError))
        self.assertFalse((self.folder / "run").exists())
        with patch.object(audio.process, "_Target", side_effect=AssertionError):
            self.ctx.options["allow_audio"] = False
            with self.assertRaises(PermissionError):
                audio.run(self.ctx)

    def test_peak_is_independent_from_mute_or_volume(self):
        mixer = FakeMeter(0, 0, True)
        self.assertEqual(audio._read(mixer, mixer, self.ctx.warn), (0, 1, 0))
        self.assertEqual(audio._read(mixer, None, self.ctx.warn), (0, 1, None))
        self.assertEqual(audio._read(None, mixer, self.ctx.warn), (None, None, 0))
        self.assertIn("audio_peak_unavailable", self.warnings)
        self.assertIn("audio_mixer_unavailable", self.warnings)
        mixer.peak = 1.102
        self.assertEqual(audio._read(mixer, mixer, self.ctx.warn), (0, 1, 1.102))
        self.assertIn("audio_peak_above_one", self.warnings)
        mixer.volume = 1.1
        for value in (-.2, float("inf"), float("nan")):
            mixer.peak = value
            self.assertEqual(audio._read(mixer, mixer, self.ctx.warn), (None, None, None))

    def test_shared_session_hresult_is_not_a_pid_match(self):
        def ctl(status, owner):
            def check(pointer):
                pointer._obj.value = owner
                return status
            return SimpleNamespace(_IAudioSessionControl2__com_GetProcessId=check)
        self.assertTrue(audio._single_owner(ctl(0, 42), 42))
        self.assertFalse(audio._single_owner(ctl(0x0889000D, 42), 42))
        self.assertFalse(audio._single_owner(ctl(0, 43), 42))
        self.assertFalse(audio._single_owner(SimpleNamespace(), 42))

    def test_game_profile_filters_by_creation_time_role_and_group(self):
        meter = FakeMeter()
        def row(group, role, profile="endfield"):
            return SimpleNamespace(group=group, profile=profile, key="PRIVATE", created=5.0,
                                   role=role, active=True, control=meter, meter=meter)
        sessions = [row((101, 1.), "game"), row((101, 1.), "web"), row((101, 3.), "web"),
                    row((102, 1.), "web"), row((101, 1.), "web", "arknights"),
                    row((101, 1.), "renderer")]
        backend = SimpleNamespace(scan=lambda: sessions, last_errors=[], roles={101: (101, 1., "game")})
        api = SimpleNamespace(audio_link=SimpleNamespace(WindowsBackend=Mock(return_value=backend)))
        with patch.object(audio.providers, "load", return_value=api):
            scan = audio._profiled(101, "endfield", {}, self.ctx.warn)
            self.assertEqual([x[1] for x in scan()], ["game", "web"])
            api.audio_link.WindowsBackend.assert_called_once_with(profile="endfield", metering=True)
            backend.roles.clear()
            with self.assertRaises(RuntimeError):
                scan()

    def test_numeric_only_export_preserves_disappearance_and_zero(self):
        meter = FakeMeter(0, 0, True)
        item = (("PRIVATE-ENDPOINT", "PRIVATE-KEY"), "target", True, meter, meter)
        frames = iter([[item], [], [item]])
        stamps = iter([0, 5, 10, 6000, 6010, 6020, 12000, 12010, 12020, 18000])
        self.ctx.elapsed_us = lambda: next(stamps)

        def inventory():
            try:
                return next(frames)
            except StopIteration:
                self.ctx.stop.set()
                return []

        result = audio._sample(self.ctx, lambda: None, inventory)
        path = self.folder / "audio.csv"
        self.assertNotIn("PRIVATE", path.read_text())
        self.assertNotIn("PRIVATE", str(result))
        self.assertEqual((result["sessions"], result["samples"], result["removals"]), (1, 2, 1))
        with path.open() as f:
            rows = list(csv.DictReader(f))
        self.assertEqual([r["present"] for r in rows], ["1", "0", "1"])
        self.assertEqual([r["peak"] for r in rows], ["0.0", "", "0.0"])
        self.assertTrue(self.ctx.started.is_set())

    def test_no_reading_after_expired_inventory(self):
        inv = audio._Inventory(self.ctx, 101, "pid")
        inv.ready.set()
        inv.latest = (time.monotonic() - 3, [object()])
        with self.assertRaises(RuntimeError):
            inv.get()
        self.assertIn("audio_inventory_stale", self.warnings)

    def test_inventory_error_is_sanitized_and_thread_closes(self):
        with patch.object(audio, "_apartment", return_value=nullcontext()), \
                patch.object(audio, "_direct", side_effect=OSError("PRIVATE")):
            with audio._Inventory(self.ctx, 101, "pid") as inv:
                with self.assertRaises(RuntimeError) as raised:
                    inv.get()
                self.assertNotIn("PRIVATE", str(raised.exception))
        self.assertFalse(inv.thread.is_alive())

    def test_doctor_does_not_touch_meters(self):
        with patch.object(audio.sys, "platform", "win32"), patch.object(audio, "find_spec", return_value=None), \
                patch.object(audio, "_direct", side_effect=AssertionError):
            probe = audio.doctor({})
            self.assertFalse(probe["available"])
            self.assertIn("pycaw", probe["detail"])


if __name__ == "__main__":
    unittest.main()
