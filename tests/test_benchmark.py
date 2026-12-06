from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from scripts import benchmark


ROOT = Path(__file__).resolve().parents[1]


class BenchmarkTests(unittest.TestCase):
    def test_workload_fingerprint(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            expected, files, digest = benchmark.prepare(work, 6)
            self.assertEqual(digest, "d9647ed9d957251fffde1003195735adfea3be57c07d20dbef65a0f0626a40f0")
            self.assertEqual(len(files), 6)
            self.assertEqual([code for _, code in expected],
                             ["INVOICE_ARITHMETIC_MATCH"] * 4 + ["TAX_MISMATCH", "REPLAY_UNGROUNDED"])
            with self.assertRaises(ValueError):
                benchmark.prepare(work, 5)

    def test_manifest_requires_expected_routing(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            expected, files, _ = benchmark.prepare(work, 6)
            manifest_path = work / "manifest.json"
            result = subprocess.run(
                [sys.executable, "-B", "-m", "invoice_pipeline", "batch", str(work / "job.json"),
                 "--manifest", str(manifest_path), "--queue", str(work / "review.sqlite")],
                cwd=ROOT, capture_output=True, check=True, timeout=30)
            summary = json.loads(result.stdout)
            contract = benchmark.verify(work, summary, expected, files)
            self.assertEqual(contract, {"documents": 6, "arithmetic_checks_passed": 4, "human_review": 2,
                             "manifest_sha256": "94d7f5dcdda0927b188215d1bfb934b2e7474ee9bc7d7e5f4bf6376462170c1b"})
            # A self-consistent digest and count still require the independent semantic check.
            manifest = json.loads(manifest_path.read_bytes())
            del manifest["manifest_sha256"]
            manifest["documents"][0]["routing"]["reason_code"] = "INCORRECT"
            manifest["manifest_sha256"] = sha256(benchmark.canonical(manifest)).hexdigest()
            manifest_path.write_bytes(benchmark.canonical(manifest))
            summary["manifest_sha256"] = manifest["manifest_sha256"]
            with self.assertRaisesRegex(ValueError, "unexpected benchmark routing"):
                benchmark.verify(work, summary, expected, files)
