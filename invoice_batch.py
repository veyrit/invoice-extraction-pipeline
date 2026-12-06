"""Process a synthetic batch and atomically publish a deterministic provenance manifest."""

import fcntl
import hashlib
import json
import os
import stat
import tempfile
from contextlib import ExitStack, contextmanager
from pathlib import Path, PurePosixPath

from invoice_pipeline import LocalMockExtractor, process_invoice, process_replay
from invoice_replay import MAX_PAYLOAD, MAX_SOURCE
from review_queue import (
    SIDECARS, QueueError, _enqueue_batch, _path, _publish_new, _storage_files, check_destination,
    validate_source_document_id,
)

MAX_JOB_BYTES = 1_048_576


class BatchError(ValueError):
    """The batch description, inputs, or publication destination is invalid."""


def _canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True,
                      allow_nan=False).encode("utf-8")


def _unique(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise BatchError("duplicate key in batch JSON")
        obj[key] = value
    return obj


def _no_numbers(_):
    raise BatchError("batch JSON uses string fields only")


def _parse_job(stream):
    raw = stream.read(MAX_JOB_BYTES + 1)
    if len(raw) > MAX_JOB_BYTES:
        raise BatchError("batch JSON exceeds 1 MiB")
    try:
        job = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique, parse_int=_no_numbers,
                         parse_float=_no_numbers, parse_constant=_no_numbers)
    except (UnicodeError, json.JSONDecodeError, RecursionError) as error:
        raise BatchError("invalid UTF-8 batch JSON") from error
    if type(job) is not dict or job.keys() != {"documents"} or type(job["documents"]) is not list:
        raise BatchError("batch JSON must have one documents array")
    return job["documents"]


def _relative(value):
    if type(value) is not str or not value or "\x00" in value or "\\" in value:
        raise BatchError("expected a relative POSIX input path")
    try:
        value.encode("utf-8")
    except UnicodeEncodeError as error:
        raise BatchError("input path must be valid Unicode") from error
    path = PurePosixPath(value)
    if path.is_absolute() or not path.parts or ".." in path.parts or path.as_posix() != value:
        raise BatchError("input path must be canonical and stay inside the job directory")
    return path


@contextmanager
def _regular_file(path, *, dir_fd=None):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=dir_fd)
    with os.fdopen(fd, "rb") as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise BatchError("batch inputs and existing manifests must be regular files")
        yield stream


@contextmanager
def _job_input(directory, path):
    # Resolve each component relative to the already-opened parent. A symlink in
    # an input path cannot redirect an invoice or replay outside the job root.
    with ExitStack() as stack:
        for component in path.parts[:-1]:
            directory = os.open(component, os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW,
                                dir_fd=directory)
            stack.callback(os.close, directory)
        with _regular_file(path.name, dir_fd=directory) as stream:
            yield stream


def _snapshot(directory, path, limit):
    with _job_input(directory, path) as stream:
        data = stream.read() if limit is None else stream.read(limit + 1)
        hasher = hashlib.sha256(data)
        size = len(data)
        # Keep only a validation prefix of an oversized replay-mode input,
        # but record the digest and size of the entire same opened file.
        if limit is not None and len(data) > limit:
            for block in iter(lambda: stream.read(65_536), b""):
                hasher.update(block)
                size += len(block)
    return data, hasher.hexdigest(), size


def _validate_documents(directory, docs, sources):
    rows = []
    keys = set()
    for spec in docs:
        if type(spec) is not dict or spec.keys() not in (
                {"source_document_id", "invoice"}, {"source_document_id", "invoice", "replay_json"}):
            raise BatchError("a document requires source_document_id and invoice, with optional replay_json")
        source_id = spec["source_document_id"]
        validate_source_document_id(source_id)
        invoice = _relative(spec["invoice"])
        sources.add(invoice)
        is_replay = "replay_json" in spec
        document, content_hash, size = _snapshot(directory, invoice, MAX_SOURCE if is_replay else None)
        key = (source_id, content_hash)
        if key in keys:
            raise BatchError("duplicate source_document_id and content_hash in batch")
        keys.add(key)
        row = {"source_document_id": source_id, "invoice": str(invoice), "content_hash": content_hash,
               "size_bytes": size}
        expect_pdf = invoice.suffix.lower() == ".pdf"
        if is_replay:
            replay = _relative(spec["replay_json"])
            sources.add(replay)
            payload, payload_hash, payload_size = _snapshot(directory, replay, MAX_PAYLOAD)
            row["replay_json"] = {"path": str(replay), "sha256": payload_hash, "size_bytes": payload_size}
            row["routing"] = process_replay(document, payload, expect_pdf=expect_pdf)
        else:
            row["routing"] = process_invoice(document, LocalMockExtractor(expect_pdf=expect_pdf))
        rows.append(row)
    rows.sort(key=lambda row: (row["source_document_id"], row["content_hash"]))
    return rows


