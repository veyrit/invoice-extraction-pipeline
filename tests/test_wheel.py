"""Exercise the wheel builder from a foreign directory and inspect artifact bytes independently."""

import base64
import csv
from email import policy
from email.parser import BytesParser
from hashlib import sha256
import io
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from zipfile import ZIP_STORED, ZipFile

ROOT = Path(__file__).resolve().parents[1]
STEM = "veyrit_invoice_extraction_pipeline-1.0.0"
WHEEL = STEM + "-py3-none-any.whl"
INFO = STEM + ".dist-info/"
SOURCES = {name + ".py" for name in (
    "document_identity", "invoice_batch", "invoice_errors", "invoice_money", "invoice_pdf_layouts",
    "invoice_pdf_reader", "invoice_pipeline", "invoice_replay", "invoice_tax", "pdf_money",
    "review_queue", "tax_rounding",
)}


class WheelTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.work = Path(work.name)
        self.root = self.work / "checkout one"
        for name in sorted(SOURCES | {"scripts/build_wheel.py", "pyproject.toml", "README.md", "LICENSE"}):
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / name, path)

    def invoke(self, root, output, **env):
        return subprocess.run([sys.executable, "-I", "-B", root / "scripts/build_wheel.py", "--out-dir", output],
                              cwd=self.work, env={**os.environ, **env}, capture_output=True, text=True, timeout=30)

    def build(self, root, output, **env):
        result = self.invoke(root, output, **env)
        self.assertEqual(result.returncode, 0, result.stderr)
        path = output / WHEEL
        self.assertEqual(result.stdout.strip(), f"{sha256(path.read_bytes()).hexdigest()}  {path}")
        return path

    def test_record_covers_exact_sources(self):
        (self.root / "unlisted.py").write_text("# sample file outside the distribution\n")
        path = self.build(self.root, self.work / "dist")
        expected = SOURCES | {INFO + name for name in ("RECORD", "WHEEL", "METADATA", "entry_points.txt",
                                                        "licenses/LICENSE")}
        with ZipFile(path) as wheel:
            names = wheel.namelist()
            self.assertEqual(len(names), len(expected))
            self.assertEqual(set(names), expected)
            self.assertEqual(names[-1], INFO + "RECORD")
            rows = list(csv.reader(io.StringIO(wheel.read(INFO + "RECORD").decode(), newline="")))
            self.assertEqual([row[0] for row in rows], names)
            for name, digest, size in rows[:-1]:
                content = wheel.read(name)
                b64 = base64.urlsafe_b64encode(sha256(content).digest()).decode("ascii").rstrip("=")
                self.assertEqual((digest, size), ("sha256=" + b64, str(len(content))))
            self.assertEqual(rows[-1], [INFO + "RECORD", "", ""])
            for name in SOURCES:
                self.assertEqual(wheel.read(name), (self.root / name).read_bytes())
            self.assertEqual(wheel.read(INFO + "licenses/LICENSE"), (self.root / "LICENSE").read_bytes())
            self.assertEqual(wheel.read(INFO + "entry_points.txt"),
                             b"[console_scripts]\ninvoice-pipeline = invoice_pipeline:main\n")
            headers, description = wheel.read(INFO + "METADATA").split(b"\n\n", 1)
            meta = BytesParser(policy=policy.default).parsebytes(headers + b"\n\n")
            self.assertEqual(meta["Metadata-Version"], "2.4")
            self.assertEqual(meta["Name"], "veyrit-invoice-extraction-pipeline")
            self.assertEqual(meta["Version"], "1.0.0")
            self.assertEqual(meta["Requires-Python"], ">=3.13,<3.14")
            self.assertEqual(meta.get_all("Requires-Dist"), ["pypdf==6.21.4"])
            self.assertEqual(meta["License-Expression"], "MIT")
            self.assertEqual(meta.get_all("License-File"), ["LICENSE"])
            self.assertEqual(meta["Description-Content-Type"], "text/markdown")
            self.assertEqual(description, (self.root / "README.md").read_bytes())
            wheel_meta = BytesParser().parsebytes(wheel.read(INFO + "WHEEL"))
            self.assertEqual(wheel_meta["Wheel-Version"], "1.0")
            self.assertEqual(wheel_meta["Root-Is-Purelib"], "true")
            self.assertEqual(wheel_meta.get_all("Tag"), ["py3-none-any"])

    def test_reproducible_across_roots_mtimes_and_modes(self):
        other = self.work / "checkout two"
        shutil.copytree(self.root, other)
        for root, epoch, mode in ((self.root, 978307200, 0o644), (other, 1577836800, 0o750)):
            for path in root.rglob("*"):
                if path.is_file():
                    os.chmod(path, mode)
                    os.utime(path, (epoch, epoch))
        first = self.build(self.root, self.work / "one", TZ="UTC", SOURCE_DATE_EPOCH="978307200")
        second = self.build(other, self.work / "two", TZ="Europe/Paris", SOURCE_DATE_EPOCH="1577836800")
        self.assertEqual(first.read_bytes(), second.read_bytes())
        with ZipFile(first) as wheel:
            for entry in wheel.infolist():
                self.assertEqual(entry.date_time, (1980, 1, 1, 0, 0, 0))
                self.assertEqual(entry.create_system, 3)
                self.assertEqual(entry.external_attr >> 16, stat.S_IFREG | 0o644)
                self.assertEqual(entry.compress_type, ZIP_STORED)

    def test_rebuild_retry_and_changed_output(self):
        output = self.work / "dist"
        path = self.build(self.root, output)
        first = path.read_bytes()
        self.assertEqual(self.build(self.root, output).read_bytes(), first)
        doc = self.root / "README.md"
        doc.write_bytes(doc.read_bytes() + b"\nUpdated example.\n")
        failed = self.invoke(self.root, output)
        self.assertNotEqual(failed.returncode, 0)
        self.assertEqual(path.read_bytes(), first)
        self.assertNotEqual(self.build(self.root, self.work / "new-dist").read_bytes(), first)
