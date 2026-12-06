"""A local SQLite queue of immutable routing evidence and per-version review notes."""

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
SCHEMA_VERSION = 1
SIDECARS = ("-journal", "-wal", "-shm")
ENTRY_SQL = """CREATE TABLE review_entries (
    source_document_id TEXT NOT NULL,
    content_hash TEXT NOT NULL CHECK(length(content_hash) = 64 AND content_hash NOT GLOB '*[^0-9a-f]*'),
    routing_json TEXT NOT NULL,
    PRIMARY KEY (source_document_id, content_hash)
) WITHOUT ROWID"""
EVENT_SQL = """CREATE TABLE review_events (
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
    tables = conn.execute("SELECT type,name,sql FROM sqlite_schema ORDER BY name").fetchall()
    expected = [("table", "review_entries", ENTRY_SQL), ("table", "review_events", EVENT_SQL)]
    if (ident, version) != (APPLICATION_ID, SCHEMA_VERSION) or tables != expected:
        raise QueueError("unrecognized review queue schema")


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
            or int.from_bytes(header[60:64], "big") != SCHEMA_VERSION
            or int.from_bytes(header[68:72], "big") != APPLICATION_ID):
        raise QueueError("unrecognized review queue header")


def _inspect_before_write(path: Path) -> None:
    try:
        with closing(_connect(path, "ro")) as inspect:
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
    validate_source_document_id(source_document_id)
    data = _routing_json(routing)
    key = (source_document_id, digest)
    with _transaction(db_path, create=True, write=True) as conn:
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
    return {"source_document_id": source_document_id, "content_hash": digest, "created": created}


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
            "history": [{"sequence": seq, "kind": kind, "note": note} for seq, kind, note in events]}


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
