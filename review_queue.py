"""A local SQLite queue of routing evidence and per-version review history."""

import ctypes
import errno
import json
import os
import re
import sqlite3
import stat
import tempfile
from contextlib import closing, contextmanager
from pathlib import Path

from document_identity import content_sha256

APPLICATION_ID = 0x56595251  # VYRQ
SCHEMA_VERSION = 2
DISPOSITIONS = ("correction_requested", "rejected")
SIDECARS = ("-journal", "-wal", "-shm")
ENTRY_SQL = """CREATE TABLE review_entries (
    source_document_id TEXT NOT NULL,
    content_hash TEXT NOT NULL CHECK(length(content_hash) = 64 AND content_hash NOT GLOB '*[^0-9a-f]*'),
    routing_json TEXT NOT NULL,
    PRIMARY KEY (source_document_id, content_hash)
) WITHOUT ROWID"""
LEGACY_EVENT_SQL = """CREATE TABLE review_events (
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


# The new schema extends the event CHECK while retaining all five original columns.
# Python str.strip() treats these Unicode characters as whitespace (CPython 3.13).
_WHITESPACE = "char(9,10,11,12,13,28,29,30,31,32,133,160,5760,8192,8193,8194,8195,8196,8197,8198,8199,8200,8201,8202,8232,8233,8239,8287,12288)"
_TERMINAL_SQL = "('correction_requested','rejected')"
EVENT_SQL = LEGACY_EVENT_SQL.replace(
    "OR (sequence > 1 AND kind = 'note' AND note IS NOT NULL))",
    "OR (sequence > 1 AND kind = 'note' AND note IS NOT NULL)"
    f" OR (sequence > 1 AND kind IN {_TERMINAL_SQL} AND typeof(note) = 'text'"
    f" AND instr(note,char(0)) = 0 AND length(trim(note,{_WHITESPACE})) > 0))"
)
# Check the schema objects verbatim before using a recognized database. SQL enforces
# append-only, contiguous events and terminal finality even between concurrent writers.
PROTECTIONS = {
    "one_terminal_disposition": (
        "index", "CREATE UNIQUE INDEX one_terminal_disposition ON review_events "
        f"(source_document_id,content_hash) WHERE kind IN {_TERMINAL_SQL}"),
    "review_events_append": (
        "trigger", "CREATE TRIGGER review_events_append BEFORE INSERT ON review_events BEGIN "
        "SELECT RAISE(ABORT,'review entry is closed') WHERE EXISTS (SELECT 1 FROM review_events "
        "WHERE source_document_id=NEW.source_document_id AND content_hash=NEW.content_hash "
        f"AND kind IN {_TERMINAL_SQL}); "
        "SELECT RAISE(ABORT,'review history must be contiguous') WHERE NEW.sequence != "
        "(SELECT coalesce(max(sequence),0)+1 FROM review_events WHERE "
        "source_document_id=NEW.source_document_id AND content_hash=NEW.content_hash); END"),
    "review_events_no_update": (
        "trigger", "CREATE TRIGGER review_events_no_update BEFORE UPDATE ON review_events BEGIN "
        "SELECT RAISE(ABORT,'review history is append-only'); END"),
    "review_events_no_delete": (
        "trigger", "CREATE TRIGGER review_events_no_delete BEFORE DELETE ON review_events BEGIN "
        "SELECT RAISE(ABORT,'review history is append-only'); END"),
    "review_entries_no_replace": (
        "trigger", "CREATE TRIGGER review_entries_no_replace BEFORE INSERT ON review_entries "
        "WHEN EXISTS (SELECT 1 FROM review_entries WHERE source_document_id=NEW.source_document_id "
        "AND content_hash=NEW.content_hash) BEGIN SELECT RAISE(ABORT,'queue key already exists'); END"),
    "review_entries_no_delete": (
        "trigger", "CREATE TRIGGER review_entries_no_delete BEFORE DELETE ON review_entries BEGIN "
        "SELECT RAISE(ABORT,'queue entries cannot be deleted'); END"),
    "review_entries_no_update": (
        "trigger", "CREATE TRIGGER review_entries_no_update BEFORE UPDATE ON review_entries BEGIN "
        "SELECT RAISE(ABORT,'routing evidence is immutable'); END"),
}


class QueueError(ValueError):
    """The queue could not safely represent or persist the requested operation."""


def _text(value: object, name: str) -> None:
    if type(value) is not str or not value.strip() or "\x00" in value:
        raise QueueError(f"{name} must be nonblank text without NUL characters")
    try:
        value.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise QueueError(f"{name} must be valid Unicode text") from exc


def validate_source_document_id(source_document_id: str) -> None:
    """Validate an opaque ID without transforming it."""
    _text(source_document_id, "source document ID")


def _check_key(source_document_id: str, content_hash: str) -> None:
    validate_source_document_id(source_document_id)
    if type(content_hash) is not str or re.fullmatch("[0-9a-f]{64}", content_hash) is None:
        raise QueueError("content hash must be a lowercase SHA-256 hex digest")


def _path(db_path) -> Path:
    raw = os.fspath(db_path)
    if type(raw) is not str or not raw.strip() or "\x00" in raw or raw == ":memory:" or raw.startswith("file:"):
        raise QueueError("use a local SQLite file path")
    path = Path(raw).absolute()
    if path.name.endswith(SIDECARS):
        raise QueueError("the queue path names a SQLite sidecar")
    return path


def _storage_files(path: Path):
    return (path, *(Path(str(path) + suffix) for suffix in SIDECARS))


def _check_files(path: Path, source: Path | None = None) -> None:
    source_info = source.stat() if source is not None else None
    for candidate in _storage_files(path):
        try:
            info = candidate.lstat()
        except FileNotFoundError:
            continue
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise QueueError("queue files must be regular files with a single link")
        if source_info is not None and os.path.samestat(info, source_info):
            raise QueueError("queue or SQLite sidecar aliases the input document")


def check_destination(db_path, invoice: Path) -> None:
    _check_files(_path(db_path), invoice)


def _connect(path: Path, mode: str) -> sqlite3.Connection:
    conn = sqlite3.connect(path.as_uri() + "?mode=" + mode, uri=True, isolation_level=None, timeout=15)
    try:
        conn.execute("PRAGMA trusted_schema=OFF")
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA synchronous=FULL")
        return conn
    except BaseException:
        conn.close()
        raise


def _schema(conn: sqlite3.Connection) -> None:
    ident = conn.execute("PRAGMA application_id").fetchone()[0]
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    objects = conn.execute("SELECT type,name,sql FROM sqlite_schema ORDER BY name").fetchall()
    event_sql = LEGACY_EVENT_SQL if version == 1 else EVENT_SQL
    expected = [("table", "review_entries", ENTRY_SQL), ("table", "review_events", event_sql)]
    if version == SCHEMA_VERSION:
        expected.extend((kind, name, sql) for name, (kind, sql) in PROTECTIONS.items())
    if ident != APPLICATION_ID or version not in (1, SCHEMA_VERSION) or objects != sorted(expected, key=lambda row: row[1]):
        raise QueueError("unrecognized review queue schema")


def _protect_history(conn):
    for _, sql in PROTECTIONS.values():
        conn.execute(sql)


def _enable_dispositions(conn):
    # The caller holds BEGIN IMMEDIATE and has verified the exact queue schema.
    if conn.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION:
        return
    conn.execute("ALTER TABLE review_events RENAME TO legacy_review_events")
    conn.execute(EVENT_SQL)
    conn.execute("INSERT INTO review_events (source_document_id,content_hash,sequence,kind,note) "
                 "SELECT source_document_id,content_hash,sequence,kind,note FROM legacy_review_events")
    conn.execute("DROP TABLE legacy_review_events")
    _protect_history(conn)
    conn.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
    _schema(conn)


def _publish_new(source: Path, destination: Path) -> bool:
    # Linux renameat2 with RENAME_NOREPLACE publishes one name atomically,
    # including when independent processes initialize the same queue.
    rename = getattr(ctypes.CDLL(None, use_errno=True), "renameat2", None)
    if rename is None:
        raise QueueError("atomic queue creation requires Linux renameat2")
    rename.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
    rename.restype = ctypes.c_int
    at_fdcwd, no_replace = -100, 1
    if rename(at_fdcwd, os.fsencode(source), at_fdcwd, os.fsencode(destination), no_replace) == 0:
        return True
    error = ctypes.get_errno()
    if error == errno.EEXIST:
        return False
    raise OSError(error, os.strerror(error), str(destination))


def _create_if_missing(path: Path) -> None:
    if path.exists():
        return
    if any(os.path.lexists(sidecar) for sidecar in _storage_files(path)[1:]):
        if path.exists():  # A concurrent creator may already have started its transaction.
            return
        raise QueueError("orphan SQLite sidecar at the requested destination")
    # Publish a complete, initialized 0600 database without replacing an existing path.
    with tempfile.TemporaryDirectory(prefix=".review-queue-", dir=path.parent) as stage:
        fresh = Path(stage) / "queue.sqlite"
        fresh.touch(mode=0o600)
        with closing(_connect(fresh, "rw")) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(ENTRY_SQL)
            conn.execute(EVENT_SQL)
            _protect_history(conn)
            conn.execute(f"PRAGMA application_id={APPLICATION_ID}")
            conn.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
        if not _publish_new(fresh, path):
            return
        directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)


def _check_header(path: Path) -> None:
    # An SQLite read-only open can still create WAL sidecars. Identify our database
    # from its fixed on-disk markers before letting SQLite open an existing file.
    with path.open("rb") as file:
        header = file.read(100)
    if (len(header) != 100 or header[:16] != b"SQLite format 3\x00"
            or int.from_bytes(header[60:64], "big") not in (1, SCHEMA_VERSION)
            or int.from_bytes(header[68:72], "big") != APPLICATION_ID):
        raise QueueError("unrecognized review queue header")


def _inspect_before_write(path: Path) -> None:
    try:
        with closing(_connect(path, "ro")) as inspect:
            inspect.execute("BEGIN")
            _schema(inspect)
    except sqlite3.OperationalError as exc:
        if exc.sqlite_errorcode != sqlite3.SQLITE_READONLY_ROLLBACK:
            raise
        # Only a writer can recover a marked queue with a hot rollback journal.
        # The write transaction rechecks the full schema after SQLite's recovery.


@contextmanager
def _transaction(db_path, *, create: bool = False, write: bool = False):
    path = _path(db_path)
    # A queue is always on disk. Read operations never create storage.
    try:
        if create:
            _create_if_missing(path)
        _check_files(path)
        if not path.exists():
            raise FileNotFoundError(path)
        _check_header(path)
        if write:
            _inspect_before_write(path)
        with closing(_connect(path, "rw" if write else "ro")) as conn, conn:
            conn.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            _schema(conn)
            yield conn
    except sqlite3.Error as exc:
        if not write and getattr(exc, "sqlite_errorcode", None) == sqlite3.SQLITE_READONLY_ROLLBACK:
            raise QueueError("interrupted queue requires recovery by a writable queue operation") from exc
        raise QueueError(f"SQLite operation failed: {exc}") from exc


def _routing_json(routing: dict) -> str:
    if type(routing) is not dict or routing.get("route") != "human_review":
        raise QueueError("only human-review routing results may enter the queue")
    try:
        encoded = json.dumps(routing, sort_keys=True, separators=(",", ":"), allow_nan=False)
        if json.loads(encoded) != routing:
            raise QueueError("routing result must contain only JSON data")
        return encoded
    except (TypeError, ValueError, RecursionError) as exc:
        raise QueueError("routing result must contain only JSON data") from exc


def _add_event(conn, source_document_id, content_hash, sequence, kind, note):
    conn.execute(
        "INSERT INTO review_events (source_document_id, content_hash, sequence, kind, note) "
        "VALUES (?, ?, ?, ?, ?)", (source_document_id, content_hash, sequence, kind, note),
    )


def enqueue_review(db_path, source_document_id: str, document: bytes, routing: dict) -> dict:
    """Queue a human-review result once. Reject conflicting evidence on replay."""
    digest = content_sha256(document)
    return _enqueue_digest(db_path, source_document_id, digest, routing)


def _enqueue_digest(db_path, source_document_id: str, digest: str, routing: dict) -> dict:
    """Store only a digest computed by the trusted input reader."""
    return _enqueue_rows(db_path, ((source_document_id, digest, routing),))[0]


def _enqueue_batch(db_path, rows) -> None:
    """Atomically store the review subset from a trusted batch reader."""
    _enqueue_rows(db_path, rows)


def _enqueue_rows(db_path, rows):
    prepared = []
    for source_document_id, digest, routing in rows:
        _check_key(source_document_id, digest)
        prepared.append((source_document_id, digest, _routing_json(routing)))
    if not prepared:
        return []
    with _transaction(db_path, create=True, write=True) as conn:
        return _store_rows(conn, prepared)


def _store_rows(conn, prepared):
    receipts = []
    for source_document_id, digest, data in prepared:
        key = (source_document_id, digest)
        prior = conn.execute(
            "SELECT routing_json FROM review_entries WHERE source_document_id=? AND content_hash=?", key,
        ).fetchone()
        created = prior is None
        if created:
            conn.execute(
                "INSERT INTO review_entries (source_document_id, content_hash, routing_json) VALUES (?, ?, ?)",
                (*key, data),
            )
            _add_event(conn, *key, 1, "queued", None)
        elif prior[0] != data:
            raise QueueError("different routing evidence already exists for this source ID and content hash")
        receipts.append({"source_document_id": source_document_id, "content_hash": digest, "created": created})
    return receipts


def get_entry(db_path, source_document_id: str, content_hash: str) -> dict | None:
    """Read the entry and ordered history for one exact version in one snapshot."""
    _check_key(source_document_id, content_hash)
    key = (source_document_id, content_hash)
    with _transaction(db_path) as conn:
        row = conn.execute(
            "SELECT routing_json FROM review_entries WHERE source_document_id=? AND content_hash=?", key,
        ).fetchone()
        if row is None:
            return None
        events = conn.execute(
            "SELECT sequence,kind,note FROM review_events WHERE source_document_id=? AND content_hash=? "
            "ORDER BY sequence", key,
        ).fetchall()
    return {"source_document_id": source_document_id, "content_hash": content_hash, "routing": json.loads(row[0]),
            "history": [_event(seq, kind, note) for seq, kind, note in events]}


def append_note(db_path, source_document_id: str, content_hash: str, note: str) -> int:
    """Append a note without changing the saved routing evidence."""
    _check_key(source_document_id, content_hash)
    _text(note, "note")
    key = (source_document_id, content_hash)
    with _transaction(db_path, write=True) as conn:
        last = conn.execute(
            "SELECT max(sequence) FROM review_events WHERE source_document_id=? AND content_hash=?", key,
        ).fetchone()[0]
        if last is None:
            raise KeyError("unknown review entry")
        sequence = last + 1
        _add_event(conn, *key, sequence, "note", note)
    return sequence


def _event(sequence, kind, text):
    if kind in DISPOSITIONS:
        return {"sequence": sequence, "kind": kind, "reason": text}
    return {"sequence": sequence, "kind": kind, "note": text}


def _status(kind):
    if kind in DISPOSITIONS:
        return kind
    if kind in ("queued", "note"):
        return "open"
    raise QueueError("missing or unrecognized review history")


def list_entries(db_path) -> list[dict]:
    """List committed keys and their current status in stable binary key order."""
    with _transaction(db_path) as conn:
        rows = conn.execute(
            "SELECT e.source_document_id,e.content_hash,"
            "(SELECT v.kind FROM review_events v WHERE v.source_document_id=e.source_document_id "
            "AND v.content_hash=e.content_hash ORDER BY v.sequence DESC LIMIT 1) "
            "FROM review_entries e ORDER BY e.source_document_id COLLATE BINARY,e.content_hash COLLATE BINARY"
        ).fetchall()
    return [{"source_document_id": sid, "content_hash": digest, "status": _status(kind)}
            for sid, digest, kind in rows]


def inspect_entry(db_path, source_document_id: str, content_hash: str) -> dict | None:
    """Return the routing evidence, ordered events and status from one read snapshot."""
    entry = get_entry(db_path, source_document_id, content_hash)
    if entry is not None:
        history = entry["history"]
        entry["status"] = _status(history[-1]["kind"] if history else None)
    return entry


def record_disposition(db_path, source_document_id: str, content_hash: str,
                       disposition: str, reason: str) -> dict:
    """Close an exact version once. An identical retry returns the original receipt."""
    _check_key(source_document_id, content_hash)
    if type(disposition) is not str or disposition not in DISPOSITIONS:
        raise QueueError("disposition must be correction_requested or rejected")
    _text(reason, "reviewer reason")
    key = (source_document_id, content_hash)
    with _transaction(db_path, write=True) as conn:
        last = conn.execute(
            "SELECT sequence,kind,note FROM review_events "
            "WHERE source_document_id=? AND content_hash=? ORDER BY sequence DESC LIMIT 1", key,
        ).fetchone()
        if last is None:
            raise KeyError("unknown review entry")
        sequence, kind, text = last
        if _status(kind) == "open":
            _enable_dispositions(conn)
            sequence += 1
            _add_event(conn, *key, sequence, disposition, reason)
        elif (kind, text) != (disposition, reason):
            raise QueueError("entry already closed with a different disposition or reason")
    return {"source_document_id": source_document_id, "content_hash": content_hash,
            "status": disposition, "sequence": sequence, "reason": reason}