def _existing_manifest(output, encoded):
    try:
        with _regular_file(output) as stream:
            if stream.read(len(encoded) + 1) != encoded:
                raise BatchError("existing manifest differs from batch evidence")
    except FileNotFoundError:
        return False
    return True


def _separate_destinations(output, queue_path, inputs):
    if queue_path is not None:
        stores = _storage_files(_path(queue_path))
        if output in {file.resolve() for file in stores}:
            raise BatchError("manifest aliases the queue or a SQLite sidecar")
        for path in inputs:
            check_destination(queue_path, path)
    for path in inputs:
        if output == path or (output.exists() and output.samefile(path)):
            raise BatchError("manifest aliases a batch input")
    if queue_path is not None and output.exists():
        check_destination(queue_path, output)


def run_batch(job_path, manifest_path, queue_path=None):
    """Return summary counts and the digest of the canonical manifest body."""
    manifest = Path(manifest_path)
    if manifest.name.endswith(SIDECARS):
        raise BatchError("manifest path names a reserved SQLite sidecar")
    job = Path(job_path)
    root = job.parent.resolve(strict=True)
    directory = os.open(root, os.O_DIRECTORY | os.O_RDONLY)
    sources = {PurePosixPath(job.name)}
    try:
        with _regular_file(job.name, dir_fd=directory) as stream:
            docs = _parse_job(stream)
        rows = _validate_documents(directory, docs, sources)
    finally:
        os.close(directory)

    body = {"schema_version": 1, "documents": rows}
    manifest_sha = hashlib.sha256(_canonical(body)).hexdigest()
    encoded = _canonical({**body, "manifest_sha256": manifest_sha}) + b"\n"
    reviews = [(row["source_document_id"], row["content_hash"], row["routing"])
               for row in rows if row["routing"]["route"] == "human_review"]
    output = manifest.parent.resolve(strict=True) / manifest.name
    out_dir = os.open(output.parent, os.O_DIRECTORY | os.O_RDONLY)
    try:
        # Cooperating batch writers serialize the check, optional queue commit and
        # publication in this directory. Existing or concurrent files are never replaced.
        fcntl.flock(out_dir, fcntl.LOCK_EX)
        _separate_destinations(output, queue_path, [root / path for path in sources])
        with ExitStack() as stack:
            exists = _existing_manifest(output, encoded)
            if not exists:
                stage = Path(stack.enter_context(tempfile.TemporaryDirectory(dir=output.parent,
                                                                            prefix=".invoice-batch-")))
                staged = stage / "manifest.json"
                with open(staged, "xb", opener=lambda path, flags: os.open(path, flags, 0o600)) as stream:
                    stream.write(encoded)
                    stream.flush()
                    os.fsync(stream.fileno())
            if queue_path is not None:
                _enqueue_batch(queue_path, reviews)
            try:
                if not exists and not _publish_new(staged, output):
                    # An independent file creator raced publication. Only identical
                    # bytes can represent this completed batch.
                    if not _existing_manifest(output, encoded):
                        raise BatchError("manifest destination changed during publication")
                os.fsync(out_dir)
            except (OSError, BatchError, QueueError) as error:
                if queue_path is not None and reviews:
                    raise BatchError(f"queue transaction committed; manifest publication unconfirmed: {error}") from error
                raise
    finally:
        os.close(out_dir)
    return {"manifest_sha256": manifest_sha, "documents": len(rows), "human_review": len(reviews)}
