"""Keep the installable directory portable and the published examples executable."""

import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SKILL, = (ROOT / "skills").glob("*/SKILL.md")
PACKAGE = SKILL.parent


class DistributionTests(unittest.TestCase):
    def test_installable_name_license_and_prompt(self):
        header = SKILL.read_text(encoding="utf-8").split("---", 2)[1]
        self.assertRegex(header, rf"(?m)^name: {re.escape(PACKAGE.name)}$")
        self.assertIn("license: MIT", header)
        self.assertEqual((ROOT / "LICENSE").read_bytes(), (PACKAGE / "LICENSE").read_bytes())
        yaml = (PACKAGE / "agents" / "openai.yaml").read_text(encoding="utf-8")
        self.assertIn("$" + PACKAGE.name + " ", yaml)
        self.assertNotIn("[TODO", SKILL.read_text(encoding="utf-8"))

    def test_relative_links_resolve_inside_their_distribution(self):
        for base in [ROOT, ROOT / "docs", PACKAGE, PACKAGE / "references"]:
            for doc in base.glob("*.md"):
                boundary = PACKAGE if doc.is_relative_to(PACKAGE) else ROOT
                for link in re.findall(r"\]\(([^)]+)\)", doc.read_text(encoding="utf-8")):
                    if link.startswith(("https://", "#")):
                        continue
                    with self.subTest(document=doc.name, link=link):
                        resolved = (doc.parent / link.partition("#")[0]).resolve()
                        self.assertTrue(resolved.is_relative_to(boundary))
                        self.assertTrue(resolved.exists())

    def test_homepage_examples_on_a_standalone_copy(self):
        def examples(language):
            doc = (ROOT / language).read_text(encoding="utf-8")
            return re.findall(r"(?m)^python (skills/.*?align\.py .+)$", doc)

        commands = examples("README.md")
        self.assertEqual(commands, examples("README.zh-CN.md"))
        self.assertEqual(len(commands), 2)
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp) / "installed skill"
            shutil.copytree(PACKAGE, dest)
            for command, expected in zip(commands, ["4.220 s across 2", "4.130 s across 3"]):
                script, *args = shlex.split(command)
                self.assertEqual(ROOT / script, PACKAGE / "scripts" / "align.py")
                args[:2] = [str(ROOT / item) for item in args[:2]]
                result = subprocess.run(
                    [sys.executable, "-I", "-B", str(dest / "scripts" / "align.py"), *args],
                    cwd=tmp, capture_output=True, text=True, encoding="utf-8", timeout=10,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                    env={k: v for k, v in os.environ.items() if k not in {"PYTHONPATH", "PYTHONHOME"}},
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn(expected, result.stdout)

    def test_diagram_is_a_self_contained_svg(self):
        root = ET.parse(ROOT / "docs" / "review-windows.svg").getroot()
        self.assertEqual(root.tag, "{http://www.w3.org/2000/svg}svg")
        self.assertIn("4.22", "".join(root.itertext()))
        for element in root.iter():
            self.assertNotIn(element.tag.split("}")[-1], {"script", "image", "foreignObject"})

    def test_new_command_line_works_without_site_packages_or_hardware(self):
        # No optional dependencies, path outside the source tree, no machine access.
        with tempfile.TemporaryDirectory() as tmp:
            fresh = Path(tmp) / "detached"
            shutil.copytree(PACKAGE, fresh)
            command = [sys.executable, "-I", "-B", "-S", str(fresh / "scripts" / "capture.py")]
            fixture = ROOT / "examples" / "joined"
            opts = dict(cwd=tmp, capture_output=True, text=True, encoding="utf-8", timeout=10,
                        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            run = subprocess.run(command + ["review", str(fixture), "--json"], **opts)
            self.assertEqual(run.returncode, 0, run.stderr)
            data = json.loads(run.stdout)
            self.assertEqual(data["timebase"], "estimated_video")
            self.assertEqual(data["events"], 5)
            self.assertEqual(data["review_s"], 1.66)
            self.assertEqual(len(data["windows"]), 2)
            second = data["windows"][1]
            self.assertEqual([e["at_s"] for e in second["events"]], [7.34, 7.4, 7.7])
            self.assertEqual(second["context"]["process.csv"]["first_record"], 8)
            self.assertEqual(second["context"]["process.csv"]["last_record"], 10)
            self.assertIn("video_unverified", data["warnings"])
            self.assertEqual(list(Path(tmp).iterdir()), [fresh])

    def test_each_collector_stays_lazy_until_selected(self):
        with tempfile.TemporaryDirectory() as tmp:
            probe = ("import sys; sys.path.insert(0,sys.argv[1]); import capture; capture.parser(); "
                     "print([k for k in sys.modules if k.startswith('collectors.') or "
                     "k in {'hid','websockets','win32api'}])")
            result = subprocess.run([sys.executable, "-I", "-S", "-B", "-c", probe,
                                     str(PACKAGE / "scripts")], cwd=tmp, capture_output=True,
                                    text=True, timeout=8, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout.strip(), "[]")

    def test_gamepad_example_has_the_same_gap_in_both_reports(self):
        fixture = ROOT / "examples/controller"
        def invoke(command, *args):
            return json.loads(subprocess.check_output(
                [sys.executable, "-I", "-B", "-S", PACKAGE / "scripts/capture.py", command, fixture, *args],
                timeout=10, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)))

        pad = invoke("controller", "--window-ms", "24")
        combined = invoke("review", "--json")
        self.assertEqual([e["button"] for e in pad["events"]], ["cross", "square"])
        self.assertIsNone(pad["video_candidates"])
        self.assertEqual(pad["events"][0]["nearby_haptics"]["max_left_peak"], 0.4)
        self.assertEqual(pad["events"][1]["nearby_haptics"]["max_right_peak"], 0.2)
        self.assertEqual(combined["timebase"], "session")
        events = [e for w in combined["windows"] for e in w["events"]]
        self.assertEqual([e["kind"] for e in events], ["button", "report_gap", "button"])
        self.assertEqual([events[i]["input_record"] for i in (0, 2)], [3, 7])
        self.assertEqual(events[1]["record"], pad["report_gaps"][0]["input_record"])
        self.assertEqual(events[1]["host_interval_us"], 40000)
        self.assertNotIn("presses_reconstructed_from_input", combined["warnings"])

    def test_standalone_install_reviews_both_adapters_without_any_provider(self):
        with tempfile.TemporaryDirectory() as tmp:
            fresh = Path(tmp) / "test skill"
            shutil.copytree(PACKAGE, fresh)
            unavailable = str(Path(tmp) / "not installed")
            env = {**os.environ, "TAT_HAPTICTRACE": unavailable, "TAT_AUDIO_QA": unavailable}
            def call(*args):
                return subprocess.run(
                    [sys.executable, "-I", "-S", "-B", fresh / "scripts/capture.py", *args], cwd=tmp,
                    env=env, text=True, encoding="utf-8", capture_output=True, timeout=12,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))

            f = ROOT / "examples/feedback"
            qa = ROOT / "examples/audio-qa"
            summary = json.loads(call("review", f, "--json").stdout)
            self.assertEqual(summary["review_s"], .07)
            self.assertIn("synthetic_capture", summary["warnings"])
            clip = json.loads(call("audio", qa, "--video-range", "0.05", "0.10", "--json").stdout)
            self.assertEqual(clip["roles"]["web"]["above"], 2)
            pad = json.loads(call("controller", f, "--window-ms", "40").stdout)
            self.assertEqual(pad["events"][0]["nearby_haptics"]["max_left_peak"], .5)
            doctor = call("doctor", "--collect", "audio,haptics", "--audio-profile", "endfield")
            self.assertEqual(doctor.returncode, 1)
            for item in json.loads(doctor.stdout).values():
                self.assertFalse(item["available"])
                self.assertIn("https://github.com/", item["source"])
            self.assertEqual(list(Path(tmp).iterdir()), [fresh])


if __name__ == "__main__":
    unittest.main()
