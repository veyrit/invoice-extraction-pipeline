"""Install the two local wheels in a fresh CPython 3.13 venv and exercise its console script."""
import argparse
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import venv

ROOT = Path(__file__).resolve().parents[1]
APP = "veyrit_invoice_extraction_pipeline-1.0.0-py3-none-any.whl"
PDF = "pypdf-6.21.4-py3-none-any.whl"
PDF_SHA256 = "33e4fb41ca352810eb4e9838aa0d82d6888a5f8bf682f43e99cce5faa666255c"


def require(value, message):
    if not value:
        raise ValueError(message)


def sha(data):
    return hashlib.sha256(data).hexdigest()


@contextmanager
def fresh_venv(path):
    # mkdir reserves the destination. Never reuse or clean a pre-existing venv.
    path.mkdir(mode=0o700)
    try:
        venv.EnvBuilder(with_pip=False, symlinks=True).create(path)
        yield path / "bin/python"
    except BaseException:
        shutil.rmtree(path)
        raise


def run(argv, cwd):
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("PYTHON", "PIP_", "UV_")) and k != "VIRTUAL_ENV"}
    env.update(PIP_CONFIG_FILE=os.devnull, PYTHONNOUSERSITE="1", PYTHONDONTWRITEBYTECODE="1")
    return subprocess.run(list(map(str, argv)), cwd=cwd, env=env, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, stdin=subprocess.DEVNULL, timeout=120, text=True)


def checked(argv, cwd):
    result = run(argv, cwd)
    require(result.returncode == 0, f"{Path(argv[0]).name} failed ({result.returncode}): "
            + (result.stderr.strip() or result.stdout.strip())[-2000:])
    return result.stdout


def install(python, wheels, cwd):
    pip_args = ["--isolated", "--disable-pip-version-check", "--no-input", "--no-cache-dir"]
    install_args = ["install", "--no-index", "--no-deps", "--only-binary=:all:", "--no-compile"]
    # A pip from another local interpreter can target a venv that has no pip.
    launchers = [[sys.executable, "-I", "-B", "-m", "pip"]]
    launchers.extend([p] for p in dict.fromkeys(shutil.which(name) for name in
                                                ("pip3.13", "pip3", "pip")) if p)
    for launcher in launchers:
        info = run([*launcher, "--help"], cwd)
        if info.returncode == 0 and "--python " in info.stdout:
            checked([*launcher, *pip_args, "--python", python, *install_args, *wheels], cwd)
            return

    seeded = run([python, "-I", "-B", "-m", "ensurepip"], cwd)
    if seeded.returncode == 0:
        checked([python, "-I", "-B", "-m", "pip", *pip_args, *install_args, *wheels], cwd)
        return
    uv = shutil.which("uv")
    require(uv, "offline installation needs local pip with --python, CPython 3.13 ensurepip, or uv")
    checked([uv, "--offline", "--no-config", "--no-cache", "pip", "install", "--python", python,
             "--no-index", "--no-deps", "--only-binary", ":all:", "--link-mode", "copy", *wheels], cwd)


PROBE = """
import importlib, importlib.metadata as md, pathlib, site, sys, sysconfig
root, expected_env = map(pathlib.Path, sys.argv[1:])
location = pathlib.Path(sysconfig.get_path('purelib')).resolve()
if (pathlib.Path(sys.prefix).resolve() != expected_env or sys.prefix == sys.base_prefix
        or not location.is_relative_to(expected_env) or site.ENABLE_USER_SITE
        or root in {pathlib.Path(p).resolve() for p in sys.path}
        or sys.implementation.name != 'cpython' or sys.version_info[:2] != (3, 13)):
    raise SystemExit('runtime interpreter or path is not isolated')
project = md.distribution('veyrit-invoice-extraction-pipeline')
entry = [(e.name, e.value) for e in project.entry_points if e.group == 'console_scripts']
if (project.version != '1.0.0' or project.requires != ['pypdf==6.21.4']
        or entry != [('invoice-pipeline', 'invoice_pipeline:main')]
        or md.version('pypdf') != '6.21.4'):
    raise SystemExit('installed metadata differs from release contract')
modules = ('invoice_pipeline', 'invoice_batch', 'invoice_replay', 'invoice_money', 'invoice_tax',
           'tax_rounding', 'review_queue', 'document_identity', 'invoice_errors',
           'invoice_pdf_reader', 'invoice_pdf_layouts', 'pdf_money')
for name in modules:
    source = pathlib.Path(importlib.import_module(name).__file__).resolve()
    if source != location / (name + '.py') or source.read_bytes() != (root / source.name).read_bytes():
        raise SystemExit('installed module differs from checkout: ' + name)
if pathlib.Path(importlib.import_module('pypdf').__file__).resolve() != location / 'pypdf' / '__init__.py':
    raise SystemExit('pypdf imported outside the isolated installation')
"""


