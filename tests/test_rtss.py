"""Synthetic OverlayEditor settings and private, uniquely named Windows mappings."""

from __future__ import annotations

from contextlib import redirect_stderr, redirect_stdout
import csv
import io
import json
import mmap
import os
from pathlib import Path
import struct
import sys
import tempfile
import unittest
from unittest.mock import patch
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills/trace-aligned-testing/scripts"))
import capture
from collectors import hardware, rtss
from core import session
from core.rtss_layout import Layout
from core.winmon import read_view


def make_layout(sources, layers, table=""):
    text = f"[General]\nLayers={len(layers)}\nSources={len(sources)}\nTables={int(bool(table))}\n"
    for index, (label, sensor, unit, formula, provider) in enumerate(sources):
        text += (f"[Source{index}]\nName={label}\nUnits={unit}\nFormat=%.1f\n"
                 f"Formula={formula}\nProvider={provider}\nID={sensor}\n")
    for index, layer in enumerate(layers):
        text += f"[Layer{index}]\nText={layer}\n"
    return (text + table).encode("latin1")


TEMP = ("arbitrary", "GPU2 temperature", "°C", "", "HAL")
POWER = ("draw", "CPU power", "W", "", "HAL")
LOAD = ("usage", "CPU usage", "%", "", "HAL")
MEMORY = ("memory", "GPU2 memory usage", "GB", "x / 1024", "HAL")
CORE = ("perthread", "CPU8 usage", "%", "", "HAL")
DIRECT = make_layout([TEMP, POWER, LOAD, MEMORY, CORE],
                     ["private", "%draw% W", "%arbitrary%", "CPU %usage%<S=-75>%<S>",
                      "%memory% / 24 GB", "%perthread%"])
PANEL = (b"<FNT><P=0,0><L0>private<P=5,5><L1><C1>0 W<C><P1><L2><E=1,2>62,5"
         b"<P=1,1><L3>CPU 3<S1>%<S><P2><L4>1.5 / 24 GB<P4><L5><A0>7<A>")
MAHM = (0, [(0, 3, "gpu_temp_c", "C", 50)])


def block(payload=PANEL, owner=b"RTSSOverlayEditor", frame=19, slots=3):
    # Padding exercises runtime offsets and stride. A different client's text is never selected.
    stride, base = 300032, 192
    raw = bytearray(base + slots * stride)
    struct.pack_into("<10I", raw, 0, 0x52545353, 0x20014, 0, 0, 0, stride, base, slots, frame, 0)
    raw[base + 256:base + 261] = b"other"
    start = base + (slots - 1) * stride
    raw[start + 256:start + 256 + len(owner)] = owner
    raw[start + 266752:start + 266752 + len(payload)] = payload
    return raw


def cli(root, *flags):
    return vars(capture.parser().parse_args(["record", "--out", str(root / "run"), "--collect",
        "hardware", "--rtss-root", str(root), "--duration", ".05", "--interval", ".01", *flags]))


class LayoutTests(unittest.TestCase):
    def test_aliases_reordered_layers_units_indices_and_zero(self):
        self.assertEqual(Layout(DIRECT).decode(PANEL), [
            (1, 0, "gpu_temp_c", "C", 62.5),
            (None, 1, "cpu_power_w", "W", 0),
            (None, 2, "cpu_load_percent", "%", 3),
            (1, 3, "gpu_memory_mb", "MB", 1536),
            (None, 4, "cpu_thread_load_percent", "%", 7)])

    def test_missing_is_not_zero_or_the_memory_capacity_literal(self):
        layout = Layout(DIRECT)
        for absent in (b"", b"   ", b"NA", b"1e38", b"nan", b"-", b"n/a"):
            self.assertIsNone(layout.decode(PANEL.replace(b"1.5", absent))[3][-1])
        self.assertIsNone(layout.decode(PANEL.replace(b"CPU 3", b"CPU 130"))[2][-1])

    def test_bad_layer_order_units_and_truncation(self):
        for panel in (PANEL.split(b"<L5>")[0], PANEL.replace(b"<L2>", b"<L1>"),
                      PANEL.replace(b"0 W", b"0 %"), PANEL.replace(b"24 GB", b"16 GB")):
            with self.assertRaises(ValueError):
                Layout(DIRECT).decode(panel)

    def test_other_providers_ambiguous_sources_and_expressions_ignored(self):
        data = make_layout([TEMP, (*TEMP[:-1], "custom"), POWER, LOAD,
                            ("bad", "CPU clock", "MHz", "x+1", "HAL"),
                            ("unit", "GPU1 usage", "W", "", "HAL")],
                           ["%arbitrary%", "%draw%", "%bad%", "%unit%", "%usage% %draw%"])
        self.assertEqual(Layout(data).decode(b"<L0>1<L1>9<L2>2<L3>3<L4>1 2"),
                         [(None, 2, "cpu_power_w", "W", 9)])
        for bad in (b"", b"[General]\nLayers=99999", b"[a]\n[a]", b"[DEFAULT]\nProvider=HAL",
                    make_layout([TEMP], ["<G=arbitrary>"]), make_layout([TEMP], ["%other%"])):
            with self.assertRaises(ValueError):
                Layout(bad)

    def test_table_keeps_empty_columns_and_checks_units(self):
        table = ("[Table0]\nName=stats\nLines=2\nValueAlignment=-3\nUnitsAlignment=3\n"
                 "Line0Cells=2\nLine0Cell0Source=usage\nLine0Cell1Source=draw\n"
                 "Line1Cells=3\nLine1Cell0Source=arbitrary\nLine1Cell1Text=\nLine1Cell2Source=memory\n")
        layout = Layout(make_layout([TEMP, POWER, LOAD, MEMORY], ["<TT=stats>"], table))
        raw = (b"<L0>cpu \t<A1>42 <A2><S1>% <S><A1> <A2> \n"
               b"gpu \t<C0><A=-2>47 <A><A=3>\xb0C <A><C><A1> <A2> <A1>1.2 <A2>GB ")
        rows = layout.decode(raw)
        self.assertEqual([row[-1] for row in rows], [47, None, 42, 1228.8])
        for bad in (raw.replace(b"GB", b"W"), raw.replace(b"<A2>", b"", 1), raw.replace(b"\n", b"")):
            with self.assertRaises(ValueError):
                layout.decode(bad)


class MonitorTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.client = self.root / "Plugins/Client"
        self.layout = self.client / "Overlays/layout.ovl"
        self.layout.parent.mkdir(parents=True)
        self.layout.write_bytes(DIRECT)
        self.cfg = self.client / "OverlayEditor.cfg"
        self.cfg.write_bytes(b"[Settings]\nLayout=layout.ovl\n")
        self.options = cli(self.root)

    def test_prefer_rtss_by_default_and_ignore_afterburner(self):
        with patch.object(rtss, "snapshot", return_value=(10, PANEL)) as snapshot, \
                patch.object(hardware, "_afterburner") as other:
            result = hardware.doctor(self.options)
        self.assertEqual((result["source"], result["valid"]), ("rtss", 5))
        self.assertIn("cpu_power_w", result["metrics"])
        self.assertNotIn("private", json.dumps(result))
        self.assertNotIn(str(self.root), str(result))
        snapshot.assert_called_once()
        other.assert_not_called()

    def test_explicit_afterburner_never_opens_an_overlay(self):
        with patch.object(rtss, "snapshot") as read, patch.object(hardware, "_afterburner", return_value=MAHM):
            result = hardware.doctor(dict(self.options, hardware_source="afterburner"))
            self.assertEqual(result["source"], "afterburner")
            self.assertNotIn("fallback", result)
            read.assert_not_called()

    def test_mandatory_metric_selects_fallback_before_record(self):
        self.layout.write_bytes(make_layout([LOAD], ["%usage%"]))
        opts = cli(self.root, "--hardware-require", "gpu_temp_c")
        with patch.object(rtss, "snapshot", return_value=(1, b"<L0>12")), \
                patch.object(hardware, "_afterburner", return_value=MAHM):
            forced = hardware.doctor(dict(opts, hardware_source="rtss"))
            self.assertFalse(forced["available"])
            self.assertIn("cpu_load_percent", forced["detail"])
            probe = hardware.doctor(opts)
            self.assertIn("fallback", probe)
            manifest = session.record(opts["out"], ["hardware"], opts)
            self.assertEqual(manifest["state"], "complete")
            self.assertIn("hardware_fallback_afterburner", manifest["warnings"])
            self.assertEqual(manifest["sampling"]["hardware_source"], "afterburner")
            self.assertEqual(manifest["sampling"]["hardware_require"], ["gpu_temp_c"])

    def test_disappearing_source_cannot_switch_monitors_during_record(self):
        frames = [(1, PANEL), (2, PANEL), RuntimeError("lost")]
        with patch.object(rtss, "snapshot", side_effect=frames), patch.object(hardware, "_afterburner") as backup:
            m = session.record(self.options["out"], ["hardware"], self.options)
        self.assertEqual(m["state"], "partial")
        self.assertEqual(m["sampling"]["hardware_source"], "rtss")
        self.assertIn("hardware_source_unavailable", m["collectors"]["hardware"]["warnings"])
        backup.assert_not_called()
        with (self.options["out"] / "hardware.csv").open(encoding="utf-8", newline="") as f:
            rows = list(csv.DictReader(f))
        self.assertEqual(len(rows), 5)
        self.assertEqual(rows[0]["poll_age_s"], "")
        self.assertNotIn("private", str(rows))

    def test_configuration_switch_ends_segment(self):
        with patch.object(rtss, "snapshot", return_value=(1, PANEL)):
            reader = rtss.Reader(self.options)
            reader.read()
            self.cfg.write_bytes(b"[Settings]\nLayout=new.ovl\n")
            with self.assertRaisesRegex(RuntimeError, "configuration changed"):
                reader.read()

    def test_stalled_counter_detected_during_capture(self):
        with patch.object(rtss, "snapshot", return_value=(3, PANEL)), \
                patch.object(rtss.time, "monotonic", side_effect=[0., 11.]):
            reader = rtss.Reader(self.options)
            reader.read()
            with self.assertRaisesRegex(RuntimeError, "Stale"):
                reader.read()

    def test_clock_wrap_is_continuous_but_restart_is_not(self):
        values = [(n, PANEL) for n in (0xFFFFFFFF, 0, 40, 2)]
        with patch.object(rtss, "snapshot", side_effect=values):
            reader = rtss.Reader(self.options)
            for _ in range(3):
                reader.read()
            with self.assertRaisesRegex(RuntimeError, "counter restarted"):
                reader.read()

    def test_missing_providers_keep_destination_unused(self):
        with patch.object(rtss, "snapshot", side_effect=RuntimeError("inactive")), \
                patch.object(hardware, "_afterburner", side_effect=RuntimeError("inactive")):
            with self.assertRaisesRegex(ValueError, "rtss: inactive / afterburner: inactive"):
                session.record(self.options["out"], ["hardware"], self.options)
        self.assertFalse(self.options["out"].exists())

    def test_local_discovery_and_unsafe_layout_paths(self):
        with patch.object(rtss, "rtss_clients", return_value=[self.client]):
            self.assertEqual(rtss.Reader({}).layout.count, 6)
        for name in ("../outside.ovl", r"\\machine\share\layout.ovl", "layout.dll", "layout.ovl:alt.ovl"):
            self.cfg.write_text("[Settings]\nLayout=" + name, encoding="ascii")
            with self.assertRaises(ValueError):
                rtss.Reader(self.options)

    @unittest.skipUnless(os.name == "nt", "Windows named shared memory")
    def test_cli_records_and_replays_only_the_selected_sources(self):
        name = "trace-session-" + uuid.uuid4().hex
        snapshot = rtss.snapshot
        count = 0
        with mmap.mmap(-1, len(block()), tagname=name) as mem:
            def publish():
                nonlocal count
                count += 1
                mem[:] = block(frame=count)
                return snapshot(name)

            output = self.root / "cli trial"
            with patch.object(rtss, "snapshot", side_effect=publish), \
                    patch.object(hardware, "_afterburner") as backup, \
                    redirect_stdout(io.StringIO()) as result, redirect_stderr(io.StringIO()):
                self.assertEqual(capture.main([
                    "record", "--out", str(output), "--rtss-root", str(self.root),
                    "--collect", "hardware", "--duration", ".12", "--interval", ".015",
                    "--hardware-require", "gpu_temp_c", "--hardware-require", "cpu_power_w"]), 0)
                backup.assert_not_called()
                info = json.loads(result.getvalue())["collectors"]["hardware"]
            self.assertEqual(info["source"], "rtss")
            self.assertGreater(info["polls"], 1)
            self.assertEqual(info["samples"], 5 * info["polls"])
            with redirect_stdout(io.StringIO()) as result:
                self.assertEqual(capture.main(["review", str(output), "--json"]), 0)
            self.assertEqual(json.loads(result.getvalue()), json.loads((output / "review.json").read_text()))
            for path in output.iterdir():
                self.assertNotIn(b"private", path.read_bytes())
                self.assertNotIn(b"layout.ovl", path.read_bytes())

    @unittest.skipUnless(os.name == "nt", "Windows named shared memory")
    def test_real_windows_mapping_has_no_side_effects(self):
        name = "trace-monitor-" + uuid.uuid4().hex
        data = block()
        with self.assertRaises(RuntimeError):
            rtss.snapshot(name)
        with mmap.mmap(-1, len(data), tagname=name) as mem:
            mem[:] = data
            self.assertEqual(rtss.snapshot(name), (19, PANEL))
            self.assertEqual(mem[:], data)
            with read_view(name, 40, rtss._extent) as (copy, size):
                for offset, length in ((-1, 1), (size, 1), (0, -1)):
                    with self.assertRaises(ValueError):
                        copy(offset, length)
            with self.assertRaises(ValueError):
                copy(0, 4)
            for off, bad in [(0, 0xDEAD), (4, 0x20013), (4, 0x30000), (20, 256), (24, 1),
                             (28, 200), (28, 4), (36, 1)]:
                mem[:] = data
                struct.pack_into("<I", mem, off, bad)
                with self.assertRaises((ValueError, RuntimeError)):
                    rtss.snapshot(name)
            for invalid in [block(owner=b"other"), block(b""), block(b"T" * 32768)]:
                mem[:] = invalid
                with self.assertRaises(ValueError):
                    rtss.snapshot(name)
        with self.assertRaises(RuntimeError):
            rtss.snapshot(name)


if __name__ == "__main__":
    unittest.main()
