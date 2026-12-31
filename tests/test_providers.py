"""Provider roots are explicit data. Only a verified set of source bytes may run."""

import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

SCRIPTS, = (Path(__file__).resolve().parents[1] / "skills").glob("*/scripts")
sys.path.insert(0, str(SCRIPTS))
import capture
from core import providers


class ProviderTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "test tools"
        self.conf = Path(tmp.name) / "preferences" / "providers.json"
        (self.root / "engine").mkdir(parents=True)
        self.sources = {
            "engine/signals.py": b"VALUE = 123\n",
            "engine/wasapi.py": b"from signals import VALUE\n",
            "audio_link.py": b"from __future__ import annotations\nfrom dataclasses import dataclass\n"
                             b"@dataclass\nclass Record:\n    value: float\n",
        }
        files = {name: hashlib.sha256(data).hexdigest() for name, data in self.sources.items()}
        for name, data in self.sources.items():
            (self.root / name).write_bytes(data.replace(b"\n", b"\r\n"))
        for patcher in (
            patch.object(providers, "config_path", return_value=self.conf),
            patch.dict(os.environ, {"TAT_HAPTICTRACE": "", "TAT_AUDIO_QA": ""}),
            patch.dict(providers.PROVIDERS["haptictrace"],
                       files={k: v for k, v in files.items() if k.startswith("engine/")}),
            patch.dict(providers.PROVIDERS["audio_qa"], files={"audio_link.py": files["audio_link.py"]}),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        os.environ.pop("TAT_HAPTICTRACE")
        os.environ.pop("TAT_AUDIO_QA")

    def test_checked_modules_do_not_pollute_the_import_path(self):
        original = tuple(sys.path)
        other = object()
        (self.root / "engine" / "csv.py").write_text("raise AssertionError()", encoding="utf-8")
        with patch.dict(sys.modules, {"signals": other}):
            modules = providers.load("haptictrace", {"haptictrace": self.root})
            self.assertEqual(modules.wasapi.VALUE, 123)
            self.assertIs(sys.modules["signals"], other)
            self.assertFalse(any(name.startswith("_tat_provider_") for name in sys.modules))
        self.assertEqual(tuple(sys.path), original)
        engine = providers.load("audio_qa", {"audio_qa": self.root})
        self.assertEqual(engine.audio_link.Record(1).value, 1)
        self.assertFalse(self.conf.exists())

    def test_wrong_version_never_runs_even_the_first_file(self):
        (self.root / "engine" / "wasapi.py").write_bytes(b"raise AssertionError()\n")
        opts = {"haptictrace": self.root, "audio_qa": self.root}
        with patch.object(providers.types, "ModuleType", side_effect=AssertionError):
            with self.assertRaisesRegex(ValueError, "modified"):
                providers.load("haptictrace", opts)
        with self.assertRaises(ValueError):
            providers.link(opts)
        self.assertFalse(self.conf.exists())
        self.assertNotIn(str(self.root), str(providers.status("haptictrace", opts)))

    def test_link_is_idempotent_and_validates_at_use(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(capture.main(["link", "--audio-qa", str(self.root)]), 0)
        self.assertNotIn(str(self.root), out.getvalue())
        self.assertTrue(json.loads(out.getvalue())["changed"])
        self.assertFalse(providers.link({"audio_qa": self.root})["changed"])
        providers.link({"haptictrace": self.root})
        self.assertTrue(providers.status("audio_qa", {})["available"])
        self.assertTrue(providers.status("haptictrace", {})["available"])
        self.assertEqual(set(json.loads(self.conf.read_text())), {"audio_qa", "haptictrace"})
        (self.root / "audio_link.py").write_bytes(b"raise AssertionError('modified')\n")
        self.assertFalse(providers.status("audio_qa", {})["available"])
        with self.assertRaises(ValueError):
            providers.load("audio_qa", {})

    def test_explicit_root_beats_environment_beats_link(self):
        providers.link({"audio_qa": self.root})
        with patch.dict(os.environ, {"TAT_AUDIO_QA": "relative"}):
            self.assertFalse(providers.status("audio_qa", {})["available"])
            self.assertTrue(providers.status("audio_qa", {"audio_qa": self.root})["available"])
        with patch.dict(os.environ, {"TAT_AUDIO_QA": str(self.root)}):
            self.assertFalse(providers.status("audio_qa", {"audio_qa": ""})["available"])
        self.assertTrue(providers.status("audio_qa", {})["available"])

    def test_existing_settings_cannot_be_silently_replaced(self):
        self.conf.parent.mkdir()
        for text in ("{}", "{", "[]", '{"unknown":"secret"}', '{"audio_qa":"private"}'):
            self.conf.write_text(text, encoding="utf-8")
            if text == "{}":
                with self.assertRaises(ValueError):
                    providers.link({})
            else:
                with self.assertRaises(ValueError):
                    providers.link({"audio_qa": self.root})
            self.assertEqual(self.conf.read_text(), text)

    def test_unknown_root_and_absent_source_are_actionable(self):
        for path in (None, ".", self.root / "missing", self.root / "engine"):
            result = providers.status("haptictrace", {"haptictrace": path})
            self.assertFalse(result["available"])
            self.assertIn("--haptictrace", result["detail"])
            self.assertIn("https://github.com/", result["source"])
        self.assertFalse(self.conf.exists())


if __name__ == "__main__":
    unittest.main()
