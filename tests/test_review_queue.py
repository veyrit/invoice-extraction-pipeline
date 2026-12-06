"""Verify persistent review identity, version isolation and audit events against raw SQLite rows."""
import copy
import hashlib
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from document_identity import content_sha256
from invoice_pipeline import LocalMockExtractor, process_invoice
from review_queue import QueueError, append_note, enqueue_review, get_entry

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests/fixtures/synthetic"


def digest(document):
    """Independent oracle used for every stored key."""
    return hashlib.sha256(document).hexdigest()


def route(document):
    return process_invoice(document, LocalMockExtractor())


def rows(database):
    """Fresh read-only connection; compare all stored columns, including the original JSON bytes."""
    with closing(sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
        return (
            conn.execute("SELECT * FROM review_entries ORDER BY source_document_id,content_hash").fetchall(),
            conn.execute("SELECT * FROM review_events ORDER BY source_document_id,content_hash,sequence").fetchall(),
        )


class ReviewQueueTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="review-queue-test-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.db = self.root / "review.sqlite"
        self.src = self.root / "invoice.txt"
        self.raw = (FIXTURES / "subtotal_mismatch.txt").read_bytes()
        self.src.write_bytes(self.raw)
        self.key = digest(self.raw)
        self.result = route(self.raw)
        self.assertEqual(self.result["route"], "human_review")

    def invoke(self, *options, invoice=None):
        invoice = self.src if invoice is None else invoice
        return subprocess.run([sys.executable, "-B", "-m", "invoice_pipeline", str(invoice), *options],
                              cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=15)

    def submit(self, source_id, invoice=None):
        run = self.invoke("--queue", str(self.db), "--source-document-id", source_id, invoice=invoice)
        self.assertEqual(run.returncode, 0, run.stderr.decode(errors="replace"))
        self.assertEqual(run.stderr, b"")
        return json.loads(run.stdout)

    def assertReceipt(self, receipt, source_id, key, created):
        self.assertEqual(receipt, {"source_document_id": source_id, "content_hash": key, "created": created})
        self.assertIs(receipt["created"], created)

    def assertHistory(self, source_id, key, notes):
        entry = get_entry(self.db, source_id, key)
        self.assertIsNotNone(entry, (source_id, key))
        self.assertEqual(entry["source_document_id"], source_id)
        self.assertEqual(entry["content_hash"], key)
        events = [{"sequence": 1, "kind": "queued", "note": None}]
        events.extend({"sequence": n, "kind": "note", "note": note} for n, note in enumerate(notes, 2))
        self.assertEqual(entry["history"], events)
        return entry

    def test_raw_hash_contract(self):
        for raw, expected in (
            (b"", "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"),
            (b"abc", "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"),
            (b"x\r\n", digest(b"x\r\n")), (b"x\n", digest(b"x\n")),
            (b"\xff\x00\xfe", digest(b"\xff\x00\xfe")),
        ):
            with self.subTest(raw=raw):
                self.assertEqual(content_sha256(raw), expected)
        class BytesSubclass(bytes):
            pass
        for value in ("abc", bytearray(b"abc"), memoryview(b"abc"), BytesSubclass(b"abc"), None):
            with self.subTest(value=type(value)), self.assertRaises(TypeError):
                content_sha256(value)

    def test_retry_preserves_original_rows_and_notes(self):
        source_id = "supplier:019"
        first = self.submit(source_id)
        self.assertReceipt(first.pop("queue"), source_id, self.key, True)
        self.assertEqual(first, self.result)
        queued = self.assertHistory(source_id, self.key, [])
        self.assertEqual(queued["routing"], self.result)
        first_rows = rows(self.db)
        again = self.submit(source_id)
        self.assertReceipt(again.pop("queue"), source_id, self.key, False)
        self.assertEqual(again, first)
        self.assertEqual(rows(self.db), first_rows)
        self.assertEqual(append_note(self.db, source_id, self.key, "  Operator note: preserve spacing.  "), 2)
        noted = self.assertHistory(source_id, self.key, ["  Operator note: preserve spacing.  "])
        after_note = rows(self.db)
        self.assertEqual(after_note[0], first_rows[0])
        self.assertReceipt(self.submit(source_id)["queue"], source_id, self.key, False)
        reordered = dict(reversed(list(self.result.items())))
        self.assertReceipt(enqueue_review(self.db, source_id, self.raw, reordered), source_id, self.key, False)
        self.assertEqual(rows(self.db), after_note)
        self.assertEqual(get_entry(self.db, source_id, self.key), noted)
        self.assertEqual(self.src.read_bytes(), self.raw)

    def test_distinct_ids_share_only_the_raw_hash(self):
        identifiers = ("Batch-A", "batch-a", " Batch-A ", "caf\u00e9", "cafe\u0301")
        for source_id in identifiers:
            self.assertReceipt(self.submit(source_id)["queue"], source_id, self.key, True)
        self.assertEqual(append_note(self.db, identifiers[0], self.key, "note for first"), 2)
        self.assertEqual(append_note(self.db, identifiers[-1], self.key, "note for last"), 2)
        for index, source_id in enumerate(identifiers):
            notes = {0: ["note for first"], len(identifiers) - 1: ["note for last"]}.get(index, [])
            self.assertEqual(self.assertHistory(source_id, self.key, notes)["routing"], self.result)
        entries, events = rows(self.db)
        self.assertEqual({(row[0], row[1]) for row in entries}, {(name, self.key) for name in identifiers})
        self.assertEqual(len(entries), len(identifiers))
        self.assertEqual(len(events), len(identifiers) + 2)

    def test_modified_bytes_preserve_all_versions(self):
        source_id = "supplier:canary"
        # CRLF has exactly the same arithmetic result; identity belongs to the original bytes.
        docs = (self.raw, self.raw.replace(b"\n", b"\r\n"), self.raw.replace(b"$101.00", b"$101.01"))
        self.assertEqual(route(docs[0]), route(docs[1]))
        self.assertNotEqual(route(docs[0]), route(docs[2]))
        self.assertEqual(len({digest(raw) for raw in docs}), 3)
        old_entries = {}
        for i, raw in enumerate(docs):
            self.src.write_bytes(raw)
            key = digest(raw)
            self.assertReceipt(self.submit(source_id)["queue"], source_id, key, True)
            self.assertEqual(append_note(self.db, source_id, key, f"version {i}"), 2)
            for old_hash, snapshot in old_entries.items():
                self.assertEqual(get_entry(self.db, source_id, old_hash), snapshot)
            entry = self.assertHistory(source_id, key, [f"version {i}"])
            self.assertEqual(entry["routing"], route(raw))
            old_entries[key] = copy.deepcopy(entry)
        baseline = rows(self.db)
        self.assertEqual((len(baseline[0]), len(baseline[1])), (3, 6))
        for raw in reversed(docs):
            self.src.write_bytes(raw)
            self.assertReceipt(self.submit(source_id)["queue"], source_id, digest(raw), False)
            self.assertEqual(rows(self.db), baseline)

    def test_same_key_conflict_is_atomic(self):
        source_id = "conflict"
        self.assertReceipt(enqueue_review(self.db, source_id, self.raw, self.result), source_id, self.key, True)
        append_note(self.db, source_id, self.key, "existing note")
        baseline = rows(self.db)
        disputed = dict(self.result, reason="Inconsistent second result on the same document bytes.")
        with self.assertRaises(QueueError):
            enqueue_review(self.db, source_id, self.raw, disputed)
        self.assertEqual(rows(self.db), baseline)
        self.assertEqual(self.assertHistory(source_id, self.key, ["existing note"])["routing"], self.result)
        self.assertIsNone(get_entry(self.db, "unrelated", self.key))
        with self.assertRaises(KeyError):
            append_note(self.db, "unrelated", self.key, "must not create an orphan")
        self.assertEqual(rows(self.db), baseline)

    def test_atomic_initial_event_and_retry(self):
        self.submit("existing")
        prior = rows(self.db)
        observed = []
        def interrupt(connection, source_id, key, sequence, kind, note):
            # Observe the uncommitted entry on the actual writing connection before interrupting it.
            seen = connection.execute(
                "SELECT COUNT(*) FROM review_entries WHERE source_document_id=? AND content_hash=?",
                (source_id, key)).fetchone()[0]
            observed.append((source_id, key, sequence, kind, seen))
            raise sqlite3.IntegrityError("deliberate initial-event failure")
        with patch("review_queue._add_event", side_effect=interrupt):
            with self.assertRaises((QueueError, sqlite3.Error)):
                enqueue_review(self.db, "interrupted", self.raw, self.result)
        self.assertEqual(observed, [("interrupted", self.key, 1, "queued", 1)])
        self.assertEqual(rows(self.db), prior)
        self.assertReceipt(self.submit("interrupted")["queue"], "interrupted", self.key, True)
        self.assertHistory("interrupted", self.key, [])
        self.assertHistory("existing", self.key, [])

    def test_only_human_review_enters_queue(self):
        passed = (FIXTURES / "tax_subtotal_half_up.txt").read_bytes()
        self.src.write_bytes(passed)
        expected = route(passed)
        self.assertEqual(expected["route"], "arithmetic_checks_passed")
        self.assertEqual(self.submit("accepted"), expected)
        self.assertFalse(self.db.exists())
        self.src.write_bytes(self.raw)
        plain = self.invoke()
        self.assertEqual(plain.returncode, 0, plain.stderr)
        self.assertEqual(json.loads(plain.stdout), self.result)
        self.assertFalse(self.db.exists())
        self.submit("accepted")
        append_note(self.db, "accepted", self.key, "history of the earlier version")
        prior = rows(self.db)
        self.src.write_bytes(passed)
        self.assertEqual(self.submit("accepted"), expected)
        self.assertEqual(rows(self.db), prior)
        self.assertIsNone(get_entry(self.db, "accepted", digest(passed)))

    def test_replay_recovers_real_hot_rollback_journal(self):
        self.submit("committed")
        append_note(self.db, "committed", self.key, "keep this committed note")
        baseline = rows(self.db)
        original_file = self.db.read_bytes()
        # Force dirty pages onto disk, then lose the writer process without a commit or cleanup.
        crash_writer = """
import os, sqlite3, sys
db = sqlite3.connect(sys.argv[1], isolation_level=None)
if db.execute("PRAGMA journal_mode=DELETE").fetchone()[0] != "delete":
    raise RuntimeError("rollback-journal mode is required")
db.execute("PRAGMA synchronous=FULL")
db.execute("PRAGMA cache_size=3")
db.execute("PRAGMA cache_spill=ON")
page_size = db.execute("PRAGMA page_size").fetchone()[0]
db.execute("BEGIN IMMEDIATE")
db.execute("UPDATE review_entries SET routing_json=? WHERE source_document_id=? AND content_hash=?",
           ('{"uncommitted":true}', "committed", sys.argv[2]))
for sequence in range(3, 35):
    db.execute("INSERT INTO review_events VALUES (?, ?, ?, 'note', ?)",
               ("committed", sys.argv[2], sequence, "x" * (page_size * 3)))
os._exit(73)
"""
        stopped = subprocess.run([sys.executable, "-I", "-B", "-c", crash_writer, str(self.db), self.key],
                                 capture_output=True, timeout=15)
        self.assertEqual(stopped.returncode, 73, stopped.stderr)
        journal = Path(str(self.db) + "-journal")
        self.assertTrue(journal.is_file())
        self.assertNotEqual(self.db.read_bytes(), original_file)
        with journal.open("rb") as handle:
            self.assertEqual(handle.read(8), bytes.fromhex("d9d505f920a163d7"))
        spilled_file, hot_journal = self.db.read_bytes(), journal.read_bytes()
        with self.assertRaises(QueueError):
            get_entry(self.db, "committed", self.key)
        self.assertEqual(self.db.read_bytes(), spilled_file)
        self.assertEqual(journal.read_bytes(), hot_journal)
        # The next production write must drive SQLite recovery before classifying the replay.
        self.assertReceipt(self.submit("committed")["queue"], "committed", self.key, False)
        self.assertEqual(rows(self.db), baseline)
        self.assertEqual(self.assertHistory("committed", self.key, ["keep this committed note"])["routing"], self.result)
        self.assertReceipt(self.submit("fresh")["queue"], "fresh", self.key, True)
        self.assertHistory("fresh", self.key, [])

    def test_queue_arguments_and_existing_files(self):
        for options in (("--queue", str(self.db)), ("--source-document-id", "only-id"),
                        ("--queue", str(self.db), "--source-document-id", "  ")):
            with self.subTest(options=options):
                run = self.invoke(*options)
                self.assertEqual(run.returncode, 2)
                self.assertEqual(run.stdout, b"")
                self.assertFalse(self.db.exists())
        run = self.invoke("--queue", str(self.src), "--source-document-id", "alias-check")
        self.assertNotEqual(run.returncode, 0)
        self.assertEqual(run.stdout, b"")
        self.assertEqual(self.src.read_bytes(), self.raw)
        foreign = self.root / "unrelated.sqlite"
        with closing(sqlite3.connect(foreign)) as conn:
            self.assertEqual(conn.execute("PRAGMA journal_mode=WAL").fetchone(), ("wal",))
            conn.execute("CREATE TABLE owned_elsewhere (data TEXT)")
            conn.commit()
        prior = foreign.read_bytes()
        prior_files = sorted(self.root.iterdir())
        rejected = self.invoke("--queue", str(foreign), "--source-document-id", "foreign")
        self.assertEqual(rejected.returncode, 3)
        self.assertEqual(rejected.stdout, b"")
        self.assertEqual(foreign.read_bytes(), prior)
        self.assertEqual(sorted(self.root.iterdir()), prior_files)
        self.assertEqual(self.src.read_bytes(), self.raw)

        self.submit("owned")
        alias = self.root / "alias.sqlite"
        os.link(self.db, alias)
        locked_state = self.db.read_bytes()
        for destination in (alias, self.db):
            with self.subTest(link=destination.name):
                attempt = self.invoke("--queue", str(destination), "--source-document-id", "other")
                self.assertEqual(attempt.returncode, 3)
                self.assertEqual(attempt.stdout, b"")
                self.assertEqual(self.db.read_bytes(), locked_state)
                self.assertEqual(alias.read_bytes(), locked_state)
        alias.unlink()
        self.assertReceipt(self.submit("owned")["queue"], "owned", self.key, False)
        self.assertHistory("owned", self.key, [])

    def test_concurrent_duplicates_versions_and_notes(self):
        changed = self.raw.replace(b"\n", b"\r\n")
        changed_path = self.root / "crlf.txt"
        changed_path.write_bytes(changed)
        work = [("A", self.raw), ("B", self.raw), ("A", changed)] * 3
        barrier = threading.Barrier(len(work))
        def submit_one(args):
            source_id, raw = args
            barrier.wait(timeout=8)
            return self.submit(source_id, invoice=self.src if raw == self.raw else changed_path)["queue"]
        with ThreadPoolExecutor(max_workers=len(work)) as pool:
            results = list(pool.map(submit_one, work))
        expected = {(source_id, digest(raw)) for source_id, raw in work}
        for i, (source_id, raw) in enumerate(work):
            self.assertIs(type(results[i]["created"]), bool)
            self.assertReceipt(results[i], source_id, digest(raw), results[i]["created"])
        self.assertEqual(sorted((r["source_document_id"], r["content_hash"]) for r in results if r["created"]),
                         sorted(expected))
        initial_entries, initial_events = rows(self.db)
        self.assertEqual(len(initial_entries), 3)
        self.assertEqual(len(initial_events), 3)
        notes = [f"worker {n}" for n in range(6)]
        note_barrier = threading.Barrier(len(notes))
        def add_one(note):
            note_barrier.wait(timeout=8)
            return append_note(self.db, "A", self.key, note)
        with ThreadPoolExecutor(max_workers=len(notes)) as pool:
            indexes = list(pool.map(add_one, notes))
        self.assertEqual(sorted(indexes), list(range(2, 8)))
        ordered = [note for _, note in sorted(zip(indexes, notes))]
        self.assertHistory("A", self.key, ordered)
        self.assertHistory("A", digest(changed), [])
        self.assertHistory("B", self.key, [])
        self.assertEqual(rows(self.db)[0], initial_entries)
        with closing(sqlite3.connect(self.db)) as db:
            self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])
