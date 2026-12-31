"""Keep the installable directory portable and the published examples executable."""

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


if __name__ == "__main__":
    unittest.main()
