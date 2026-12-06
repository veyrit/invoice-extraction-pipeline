"""Measure one cold installed CLI batch on a deterministic six-case synthetic workload."""

import argparse
from contextlib import closing
from hashlib import sha256
import json
import os
from pathlib import Path
import platform
import sqlite3
import subprocess
import sys
import tempfile
import time

FIXTURES = Path(__file__).resolve().parents[1] / "tests/fixtures/synthetic"
CLEAN = "tax_subtotal_half_up.txt"
MATCH = "INVOICE_ARITHMETIC_MATCH"
CASES = (
    ("invoice_labeled.pdf", None, MATCH),
    ("invoice_table.pdf", None, MATCH),
    (CLEAN, None, MATCH),
    (CLEAN, "replay/match.json", MATCH),
    ("tax_requires_correction.txt", None, "TAX_MISMATCH"),
    (CLEAN, "replay/invented_amounts.json", "REPLAY_UNGROUNDED"),
)


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def require(condition, message):
    if not condition:
        raise ValueError(message)


def prepare(work, count):
    require(6 <= count <= 6000, "document count must be from 6 through 6000")
    documents, expected = [], []
    files = {}
    for i in range(count):
        invoice, replay, reason = CASES[i % len(CASES)]
        spec = {"source_document_id": f"BENCH-{i:06d}", "invoice": invoice}
        if replay:
            spec["replay_json"] = replay
        documents.append(spec)
        for name in (invoice, replay):
            if name and name not in files:
                raw = (FIXTURES / name).read_bytes()
                target = work / name
                target.parent.mkdir(exist_ok=True)
                target.write_bytes(raw)
                files[name] = {"size_bytes": len(raw), "sha256": sha256(raw).hexdigest()}
        expected.append((spec, reason))
    job_bytes = canonical({"documents": documents}) + b"\n"
    (work / "job.json").write_bytes(job_bytes)
    workload = {"job_sha256": sha256(job_bytes).hexdigest(), "files": files}
    return expected, files, sha256(canonical(workload)).hexdigest()


def verify(work, summary, expected, files):
    manifest = json.loads((work / "manifest.json").read_bytes())
    digest = manifest.pop("manifest_sha256")
    require(digest == sha256(canonical(manifest)).hexdigest(), "manifest checksum mismatch")
    require(manifest["schema_version"] == 1, "unexpected manifest schema")
    rows = manifest["documents"]
    require(len(rows) == len(expected), "manifest row count mismatch")
    reviews = {}
    for row, (spec, reason) in zip(rows, expected, strict=True):
        invoice = spec["invoice"]
        sid = spec["source_document_id"]
        key = (sid, files[invoice]["sha256"])
        require((row["source_document_id"], row["content_hash"]) == key and row["invoice"] == invoice
                and row["size_bytes"] == files[invoice]["size_bytes"], "invoice identity mismatch")
        replay = spec.get("replay_json")
        evidence = {"path": replay, **files[replay]} if replay else None
        require(row.get("replay_json") == evidence, "replay identity mismatch")
        routing = row["routing"]
        route = "arithmetic_checks_passed" if reason == MATCH else "human_review"
        require((routing["route"], routing["reason_code"]) == (route, reason), "unexpected benchmark routing")
        if route == "human_review":
            reviews[key] = canonical(routing).decode()
    require(summary == {"documents": len(rows), "human_review": len(reviews), "manifest_sha256": digest},
            "CLI summary mismatch")
    with closing(sqlite3.connect((work / "review.sqlite").as_uri() + "?mode=ro", uri=True)) as conn:
        actual = {(sid, h): payload for sid, h, payload in conn.execute(
            "SELECT source_document_id,content_hash,routing_json FROM review_entries")}
        require(actual == reviews, "persisted routing mismatch")
        events = list(conn.execute("SELECT source_document_id,content_hash,sequence,kind,note FROM review_events"))
        require(sorted(events) == sorted((*key, 1, "queued", None) for key in reviews), "queue history mismatch")
    return {"documents": len(rows), "human_review": len(reviews), "arithmetic_checks_passed": len(rows)-len(reviews),
            "manifest_sha256": digest}


