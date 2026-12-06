"""Offline dependency gates run in disposable checkouts, independent of the caller's environment."""

import hashlib
import os
import shutil
import subprocess
import sys
import sysconfig
import tempfile
import unittest
import venv
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ARCHIVE = "vendor/pypdf-6.21.4-py3-none-any.whl"
UPSTREAM = "33e4fb41ca352810eb4e9838aa0d82d6888a5f8bf682f43e99cce5faa666255c"


class PdfBootstrapTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name).resolve()
        for name in ("scripts/bootstrap.py", "requirements.lock", ARCHIVE):
            dest = self.root / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / name, dest)
        self.env_dir = self.root / ".venv"

    def bootstrap(self):
        return subprocess.run([sys._base_executable, "-I", "-B", self.root / "scripts/bootstrap.py"],
                              cwd=self.root.parent, capture_output=True, text=True, timeout=30,
                              env={**os.environ, "PIP_NO_INDEX": "1"})

    def test_fresh_and_existing_empty_environment_load_original_wheel(self):
        for prior in (False, True):
            with self.subTest(empty_env_already_exists=prior):
                if prior:
                    shutil.rmtree(self.env_dir)
                    venv.EnvBuilder(with_pip=False, symlinks=True).create(self.env_dir)
                first = self.bootstrap()
                self.assertEqual(first.returncode, 0, first.stderr)
                self.assertIn("Reused" if prior else "Created", first.stdout)
                second = self.bootstrap()
                self.assertEqual(second.returncode, 0, second.stderr)
                self.assertIn("Reused", second.stdout)
                self.assertEqual(hashlib.sha256((self.root / ARCHIVE).read_bytes()).hexdigest(), UPSTREAM)
                script = "import pypdf; print(pypdf.__version__, pypdf.__file__, sep='\\n')"
                probe = subprocess.run([self.env_dir / "bin/python", "-I", "-B", "-c", script],
                                       cwd=self.root.parent, capture_output=True, text=True, check=True, timeout=30)
                self.assertEqual(probe.stdout.splitlines(),
                                 ["6.21.4", str(self.root / ARCHIVE / "pypdf" / "__init__.py")])

    def test_bad_hash_and_foreign_startup_entry_stop_before_environment_use(self):
        for name, diagnostic in (("requirements.lock", "requirements.lock differs"),
                                 (ARCHIVE, "differs from the upstream SHA-256")):
            with self.subTest(file=name):
                path = self.root / name
                clean = path.read_bytes()
                path.write_bytes(clean + b"!")
                outcome = self.bootstrap()
                self.assertNotEqual(outcome.returncode, 0)
                self.assertIn(diagnostic, outcome.stderr)
                self.assertFalse(self.env_dir.exists())
                path.write_bytes(clean)
        self.assertEqual(self.bootstrap().returncode, 0)
        base_vars = {"base": str(self.env_dir), "platbase": str(self.env_dir)}
        site = Path(sysconfig.get_path("purelib", scheme="venv", vars=base_vars))
        entry = site.resolve() / "veyrit-pypdf.pth"
        saved = entry.read_bytes()
        entry.write_bytes(b"unexpected-path\n")
        outcome = self.bootstrap()
        self.assertNotEqual(outcome.returncode, 0)
        self.assertIn("Unexpected wheel-path entry", outcome.stderr)
        self.assertEqual(entry.read_bytes(), b"unexpected-path\n")
        entry.write_bytes(saved)
        extra = entry.with_name("unreviewed.pth")
        extra.write_bytes(b"# inert test fixture\n")
        outcome = self.bootstrap()
        self.assertNotEqual(outcome.returncode, 0)
        self.assertIn("Unexpected third-party or startup file", outcome.stderr)
        self.assertEqual(extra.read_bytes(), b"# inert test fixture\n")
