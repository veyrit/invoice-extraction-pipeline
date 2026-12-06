"""Exercise the human review policy through the CLI and reopened SQLite storage."""
import hashlib
import json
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

import review_queue as queue

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests/fixtures/synthetic"

# Fixed copy of the two Step 5 DDL statements. Building v1 without current
# application code makes the compatibility check independent of the new writer.
V1_ENTRIES = """CREATE TABLE review_entries (
    source_document_id TEXT NOT NULL,
    content_hash TEXT NOT NULL CHECK(length(content_hash) = 64 AND content_hash NOT GLOB '*[^0-9a-f]*'),
    routing_json TEXT NOT NULL,
    PRIMARY KEY (source_document_id, content_hash)
) WITHOUT ROWID"""
V1_EVENTS = """CREATE TABLE review_events (
    source_document_id TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    sequence INTEGER NOT NULL,
    kind TEXT NOT NULL,
    note TEXT,
    PRIMARY KEY (source_document_id, content_hash, sequence),
    FOREIGN KEY (source_document_id, content_hash)
        REFERENCES review_entries (source_document_id, content_hash),
    CHECK ((sequence = 1 AND kind = 'queued' AND note IS NULL)
        OR (sequence > 1 AND kind = 'note' AND note IS NOT NULL))
) WITHOUT ROWID"""


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def snapshot(db):
    with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as conn:
        entries = conn.execute("SELECT source_document_id,content_hash,routing_json FROM review_entries "
                               "ORDER BY source_document_id,content_hash").fetchall()
        events = conn.execute("SELECT source_document_id,content_hash,sequence,kind,note FROM review_events "
                              "ORDER BY source_document_id,content_hash,sequence").fetchall()
        return conn.execute("PRAGMA user_version").fetchone()[0], entries, events


class DispositionTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name)
        self.db = self.path / "review.sqlite"
        self.source = self.path / "invoice.txt"
        self.good = (FIXTURES / "tax_subtotal_half_up.txt").read_bytes()
        self.bad = self.good.replace(b"Declared tax | $0.01", b"Declared tax | $0.02")
        self.assertNotEqual(self.good, self.bad)
        self.source_id = " supplier/017 "
        self.key = digest(self.bad)
        self.routing = {"route": "human_review", "reason_code": "TAX_MISMATCH",
                        "computed_tax_cents": 1, "declared_tax_cents": 2}

    def cli(self, *args, error=False):
        run = subprocess.run([sys.executable, "-B", "-m", "invoice_pipeline", *map(str, args)],
                             cwd=ROOT, capture_output=True, timeout=25)
        if error:
            self.assertNotEqual(run.returncode, 0)
            self.assertEqual(run.stdout, b"")
            self.assertTrue(run.stderr.strip())
            self.assertNotIn(b"Traceback (most recent call last)", run.stderr)
            return
        self.assertEqual(run.returncode, 0, run.stderr.decode(errors="replace"))
        return json.loads(run.stdout)

    def queue_cli(self, action, *args, key=None, error=False):
        if key is not None:
            args = ("--source-document-id", key[0], "--content-hash", key[1], *args)
        return self.cli("queue", action, "--queue", self.db, *args, error=error)

    def test_correction_lifecycle_cli(self):
        self.source.write_bytes(self.bad)
        options = ("--queue", self.db, "--source-document-id", self.source_id)
        key = (self.source_id, self.key)
        bad = self.cli(self.source, *options)
        receipt = bad.pop("queue")
        self.assertEqual(receipt, {"source_document_id": key[0], "content_hash": key[1], "created": True})
        self.assertEqual((bad["route"], bad["reason_code"]), ("human_review", "TAX_MISMATCH"))
        self.assertEqual(self.queue_cli("list"), {"entries": [
            {"source_document_id": key[0], "content_hash": key[1], "status": "open"}]})
        self.assertEqual(self.queue_cli("note", "--note", "compare line 2", key=key), {"sequence": 2})
        before = snapshot(self.db)
        reason = "  Supplier must reconcile the declared tax.  "
        args = ("--disposition", "correction_requested", "--reason", reason)
        closed = self.queue_cli("dispose", *args, key=key)
        self.assertEqual(closed, {"source_document_id": key[0], "content_hash": key[1],
                                  "sequence": 3, "status": "correction_requested", "reason": reason})
        show = self.queue_cli("show", key=key)
        self.assertEqual(show["routing"], bad)
        self.assertEqual(show["status"], "correction_requested")
        self.assertEqual(show["history"], [
            {"sequence": 1, "kind": "queued", "note": None},
            {"sequence": 2, "kind": "note", "note": "compare line 2"},
            {"sequence": 3, "kind": "correction_requested", "reason": reason}])
        after = snapshot(self.db)
        self.assertEqual(after[1], before[1])
        self.assertEqual(after[2], before[2] + [(*key, 3, "correction_requested", reason)])
        self.assertEqual(self.queue_cli("dispose", *args, key=key), closed)
        self.queue_cli("dispose", "--disposition", "rejected", "--reason", reason, key=key, error=True)
        self.queue_cli("note", "--note", "late note", key=key, error=True)
        self.assertFalse(self.cli(self.source, *options)["queue"]["created"])
        self.assertEqual(snapshot(self.db), after)
        self.source.write_bytes(self.good)
        clean = self.cli(self.source, *options)
        clean_hash = digest(self.source.read_bytes())
        self.assertNotEqual(clean_hash, self.key)
        self.assertEqual(clean["route"], "arithmetic_checks_passed")
        self.assertEqual(clean["computed_grand_total_cents"], 11)
        self.assertNotIn("queue", clean)
        self.assertEqual(self.queue_cli("list"), {"entries": [
            {"source_document_id": key[0], "content_hash": key[1], "status": "correction_requested"}]})
        self.queue_cli("show", key=(key[0], clean_hash), error=True)
        self.assertEqual(self.queue_cli("show", key=key), show)
        self.assertEqual(snapshot(self.db), after)

    def test_terminal_policy_and_exact_retry(self):
        queue.enqueue_review(self.db, self.source_id, self.bad, self.routing)
        key = (self.db, self.source_id, self.key)
        before = snapshot(self.db)
        for action in ("accepted", "cleared", "approved", "open", "REJECTED", None, []):
            with self.subTest(action=action), self.assertRaises(queue.QueueError):
                queue.record_disposition(*key, action, "operator chose action")
        for invalid in (None, "", " \t\n", "\u2003", "a\0b", "\ud800", 0):
            with self.subTest(reason=repr(invalid)), self.assertRaises(queue.QueueError):
                queue.record_disposition(*key, "rejected", invalid)
        with self.assertRaises(KeyError):
            queue.record_disposition(self.db, self.source_id, "0" * 64, "rejected", "unknown version")
        self.assertEqual(snapshot(self.db), before)
        reason = "  Needs supplier’s itemization.  "
        receipt = queue.record_disposition(*key, "rejected", reason)
        self.assertEqual(receipt, {"source_document_id": self.source_id, "content_hash": self.key,
                                   "sequence": 2, "status": "rejected", "reason": reason})
        saved = snapshot(self.db)
        self.assertEqual(saved[1], before[1])
        self.assertEqual(saved[2], before[2] + [(self.source_id, self.key, 2, "rejected", reason)])
        self.assertEqual(queue.record_disposition(*key, "rejected", reason), receipt)
        for action, changed in (("correction_requested", reason), ("rejected", reason.strip())):
            with self.subTest(action=action), self.assertRaises(queue.QueueError):
                queue.record_disposition(*key, action, changed)
        with self.assertRaises(queue.QueueError):
            queue.append_note(*key, "late")
        self.assertFalse(queue.enqueue_review(self.db, self.source_id, self.bad, self.routing)["created"])
        with self.assertRaises(queue.QueueError):
            queue.enqueue_review(self.db, self.source_id, self.bad, {**self.routing, "extra_evidence": True})
        self.assertEqual(snapshot(self.db), saved)

    def test_composite_key_isolation_and_list_order(self):
        rows = [("a", self.bad), ("Z", self.bad), ("Z", self.bad + b"\n"), (" a", self.bad)]
        for sid, raw in rows:
            queue.enqueue_review(self.db, sid, raw, self.routing)
        queue.record_disposition(self.db, "Z", self.key, "rejected", "wrong printed tax")
        queue.record_disposition(self.db, "a", self.key, "correction_requested", "check tax")
        expected = [{"source_document_id": sid, "content_hash": sha,
                     "status": {("Z", self.key): "rejected",
                                ("a", self.key): "correction_requested"}.get((sid, sha), "open")}
                    for sid, sha in sorted((sid, digest(raw)) for sid, raw in rows)]
        self.assertEqual(queue.list_entries(self.db), expected)
        self.assertEqual(self.queue_cli("list"), {"entries": expected})
        for summary in expected:
            entry = queue.inspect_entry(self.db, summary["source_document_id"], summary["content_hash"])
            self.assertEqual(entry["status"], summary["status"])
            self.assertEqual(entry["history"][-1]["kind"],
                             "queued" if summary["status"] == "open" else summary["status"])
            self.assertEqual(entry["routing"], self.routing)
        self.assertIsNone(queue.inspect_entry(self.db, "absent", self.key))

    def test_legacy_read_and_transactional_upgrade(self):
        # Legacy evidence is valid JSON in deliberately different serialization.
        # Migrating a schema must preserve the stored bytes as supplied.
        wire = json.dumps(self.routing, indent=2)
        with closing(sqlite3.connect(self.db)) as conn, conn:
            conn.execute(V1_ENTRIES)
            conn.execute(V1_EVENTS)
            conn.execute("PRAGMA application_id=0x56595251")
            conn.execute("PRAGMA user_version=1")
            for sid in (self.source_id, "keep"):
                conn.execute("INSERT INTO review_entries VALUES (?,?,?)", (sid, self.key, wire))
                conn.execute("INSERT INTO review_events VALUES (?,?,1,'queued',NULL)", (sid, self.key))
                conn.execute("INSERT INTO review_events VALUES (?,?,2,'note',?)", (sid, self.key, " old note "))
        before = snapshot(self.db)
        file_bytes = self.db.read_bytes()
        key = (self.source_id, self.key)
        self.assertEqual([row["status"] for row in self.queue_cli("list")["entries"]], ["open", "open"])
        old_view = self.queue_cli("show", key=key)
        self.assertEqual(old_view["routing"], self.routing)
        self.assertEqual(old_view["history"][-1], {"sequence": 2, "kind": "note", "note": " old note "})
        self.assertEqual(self.db.read_bytes(), file_bytes)
        self.assertEqual(list(self.path.iterdir()), [self.db])
        self.queue_cli("dispose", "--disposition", "rejected", "--reason", "nonexistent entry",
                       key=("absent", self.key), error=True)
        self.assertEqual(snapshot(self.db), before)
        def interrupt_terminal_insert(conn, source_id, sha, seq, action, reason):
            self.assertEqual(conn.execute("PRAGMA user_version").fetchone(), (2,))
            self.assertEqual((source_id, sha, seq, action, reason), (*key, 3, "rejected", "migration proof"))
            raise sqlite3.IntegrityError("interrupted terminal insertion")

        with patch.object(queue, "_add_event", side_effect=interrupt_terminal_insert) as insert:
            with self.assertRaises(queue.QueueError):
                queue.record_disposition(self.db, *key, "rejected", "migration proof")
        insert.assert_called_once()
        self.assertEqual(snapshot(self.db), before)
        self.assertEqual(self.queue_cli("show", key=key), old_view)
        self.queue_cli("dispose", "--disposition", "rejected", "--reason", "migration proof", key=key)
        version, entries, events = snapshot(self.db)
        self.assertEqual(version, 2)
        self.assertEqual(entries, before[1])
        self.assertEqual(events, sorted(before[2] + [(*key, 3, "rejected", "migration proof")]))
        self.assertEqual(self.queue_cli("show", key=key)["history"][:-1], old_view["history"])
        self.assertEqual(self.queue_cli("show", key=("keep", self.key))["status"], "open")

    def test_review_kinds_never_gain_an_acceptance_action(self):
        options = ("--queue", self.db, "--source-document-id", self.source_id)
        cases = ((self.bad, (), "TAX_MISMATCH"),
                 (self.good, ("--replay-json", FIXTURES / "replay/invented_amounts.json"), "REPLAY_UNGROUNDED"),
                 (b"\xff\x00 unreadable", (), "UNSUPPORTED_DOCUMENT"))
        for raw, extra, code in cases:
            with self.subTest(code=code):
                self.source.write_bytes(raw)
                entry = self.cli(self.source, *extra, *options)
                self.assertEqual((entry["route"], entry["reason_code"]), ("human_review", code))
                key = (self.source_id, digest(raw))
                before = snapshot(self.db)
                for action in ("accepted", "cleared", "approved"):
                    self.queue_cli("dispose", "--disposition", action, "--reason", "not authorized",
                                   key=key, error=True)
                self.queue_cli("dispose", "--disposition", "rejected", "--reason", "  ", key=key, error=True)
                self.assertEqual(snapshot(self.db), before)
                self.queue_cli("dispose", "--disposition", "rejected", "--reason", code, key=key)
                self.assertFalse(self.cli(self.source, *extra, *options)["queue"]["created"])
                shown = self.queue_cli("show", key=key)
                self.assertEqual(shown["status"], "rejected")
                self.assertEqual(shown["routing"], {k: v for k, v in entry.items() if k != "queue"})

    def test_storage_enforces_immutable_history(self):
        key = (self.source_id, self.key)
        queue.enqueue_review(self.db, self.source_id, self.bad, self.routing)
        queue.append_note(self.db, *key, "Checked original figures")
        open_rows = snapshot(self.db)
        where = " WHERE source_document_id=? AND content_hash=?"
        add_event = "INSERT INTO review_events VALUES (?,?,?,?,?)"
        attempts = [
            ("UPDATE review_entries SET routing_json=?" + where, ('{"route":"accepted"}', *key)),
            ("INSERT OR REPLACE INTO review_entries VALUES (?,?,?)", (*key, '{"route":"cleared"}')),
            ("DELETE FROM review_entries" + where, key),
            ("UPDATE review_events SET note='rewritten'" + where + " AND sequence=2", key),
            ("DELETE FROM review_events" + where + " AND sequence=2", key),
            (add_event, (*key, 4, "note", "skip sequence 3")),
        ]
        for action, note in (("accepted", "manual"), ("cleared", "manual"),
                             ("rejected", ""), ("correction_requested", " \t\u2003"),
                             ("rejected", "reason\x00hidden")):
            attempts.append((add_event, (*key, 3, action, note)))

        def cannot_write(statements):
            # Roll back each probe even if a deliberately weakened schema permits
            # the change. Each assertion sees the same committed starting rows.
            with closing(sqlite3.connect(self.db, isolation_level=None)) as conn:
                for sql, args in statements:
                    with self.subTest(sql=sql, args=args):
                        conn.execute("SAVEPOINT probe")
                        try:
                            with self.assertRaises(sqlite3.IntegrityError):
                                conn.execute(sql, args)
                        finally:
                            conn.execute("ROLLBACK TO probe")
                            conn.execute("RELEASE probe")

        cannot_write(attempts)
        self.assertEqual(snapshot(self.db), open_rows)
        queue.record_disposition(self.db, *key, "rejected", "Original totals differ")
        closed = snapshot(self.db)
        cannot_write(attempts[:5] + [
            (add_event, (*key, 4, "note", "late")),
            (add_event, (*key, 4, "correction_requested", "conflicts")),
            ("UPDATE review_events SET kind='correction_requested'" + where + " AND sequence=3", key),
            ("DELETE FROM review_events" + where + " AND sequence=3", key)])
        self.assertEqual(snapshot(self.db), closed)

    def test_concurrent_finality(self):
        def race(operations):
            barrier = threading.Barrier(len(operations))
            def run(operation):
                barrier.wait(timeout=15)
                try:
                    return operation()
                except queue.QueueError:
                    return None
            with ThreadPoolExecutor(max_workers=len(operations)) as pool:
                return list(pool.map(run, operations))

        for sid in ("exact", "conflict", "note-race"):
            queue.enqueue_review(self.db, sid, self.bad, self.routing)

        def close(sid, action="rejected"):
            return queue.record_disposition(self.db, sid, self.key, action, "same reason")

        exact = race([lambda: close("exact")] * 4)
        self.assertIsNotNone(exact[0])
        self.assertEqual(exact, [exact[0]] * 4)
        self.assertEqual(len(queue.inspect_entry(self.db, "exact", self.key)["history"]), 2)
        conflict = race([lambda: close("conflict"), lambda: close("conflict", "correction_requested")])
        winners = [receipt for receipt in conflict if receipt is not None]
        self.assertEqual(len(winners), 1)
        entry = queue.inspect_entry(self.db, "conflict", self.key)
        self.assertEqual(entry["status"], winners[0]["status"])
        self.assertEqual(len(entry["history"]), 2)
        note, decision = race([lambda: queue.append_note(self.db, "note-race", self.key, "before decision"),
                               lambda: close("note-race")])
        self.assertIsNotNone(decision)
        sequence = 2 if note is None else 3
        self.assertEqual(decision["sequence"], sequence)
        history = queue.inspect_entry(self.db, "note-race", self.key)["history"]
        self.assertEqual(history[-1], {"sequence": sequence, "kind": "rejected", "reason": "same reason"})
        kinds = ["queued", "rejected"] if note is None else ["queued", "note", "rejected"]
        self.assertEqual([event["kind"] for event in history], kinds)
