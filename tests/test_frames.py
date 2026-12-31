"""PresentMon clock conversion, session boundaries and opt-in WARP smoke test."""

import csv
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

HERE = Path(__file__).resolve().parent
ENTRY, = (HERE.parent / "skills").glob("*/scripts/collectors/frames.py")
sys.path.insert(0, str(ENTRY.parents[1]))
from collectors import frames  # noqa: E402

HEADER = "ProcessID,SwapChainAddress,TimeInQPC,MsBetweenPresents"
EXAMPLE = HEADER + "\n25,0x20,120,17.1\n"


class TempRun(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="presentation test ")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.src = self.root / "input.csv"
        self.dst = self.root / "frames.csv"

    def convert(self, data=EXAMPLE, *, encoding="utf-8", pid=25, qpc0=100, qpc_hz=1000):
        self.src.write_text(data, encoding=encoding)
        before = self.src.read_bytes()
        result = frames.normalize(self.src, self.dst, pid=pid, qpc0=qpc0, qpc_hz=qpc_hz)
        self.assertEqual(before, self.src.read_bytes())
        with self.dst.open(encoding="utf-8", newline="") as f:
            return result, list(csv.DictReader(f))


class NormalizeTests(TempRun):
    def test_native_ticks_over_cpu_clock_and_private_fields(self):
        data = HEADER + ",CPUStartQPC,Application,MsCPUBusy,MsGPUTime,MsGPUBusy,MsBetweenDisplayChange\n"
        data += "26,0x1,101,8,90,other.exe,1,1,1,1\n"
        data += "25,0x0020,130,25,120,PRIVATE,8.5,0,NA,24\n"
        result, rows = self.convert(data, encoding="utf-16")
        self.assertEqual(result["usable_frames"], 1)
        self.assertEqual(result["frame_clock"], "present")
        self.assertEqual(result["display_metric"], "between_display_changes")
        self.assertEqual(rows[0], dict(t_us="30000", frame_ms="25.0", pid="25",
                                     swap_chain="0x20", raw_record="3", frame_clock="present",
                                     qpc="130", cpu_busy_ms="8.5", gpu_busy_ms="",
                                     gpu_ms="0.0", display_ms="24.0"))
        self.assertNotIn("PRIVATE", self.dst.read_text(encoding="utf-8"))

    def test_cpu_clock_paired_with_frame_time(self):
        text = ("ProcessID,SwapChainAddress,CPUStartQPC,FrameTime,CPUBusy,GPUBusy,GPUTime,DisplayedTime\n"
                "25,12,102,18,2,1,NA,4.2\n")
        result, rows = self.convert(text, encoding="utf-8-sig")
        self.assertEqual(result["frame_clock"], "cpu_start")
        self.assertEqual(result["display_metric"], "displayed_duration")
        self.assertEqual(rows[0]["frame_ms"], "18.0")
        self.assertEqual(rows[0]["swap_chain"], "0xc")
        self.assertEqual(rows[0]["t_us"], "2000")

    def test_legacy_ticks_and_precision(self):
        origin = 2**54
        text = ("ProcessID,SwapChainAddress,QPCTime,msBetweenPresents\n"
                f"25,0x0,{origin + 1},5\n")
        _, rows = self.convert(text, qpc0=origin, qpc_hz=3)
        self.assertEqual(rows[0]["t_us"], "333333")

    def test_sort_across_chains_and_keep_raw_record_indices(self):
        text = (HEADER + "\n25,0xA,90,20\n25,0xA,190,17\n25,0xB,100,NA\n"
                "25,0xB,125,0\n25,0xB,150,12.25\n")
        result, rows = self.convert(text)
        self.assertEqual([row["raw_record"] for row in rows], ["4", "5", "6", "3"])
        self.assertEqual([row["frame_ms"] for row in rows], ["", "", "12.25", "17.0"])
        self.assertEqual([row["swap_chain"] for row in rows], ["0xb", "0xb", "0xb", "0xa"])
        self.assertEqual(result["warnings"], [
            "before_origin", "missing_frame_intervals", "multiple_swap_chains"])
        self.assertEqual(result["usable_frames"], 2)

    def test_invalid_rows_and_wrong_clocks_never_publish_a_normalized_file(self):
        for data in [
            "", HEADER, HEADER + "\n25,1,120,NA\n", EXAMPLE.replace("25,", "21,"),
            EXAMPLE.replace("120,", "120.0,"), EXAMPLE.replace("120,", "90,"),
            EXAMPLE.replace("TimeInQPC", "TimeInSeconds"),
            EXAMPLE.replace("TimeInQPC", "CPUStartQPC"),
            EXAMPLE.replace("TimeInQPC", "CPUStartQPCTime"),
            EXAMPLE.replace("TimeInQPC", "ProcessID"),
            EXAMPLE.replace("17.1", "-3"), EXAMPLE.replace("17.1", "NaN"),
            EXAMPLE.replace("17.1", "inf"), EXAMPLE.replace("17.1", "private"),
            EXAMPLE.replace("0x20", "=unsafe"), EXAMPLE + "25,0x20,119,17\n",
            EXAMPLE + "25,0x20,123\n",
        ]:
            with self.subTest(data=data), self.assertRaises(ValueError):
                self.convert(data)
            self.assertFalse(self.dst.exists())

    def test_invalid_options_and_preexisting_file(self):
        for params in ({"qpc_hz": 0}, {"pid": False}, {"pid": -1},
                       {"pid": 2**32}, {"qpc0": -1}, {"qpc_hz": 1.23}):
            with self.subTest(params=params), self.assertRaises(ValueError):
                self.convert(**params)
        self.dst.write_bytes(b"keep")
        with self.assertRaises(FileExistsError):
            self.convert()
        self.assertEqual(self.dst.read_bytes(), b"keep")


