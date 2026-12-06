"""Exercise the batch command and verify its audit evidence from independent inputs."""

import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

import invoice_batch

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests/fixtures/synthetic"


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def canonical(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("utf-8")


def job_file(directory, rows):
    path = directory / "job.json"
    path.write_bytes(canonical({"documents": rows}))
    return path


def sqlite_snapshot(path):
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as connection:
        entries = connection.execute(
            "SELECT source_document_id,content_hash,routing_json FROM review_entries ORDER BY 1,2"
        ).fetchall()
        events = connection.execute(
            "SELECT source_document_id,content_hash,sequence,kind,note FROM review_events ORDER BY 1,2,3"
        ).fetchall()
        return entries, events


class BatchManifestTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.inbox = self.root / "inbox"
        self.inbox.mkdir()
        self.clean = (FIXTURES / "tax_subtotal_half_up.txt").read_bytes()
        self.bad = self.clean.replace(b"Declared tax | $0.01", b"Declared tax | $0.02")
        self.assertNotEqual(self.bad, self.clean)

    def cli(self, *args, success=True):
        proc = subprocess.run([sys.executable, "-B", "-m", "invoice_pipeline", *map(str, args)],
                              cwd=ROOT, capture_output=True, timeout=20)
        if success:
            self.assertEqual(proc.returncode, 0, proc.stderr)
            return json.loads(proc.stdout)
        self.assertNotEqual(proc.returncode, 0)
        self.assertEqual(proc.stdout, b"")
        self.assertTrue(proc.stderr.strip())

    def test_manifest_hashes_order_and_reproducibility(self):
        pdf = (FIXTURES / "invoice_labeled.pdf").read_bytes()
        replay = (FIXTURES / "replay/match.json").read_bytes() + b" \n"
        inputs = {"a.txt": self.clean, "bad.txt": self.bad, "z.pdf": pdf, "packet.json": replay}
        for name, data in inputs.items():
            (self.inbox / name).write_bytes(data)
        rows = [
            {"source_document_id": " Z é ", "invoice": "z.pdf"},
            {"source_document_id": "A", "invoice": "bad.txt"},
            {"source_document_id": "A", "invoice": "a.txt", "replay_json": "packet.json"},
        ]
        job = job_file(self.inbox, rows)
        manifest = self.root / "manifest.json"
        summary = self.cli("batch", job, "--manifest", manifest)
        raw = manifest.read_bytes()
        body = json.loads(raw)
        expected_records = []
        for row in rows:
            name = row["invoice"]
            args = [self.inbox / name]
            record = {"source_document_id": row["source_document_id"], "invoice": name,
                      "content_hash": sha256(inputs[name]), "size_bytes": len(inputs[name])}
            if "replay_json" in row:
                args.extend(["--replay-json", self.inbox / "packet.json"])
                record["replay_json"] = {"path": "packet.json", "sha256": sha256(replay), "size_bytes": len(replay)}
            record["routing"] = self.cli(*args)
            expected_records.append(record)
        expected_records.sort(key=lambda item: (item["source_document_id"], item["content_hash"]))
        expected = {"schema_version": 1, "documents": expected_records}
        digest = sha256(canonical(expected))
        self.assertEqual(body, {**expected, "manifest_sha256": digest})
        self.assertEqual(raw, canonical(body) + b"\n")
        self.assertEqual(summary, {"manifest_sha256": digest, "documents": 3, "human_review": 1})
        relocated = Path(shutil.copytree(self.inbox, self.root / "elsewhere"))
        other = self.root / "new-manifest.json"
        reversed_job = job_file(relocated, list(reversed(rows)))
        self.assertEqual(self.cli("batch", reversed_job, "--manifest", other), summary)
        self.assertEqual(other.read_bytes(), raw)
        self.assertEqual(self.cli("batch", job, "--manifest", manifest), summary)
        self.assertEqual(manifest.read_bytes(), raw)

    def test_closed_version_and_independent_correction(self):
        (self.inbox / "old.txt").write_bytes(self.bad)
        (self.inbox / "corrected.txt").write_bytes(self.clean)
        sid = "CASE 17"
        old = {"source_document_id": sid, "invoice": "old.txt"}
        new = {"source_document_id": sid, "invoice": "corrected.txt"}
        db = self.root / "review.sqlite"
        manifest = self.root / "first.json"
        job = job_file(self.inbox, [old])
        args = ["batch", job, "--manifest", manifest, "--queue", db]
        summary = self.cli(*args)
        original = manifest.read_bytes()
        key = ["--queue", db, "--source-document-id", sid, "--content-hash", sha256(self.bad)]
        self.cli("queue", "note", *key, "--note", "tax cross-check")
        self.cli("queue", "dispose", *key, "--disposition", "correction_requested", "--reason", "tax differs")
        snapshot = sqlite_snapshot(db)
        self.assertEqual(len(snapshot[0]), 1)
        self.assertEqual(snapshot[0][0][:2], (sid, sha256(self.bad)))
        self.assertEqual([r[3] for r in snapshot[1]], ["queued", "note", "correction_requested"])
        self.assertEqual(self.cli(*args), summary)
        self.assertEqual(manifest.read_bytes(), original)
        after = self.root / "after.json"
        self.cli("batch", job_file(self.inbox, [new, old]), "--manifest", after, "--queue", db)
        records = {r["content_hash"]: r for r in json.loads(after.read_bytes())["documents"]}
        self.assertEqual(set(records), {sha256(self.bad), sha256(self.clean)})
        self.assertEqual(records[sha256(self.clean)]["routing"]["route"], "arithmetic_checks_passed")
        self.assertEqual(records[sha256(self.bad)]["routing"], json.loads(snapshot[0][0][2]))
        self.assertEqual(sqlite_snapshot(db), snapshot)

    def test_batch_conflict_rolls_back_new_review_entries(self):
        source = self.inbox / "bad.txt"
        source.write_bytes(self.bad)
        db = self.root / "reviews.db"
        self.cli(source, "--queue", db, "--source-document-id", "Z")
        saved = sqlite_snapshot(db)
        (self.inbox / "broken.json").write_bytes(b"{")
        rows = [{"source_document_id": "A", "invoice": "bad.txt"},
                {"source_document_id": "Z", "invoice": "bad.txt", "replay_json": "broken.json"}]
        output = self.root / "manifest.json"
        self.cli("batch", job_file(self.inbox, rows), "--manifest", output, "--queue", db, success=False)
        self.assertFalse(output.exists())
        self.assertEqual(sqlite_snapshot(db), saved)

    def test_retry_after_manifest_publication_failure(self):
        (self.inbox / "bad.txt").write_bytes(self.bad)
        job = job_file(self.inbox, [{"source_document_id": "B", "invoice": "bad.txt"}])
        db = self.root / "reviews.db"
        output = self.root / "manifest.json"
        # The queue transaction can finish before the final manifest rename.
        with patch.object(invoice_batch, "_publish_new", side_effect=OSError("synthetic rename failure")):
            with self.assertRaisesRegex(invoice_batch.BatchError,
                                        "queue transaction committed; manifest publication unconfirmed"):
                invoice_batch.run_batch(job, output, db)
        self.assertFalse(output.exists())
        saved = sqlite_snapshot(db)
        self.assertEqual(len(saved[0]), 1)
        self.assertEqual(saved[1], [("B", sha256(self.bad), 1, "queued", None)])
        summary = self.cli("batch", job, "--manifest", output, "--queue", db)
        self.assertEqual(summary["human_review"], 1)
        self.assertEqual(json.loads(output.read_bytes())["documents"][0]["content_hash"], sha256(self.bad))
        self.assertEqual(sqlite_snapshot(db), saved)

    def test_input_identity_and_destination_collisions(self):
        source = self.inbox / "invoice.txt"
        source.write_bytes(self.bad)
        same = self.inbox / "other.txt"
        same.write_bytes(self.bad)
        row = {"source_document_id": "same-id", "invoice": "invoice.txt"}
        job = job_file(self.inbox, [row, {**row, "invoice": "other.txt"}])
        output = self.root / "manifest.json"
        db = self.root / "queue.db"
        self.cli("batch", job, "--manifest", output, "--queue", db, success=False)
        self.assertFalse(output.exists())
        self.assertFalse(db.exists())
        job_file(self.inbox, [row])
        before = job.read_bytes()
        self.cli("batch", job, "--manifest", source, success=False)
        self.cli("batch", job, "--manifest", job, success=False)
        self.cli("batch", job, "--manifest", db, "--queue", db, success=False)
        self.cli("batch", job, "--manifest", output, "--queue", source, success=False)
        self.assertEqual(source.read_bytes(), self.bad)
        self.assertEqual(job.read_bytes(), before)
        self.assertFalse(db.exists())
        self.assertFalse(output.exists())
        foreign = b"other manifest evidence\n"
        output.write_bytes(foreign)
        self.cli("batch", job, "--manifest", output, "--queue", db, success=False)
        self.assertEqual(output.read_bytes(), foreign)
        self.assertFalse(db.exists())
        output.unlink()
        # An output named as a future SQLite sidecar can later be removed during
        # ordinary queue use, even if this batch never opens that queue.
        prior = self.root / "prior.sqlite"
        self.cli(source, "--queue", prior, "--source-document-id", "already queued")
        saved = sqlite_snapshot(prior)
        permitted = self.root / "permitted.json"
        self.cli("batch", job, "--manifest", permitted)
        correct_manifest = permitted.read_bytes()
        for suffix in ("-journal", "-wal", "-shm"):
            with self.subTest(reserved_suffix=suffix):
                reserved = Path(str(prior) + suffix)
                try:
                    self.cli("batch", job, "--manifest", reserved, success=False)
                    self.assertFalse(reserved.exists())
                    reserved.write_bytes(correct_manifest)
                    self.cli("batch", job, "--manifest", reserved, success=False)
                    self.assertEqual(reserved.read_bytes(), correct_manifest)
                finally:
                    reserved.unlink(missing_ok=True)
        self.assertEqual(sqlite_snapshot(prior), saved)
        # Two paths can reference the same input inode.
        os.link(source, output)
        self.cli("batch", job, "--manifest", output, success=False)
        self.assertEqual(output.read_bytes(), self.bad)
        self.assertEqual(source.read_bytes(), self.bad)

    def test_invalid_job_and_unreadable_input_never_publish_partial_manifest(self):
        source = self.inbox / "invoice.txt"
        source.write_bytes(self.bad)
        (self.inbox / "alias.txt").symlink_to(source)
        row = {"source_document_id": "A", "invoice": "invoice.txt"}
        job = self.inbox / "job.json"
        def with_two(tail):
            return canonical({"documents": [row, {"source_document_id": "Z", **tail}]})

        bad_jobs = [b'{"documents":[],"documents":[]}', b'{"documents":[{"source_document_id":"X",'
                    b'"invoice":"invoice.txt","invoice":"invoice.txt"}]}',
                    canonical({"documents": [row], "extra": True}),
                    canonical({"documents": [{**row, "source_document_id": " \t "}]}),
                    with_two({"invoice": "missing"}), with_two({"invoice": "../else.txt"}),
                    with_two({"invoice": str(source)}), with_two({"invoice": "alias.txt"}),
                    with_two({"invoice": "invoice.txt", "replay_json": "missing.json"}),
                    with_two({"invoice": "invoice.txt", "extra": "field"})]
        output = self.root / "manifest.json"
        db = self.root / "queue.db"
        for data in bad_jobs:
            with self.subTest(job=data):
                job.write_bytes(data)
                self.cli("batch", job, "--manifest", output, "--queue", db, success=False)
                self.assertFalse(output.exists())
                self.assertFalse(db.exists())
        job_file(self.inbox, [])
        self.assertEqual(self.cli("batch", job, "--manifest", output, "--queue", db)["documents"], 0)
        self.assertEqual(json.loads(output.read_bytes())["documents"], [])
        self.assertFalse(db.exists())

    def test_oversized_replay_uses_complete_input_hashes(self):
        large = self.clean.ljust(1_048_577, b" ") + b"synthetic tail"
        replay = b"{" + b" " * 65_537 + b"synthetic packet tail"
        inputs = {"large.txt": large, "clean.txt": self.clean, "good.json": (FIXTURES / "replay/match.json").read_bytes(),
                  "oversized.json": replay}
        for name, data in inputs.items():
            (self.inbox / name).write_bytes(data)
        rows = [{"source_document_id": "A", "invoice": "large.txt", "replay_json": "good.json"},
                {"source_document_id": "B", "invoice": "clean.txt", "replay_json": "oversized.json"}]
        output = self.root / "manifest.json"
        db = self.root / "review.sqlite"
        self.cli("batch", job_file(self.inbox, rows), "--manifest", output, "--queue", db)
        records = json.loads(output.read_bytes())["documents"]
        self.assertEqual([(r["content_hash"], r["size_bytes"]) for r in records],
                         [(sha256(large), len(large)), (sha256(self.clean), len(self.clean))])
        self.assertEqual(records[1]["replay_json"]["sha256"], sha256(replay))
        self.assertEqual(records[1]["replay_json"]["size_bytes"], len(replay))
        self.assertEqual([r["routing"]["reason_code"] for r in records],
                         ["REPLAY_SOURCE_UNSUPPORTED", "REPLAY_JSON_INVALID"])
        entries, _ = sqlite_snapshot(db)
        self.assertEqual([(row[0], row[1]) for row in entries], [("A", sha256(large)), ("B", sha256(self.clean))])
