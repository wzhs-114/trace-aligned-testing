"""Synthetic USB metadata only. No Windows trace is started by these tests."""

import csv
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

HERE = Path(__file__).resolve().parent
ENTRY, = (HERE.parent / "skills").glob("*/scripts/collectors/usbtrace.py")
sys.path.insert(0, str(ENTRY.parents[1]))
from collectors import usbtrace  # noqa: E402


class UsbTrace(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="usb mock ")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.ctx = SimpleNamespace(
            root=self.root, options={"allow_system_trace": True, "duration": 10},
            elapsed_us=Mock(side_effect=[100, 10_500_000]), utc_ns=1_700_000_000_000_000_000,
            ready=Mock(), warn=Mock(), stop=Mock(),
        )
        self.ctx.stop.is_set.return_value = False
        self.ctx.stop.wait.return_value = True
        self.tools = (Path("logman.exe"), Path("powershell.exe"))
        self.capability = {"available": True, "providers": list(usbtrace._PROVIDERS)}
        self.invocations = []
        self.source = self.root / "usb.etl"
        self.dest = self.root / "usbtrace.csv"

    def metadata(self, us, event=21, opcode=2, provider="UCX"):
        ticks = usbtrace._EPOCH + self.ctx.utc_ns // 100 + us * 10
        guid = usbtrace._PROVIDERS.get(provider, provider)
        return f"{ticks},{guid},{event},{opcode}\r\n".encode("ascii")

    def fake_call(self, tool, *args, **kwargs):
        self.invocations.append((tool, *args))
        if tool == self.tools[1]:
            return self.metadata(3045) + self.metadata(1234, event=20, opcode=1)
        if args[0] == "stop":
            self.source.write_bytes(b"synthetic placeholder")
        return b""

    def collect(self, invoke=None, residual_ns=0):
        wall = self.ctx.utc_ns + 10_500_000_000 + residual_ns
        with (patch.object(usbtrace, "doctor", return_value=self.capability),
              patch.object(usbtrace, "_tools", return_value=self.tools),
              patch.object(usbtrace, "_invoke", side_effect=invoke or self.fake_call),
              patch.object(usbtrace.time, "time_ns", return_value=wall)):
            return usbtrace.run(self.ctx)

    def test_requires_permission_even_if_elevated(self):
        for value in (False, 1, "true", None):
            self.ctx.options["allow_system_trace"] = value
            with self.assertRaises(PermissionError):
                self.collect()
        self.assertEqual(self.invocations, [])
        self.assertEqual(list(self.root.iterdir()), [])

    def test_probe_only_accepts_matching_guid_and_exact_header_mask(self):
        ucx = usbtrace._PROVIDERS["UCX"]
        with patch.object(usbtrace, "_invoke", side_effect=[
            b"unrelated provider\n0x40 HeadersBusTrace\n",
            f"{{{ucx.upper()}}}\n0x0000000000000040 HeadersBusTrace \r\n".encode(),
            b"{ac52ad17-cc01-4f85-8df5-4dce4333c99b}\n0x0140 HeadersBusTrace\n",
        ]) as probe:
            self.assertEqual(list(usbtrace._providers(self.tools[0])), ["UCX"])
        self.assertTrue(all(c.args[1:3] == ("query", "providers") for c in probe.call_args_list))

    def test_duration_limit_and_no_overwrite(self):
        self.ctx.options["duration"] = 301
        with self.assertRaises(ValueError):
            self.collect()
        self.ctx.options["duration"] = 3
        self.source.write_bytes(b"original")
        with self.assertRaises(FileExistsError):
            self.collect()
        self.assertEqual(self.source.read_bytes(), b"original")
        self.assertEqual(self.invocations, [])

    def test_header_only_named_session_closed_and_no_details_exported(self):
        report = self.collect()
        self.assertEqual(report["samples"], 2)
        self.assertEqual(report["clock"], "utc_estimate")
        self.assertEqual(report["unit"], "provider_events")
        self.ctx.ready.assert_called_once()
        self.ctx.warn.assert_called_once_with("usb_utc_alignment")
        self.ctx.stop.wait.assert_called_once_with(timeout=60)
        meta = json.loads((self.root / "usb-start.json").read_text(encoding="utf-8"))
        name = meta["session"]
        self.assertRegex(name, r"^TAT-USB-[0-9a-f]{32}$")
        create, update1, update2, stop, read = self.invocations
        for command in (create, update1, update2):
            mask = command.index("-p") + 2
            self.assertEqual(command[mask:mask + 2], ("0x40", "5"))
            self.assertEqual(command[3], name)
            self.assertEqual(command[-1], "-ets")
            self.assertFalse({"-ow", "-y", "0x80", "0x100"}.intersection(command))
        self.assertIn("-max", create)
        self.assertIn("-rf", create)
        self.assertEqual(stop, (self.tools[0], "stop", name, "-ets"))
        self.assertNotIn(".Properties", read[-1])
        self.assertNotIn(".ToXml", read[-1])
        self.assertNotIn(str(self.root), read[-1])
        with self.dest.open(encoding="utf-8", newline="") as f:
            rows = list(csv.DictReader(f))
        self.assertEqual(rows, [
            dict(t_us="1234", provider="UCX", event_id="20", opcode="1"),
            dict(t_us="3045", provider="UCX", event_id="21", opcode="2")])

    def test_start_negative_or_uncertain_never_stops_by_guessing(self):
        for exc in [RuntimeError("rejected"), subprocess.TimeoutExpired("logman", 8)]:
            with self.subTest(error=type(exc).__name__):
                self.ctx.elapsed_us.side_effect = [10]
                calls = Mock(side_effect=exc)
                with self.assertRaises(type(exc)):
                    self.collect(invoke=calls)
                self.assertEqual(calls.call_count, 1)
                self.assertEqual(calls.call_args.args[1], "create")
                self.assertTrue((self.root / "usb-start.json").exists())
                (self.root / "usb-start.json").unlink()
        self.ctx.warn.assert_called_once_with("usb_start_unconfirmed_check_named_session")

    def test_update_failed_stops_only_the_acquired_session(self):
        def fail_update(tool, *args, **kwargs):
            if args[0] == "update":
                raise RuntimeError("update failed")
            return self.fake_call(tool, *args, **kwargs)

        with self.assertRaisesRegex(RuntimeError, "update failed"):
            self.collect(invoke=fail_update)
        start, stop = self.invocations
        self.assertEqual(stop, (self.tools[0], "stop", start[3], "-ets"))
        self.ctx.ready.assert_not_called()
        self.assertFalse(self.dest.exists())

    def test_stop_failure_precise_warning_and_no_conversion(self):
        def fail_stop(tool, *args, **kwargs):
            if args[0] == "stop":
                raise subprocess.TimeoutExpired("logman", 15)
            return self.fake_call(tool, *args, **kwargs)
        with self.assertRaises(subprocess.TimeoutExpired):
            self.collect(invoke=fail_stop)
        self.ctx.warn.assert_called_once_with("usb_stop_unconfirmed_check_named_session")
        self.assertFalse(self.dest.exists())

    def test_clock_drift_preserves_etl_without_misleading_csv(self):
        with self.assertRaisesRegex(ValueError, "UTC moved"):
            self.collect(residual_ns=500_000_000)
        self.assertTrue(self.source.exists())
        self.assertFalse(self.dest.exists())
        self.ctx.warn.assert_any_call("usb_utc_drift")

    def test_unrelated_provider_empty_invalid_or_out_of_range_data(self):
        for row in [b"", self.metadata(10, provider="unexpected"), self.metadata(-200000),
                    self.metadata(20_000_000), self.metadata(10, opcode=300),
                    self.metadata(10, event=-1), b"bad,row,with,EXTRA,field\n"]:
            with (self.subTest(raw=row), patch.object(usbtrace, "_invoke", return_value=row),
                  self.assertRaises(ValueError)):
                usbtrace._export(self.tools[1], self.source, self.dest, self.ctx.utc_ns, 10_500_000)
            self.assertFalse(self.dest.exists())


if __name__ == "__main__":
    unittest.main()