PROBE = """
import importlib.metadata as md, json, pathlib, platform, sys
dist = md.distribution("veyrit-invoice-extraction-pipeline")
script = pathlib.Path(sys.argv[1])
prefix = pathlib.Path(sys.prefix)
if not (sys.implementation.name == "cpython" and sys.version_info[:2] == (3,13)
        and sys.prefix != sys.base_prefix and dist.version == "1.0.0"
        and md.version("pypdf") == "6.21.4" and pathlib.Path(dist.locate_file("")).resolve().is_relative_to(prefix.resolve())
        and any(dist.locate_file(f).resolve() == script.resolve() for f in dist.files or [])):
    sys.exit("expected the installed 1.0.0 wheel and console script in an isolated CPython 3.13 venv")
print(json.dumps({"python": platform.python_version(), "project": dist.version, "pypdf": md.version("pypdf")}))
"""


def measure(python, work):
    script = python.parent / "invoice-pipeline"
    env = os.environ.copy()
    args = [str(python), "-I", "-B"]
    probe = subprocess.run([*args, "-c", PROBE, str(script)], cwd=work, env=env, capture_output=True, text=True)
    require(probe.returncode == 0, "installed environment check failed: " + probe.stderr.strip())
    environment = {**json.loads(probe.stdout), "kernel_release": platform.release(), "machine": platform.machine(),
                   "platform": sys.platform}
    cmd = [*args, str(script), "batch", "job.json", "--manifest", "manifest.json", "--queue", "review.sqlite"]
    # wait4 reports rusage for this exact child, excluding the probe and other children.
    with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
        start = time.perf_counter_ns()
        with subprocess.Popen(cmd, cwd=work, env=env, stdin=subprocess.DEVNULL, stdout=out, stderr=err) as proc:
            _, status, usage = os.wait4(proc.pid, 0)
            elapsed = time.perf_counter_ns() - start
            proc.returncode = os.waitstatus_to_exitcode(status)
        if proc.returncode:
            err.seek(0)
            raise ValueError("installed batch failed: " + err.read(2048).decode(errors="replace"))
        out.seek(0)
        summary = json.load(out)
    require(elapsed > 0 and usage.ru_maxrss > 0, "child time or peak RSS unavailable")
    return summary, environment, elapsed, usage.ru_maxrss


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--python", required=True, type=Path, help="absolute path to the installed venv's Python")
    parser.add_argument("--output", required=True, type=Path, help="new JSON report path")
    parser.add_argument("--documents", type=int, default=1200, help="6 to 6000 (default 1200)")
    args = parser.parse_args()
    require(sys.platform == "linux", "Linux wait4 peak RSS in KiB is required")
    require(args.python.is_absolute(), "--python must name an absolute venv interpreter")
    require(not os.path.lexists(args.output), "benchmark report already exists")
    with tempfile.TemporaryDirectory(prefix="invoice-cold-") as tmp:
        work = Path(tmp).resolve()
        expected, files, workload_digest = prepare(work, args.documents)
        summary, environment, elapsed, rss = measure(args.python, work)
        contract = verify(work, summary, expected, files)
    contract["workload_sha256"] = workload_digest
    report = {"schema_version": 1, "contract": contract, "environment": environment,
              "measurement": {"elapsed_ns": elapsed, "peak_rss_kib": rss,
                              "documents_per_second": round(args.documents * 1_000_000_000 / elapsed, 3)}}
    encoded = canonical(report) + b"\n"
    # Only expose a complete report, and preserve any competing writer's output.
    with tempfile.TemporaryDirectory(prefix=".invoice-benchmark-", dir=args.output.parent) as tmp:
        staged = Path(tmp) / "report"
        staged.write_bytes(encoded)
        os.link(staged, args.output)
    sys.stdout.buffer.write(encoded)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, sqlite3.Error) as error:
        raise SystemExit(f"benchmark failed: {error}") from None