class LifecycleTests(TempRun):
    def context(self):
        return SimpleNamespace(root=self.root, qpc0=100, qpc_hz=1000,
                               options={"duration": 2, "pid": 25, "startup_timeout": 1},
                               ready=Mock(), warn=Mock(), stop=threading.Event())

    def test_probe_no_exec_no_search_for_bad_explicit_path(self):
        with patch.object(frames.sys, "platform", "win32"), patch.object(subprocess, "run") as run:
            self.assertFalse(frames.doctor({"presentmon": self.root / "absent.exe"})["available"])
            fake = self.root / "test.exe"
            fake.touch()
            self.assertTrue(frames.doctor({"presentmon": fake})["available"])
            for user_path in ("", "PresentMon.exe", r"\\example.invalid\share\PresentMon.exe"):
                with self.subTest(user_path=user_path), patch.object(Path, "resolve") as resolve:
                    self.assertFalse(frames.doctor({"presentmon": user_path})["available"])
                    resolve.assert_not_called()
            run.assert_not_called()

    def test_probe_waits_for_a_complete_first_record(self):
        for codec in ("utf-8", "utf-16"):
            with self.subTest(codec=codec):
                self.src.write_text(HEADER + "\n25,3", encoding=codec)
                self.assertFalse(frames._has_frame(self.src))
                self.src.write_text(EXAMPLE, encoding=codec)
                self.assertTrue(frames._has_frame(self.src))

    def test_help_on_stderr_and_unsupported_binary(self):
        usage = (b"PresentMon 2.6.0\r\n--process_id --qpc_time --output_stdout --no_track_input "
                 b"--timed --terminate_after_timed --terminate_on_proc_exit --session_name "
                 b"--terminate_existing_session")
        with patch.object(subprocess, "run") as stub:
            stub.return_value = SimpleNamespace(returncode=1, stdout=usage)
            self.assertEqual(frames._help(Path("test.exe")), "2.6.0")
            stub.return_value = SimpleNamespace(returncode=0, stdout=usage.replace(b"2.6", b"1.6"))
            with self.assertRaises(RuntimeError):
                frames._help(Path("test.exe"))

    def test_named_capture_and_stop_are_scoped_to_the_same_invocation(self):
        ctx = self.context()
        ctx.ready.side_effect = ctx.stop.set
        process = Mock(returncode=0)
        process.poll.return_value = None

        def launch(args, **kw):
            kw["stdout"].write(EXAMPLE.encode())
            kw["stdout"].flush()
            kw["stderr"].write("warning: ETW buffers lost".encode("utf-16"))
            return process

        with (patch.object(frames.sys, "platform", "win32"),
              patch.object(frames, "_executable", return_value=Path("test.exe")),
              patch.object(frames, "_help", return_value="2.6.0"),
              patch.object(subprocess, "Popen", side_effect=launch) as popen,
              patch.object(subprocess, "run", return_value=SimpleNamespace(returncode=0)) as end):
            result = frames.run(ctx)
        command = popen.call_args.args[0]
        name = command[command.index("--session_name") + 1]
        self.assertRegex(name, r"^tat-[a-f0-9]{32}$")
        self.assertEqual(command[command.index("--process_id") + 1], "25")
        self.assertNotIn("--stop_existing_session", command)
        self.assertNotIn("--restart_as_admin", command)
        self.assertIn("--no_track_input", command)
        self.assertIn("--terminate_after_timed", command)
        self.assertIn("--terminate_on_proc_exit", command)
        self.assertGreater(int(command[command.index("--timed") + 1]), 2)
        self.assertEqual(end.call_args.args[0],
                         ["test.exe", "--session_name", name, "--terminate_existing_session"])
        self.assertEqual(result["files"], ["frames.raw.csv", "frames.csv"])
        ctx.ready.assert_called_once()
        ctx.warn.assert_called_once_with("frame_trace_loss")
        process.terminate.assert_not_called()

    def test_already_cancelled_collector_does_not_spawn(self):
        ctx = self.context()
        ctx.stop.set()
        with (patch.object(frames.sys, "platform", "win32"),
              patch.object(frames, "_executable", return_value=Path("test.exe")),
              patch.object(subprocess, "Popen") as launch,
              self.assertRaisesRegex(RuntimeError, "cancelled")):
            frames.run(ctx)
        launch.assert_not_called()
        self.assertEqual(list(self.root.iterdir()), [])

    def test_no_stop_on_already_exited_process(self):
        proc = Mock()
        proc.poll.return_value = 7
        with patch.object(subprocess, "run") as command:
            frames._stop(proc, Path("test.exe"), "unused")
            command.assert_not_called()

    def test_failed_capture_preserves_original(self):
        ctx = self.context()
        process = Mock(returncode=7)
        process.poll.return_value = 7
        with (patch.object(frames.sys, "platform", "win32"),
              patch.object(frames, "_executable", return_value=Path("test.exe")),
              patch.object(frames, "_help", return_value="2.6.0"),
              patch.object(subprocess, "Popen", return_value=process),
              self.assertRaisesRegex(RuntimeError, "early")):
            frames.run(ctx)
        self.assertTrue((self.root / "frames.raw.csv").exists())
        self.assertFalse(self.dst.exists())
        ctx.ready.assert_not_called()


if __name__ == "__main__":
    unittest.main()
