"""Check that the published architecture diagram matches its generator."""
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from xml.etree import ElementTree

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "render_architecture.py"
DIAGRAM = ROOT / "docs" / "architecture.svg"


class ArchitectureTests(unittest.TestCase):
    def render(self, output, *options):
        return subprocess.run([sys.executable, "-I", "-B", SCRIPT, "--output", output, *options],
                              cwd=output.parent, capture_output=True, text=True, timeout=30)

    def test_generated_svg_is_reproducible_and_check_is_read_only(self):
        original = DIAGRAM.read_bytes()
        self.assertEqual(ElementTree.fromstring(original).tag, "{http://www.w3.org/2000/svg}svg")
        with tempfile.TemporaryDirectory() as directory:
            for name in ("first.svg", "second.svg"):
                output = Path(directory) / name
                self.assertNotEqual(self.render(output, "--check").returncode, 0)
                self.assertFalse(output.exists())
                result = self.render(output)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(output.read_bytes(), original)
                checked = self.render(output, "--check")
                self.assertEqual(checked.returncode, 0, checked.stderr)
            changed = original + b"\n"
            output.write_bytes(changed)
            self.assertNotEqual(self.render(output, "--check").returncode, 0)
            self.assertEqual(output.read_bytes(), changed)