def check_cli(console, work):
    src = ROOT / "tests/fixtures/synthetic"
    names = ("invoice_labeled.pdf", "invoice_table.pdf", "tax_requires_correction.txt",
             "tax_subtotal_half_up.txt", "replay/invented_amounts.json", "replay/match.json",
             "correction_batch.json")
    (work / "replay").mkdir()
    for name in names:
        shutil.copyfile(src / name, work / name)

    def cli(*args):
        return json.loads(checked([console, *args], work))

    for name in names[:2]:
        pdf = cli(name)
        require((pdf["route"], pdf["computed_grand_total_cents"]) == ("arithmetic_checks_passed", 11),
                f"installed CLI failed PDF fixture {name}")
    original, corrected = names[2:4]
    bad_replay = cli(corrected, "--replay-json", "replay/invented_amounts.json")
    require((bad_replay["route"], bad_replay["reason_code"]) == ("human_review", "REPLAY_UNGROUNDED"),
            "installed CLI failed the ungrounded replay case")

    db = "review.sqlite"
    source_id = "SYN-CORRECTION"
    queue = ["--queue", db, "--source-document-id", source_id]
    original_hash = sha((work / original).read_bytes())
    corrected_hash = sha((work / corrected).read_bytes())
    key = [*queue, "--content-hash", original_hash]
    first = cli(original, *queue)
    require(first.pop("queue") == {"source_document_id": source_id, "content_hash": original_hash,
                                   "created": True} and first["reason_code"] == "TAX_MISMATCH",
            "installed CLI failed to queue the original invoice")
    reason = "Reconcile the declared tax."
    receipt = cli("queue", "dispose", *key, "--disposition", "correction_requested", "--reason", reason)
    corrected_route = cli(corrected, "--replay-json", "replay/match.json", *queue)
    require(receipt["status"] == "correction_requested" and receipt["reason"] == reason
            and corrected_route["route"] == "arithmetic_checks_passed" and original_hash != corrected_hash
            and "queue" not in corrected_route, "installed CLI failed the independent correction")

    batch = ["batch", "correction_batch.json", "--queue", db, "--manifest", "manifest.json"]
    summary = cli(*batch)
    encoded = (work / "manifest.json").read_bytes()
    require(cli(*batch) == summary and (work / "manifest.json").read_bytes() == encoded,
            "installed batch retry did not reproduce the manifest")
    body = json.loads(encoded)
    digest = body.pop("manifest_sha256")
    canonical = json.dumps(body, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    rows = {(row["source_document_id"], row["content_hash"]): row["routing"] for row in body["documents"]}
    require(digest == sha(canonical) and summary == {"manifest_sha256": digest, "documents": 2, "human_review": 1}
            and rows == {(source_id, original_hash): first, (source_id, corrected_hash): corrected_route},
            "installed CLI manifest provenance differs")
    shown = cli("queue", "show", *key)
    require(shown["routing"] == first and shown["status"] == "correction_requested" and shown["history"] == [
        {"sequence": 1, "kind": "queued", "note": None},
        {"sequence": 2, "kind": "correction_requested", "reason": reason}],
        "installed CLI lost the original decision during re-ingestion")
    return digest


def verify(wheel, destination=None):
    require(sys.implementation.name == "cpython" and sys.version_info[:2] == (3, 13), "use CPython 3.13")
    require(wheel.name == APP, f"expected {APP}")
    app_bytes = wheel.read_bytes()
    pdf_bytes = (ROOT / "vendor" / PDF).read_bytes()
    require(sha(pdf_bytes) == PDF_SHA256, "vendored pypdf SHA-256 differs")
    with tempfile.TemporaryDirectory(prefix="invoice-install-", dir="/tmp") as tmp:
        scratch = Path(tmp)
        work = scratch / "outside checkout"
        work.mkdir()
        require(not work.resolve().is_relative_to(ROOT), "verification cwd must be outside the checkout")
        # A wheel can install interpreter startup files. Establish its identity from
        # the trusted checkout before handing any archive bytes to an installer.
        built = scratch / "rebuilt"
        checked([sys.executable, "-I", "-B", ROOT / "scripts/build_wheel.py", "--out-dir", built], work)
        require(app_bytes == (built / APP).read_bytes(), "supplied wheel differs from this checkout's build")
        pdf = scratch / PDF
        pdf.write_bytes(pdf_bytes)
        wheels = [pdf, built / APP]
        env = scratch / "installation" if destination is None else destination.absolute()
        with fresh_venv(env) as python:
            install(python, wheels, work)
            checked([python, "-I", "-B", "-c", PROBE, ROOT, env.resolve()], work)
            manifest = check_cli(env / "bin/invoice-pipeline", work)
    return {"status": "passed", "version": "1.0.0", "wheel_sha256": sha(app_bytes),
            "vendored_pypdf_sha256": PDF_SHA256, "console": "invoice-pipeline",
            "pdf_layouts": 2, "manifest_sha256": manifest}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--wheel", required=True, type=Path, help="path to the 1.0.0 wheel built from this checkout")
    parser.add_argument("--venv", type=Path, help="create and retain this new venv after verification")
    args = parser.parse_args()
    try:
        print(json.dumps(verify(args.wheel, args.venv), sort_keys=True, separators=(",", ":")))
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
        parser.exit(1, f"installation verification failed: {error}\n")
