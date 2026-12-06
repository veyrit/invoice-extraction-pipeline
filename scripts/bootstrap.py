"""Create or reuse a CPython 3.13 .venv and load the exact local pure-Python wheel."""

import base64
import csv
import fcntl
import hashlib
import io
import os
import platform
import subprocess
import sys
import sysconfig
import tempfile
import venv
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WHEEL = "pypdf-6.21.4-py3-none-any.whl"
DIGEST = "33e4fb41ca352810eb4e9838aa0d82d6888a5f8bf682f43e99cce5faa666255c"
LOCK_DIGEST = "79d3a0ee51e100fa8831cbab26e091b5b6a29c7c03fb4c27532c6a5a298c6759"
DIST_INFO = "pypdf-6.21.4.dist-info"
PTH_NAME = "veyrit-pypdf.pth"


def require(condition, message):
    if not condition:
        raise SystemExit(message)


def realfile(path):
    require(path.resolve() == path and path.is_file(), f"Missing or redirected file: {path}")
    return path.read_bytes()


def verify_wheel():
    require(hashlib.sha256(realfile(ROOT / "requirements.lock")).hexdigest() == LOCK_DIGEST,
            "requirements.lock differs from the pinned CPython 3.13 dependency set.")
    archive = ROOT / "vendor" / WHEEL
    data = realfile(archive)
    require(hashlib.sha256(data).hexdigest() == DIGEST, "The bundled wheel differs from the upstream SHA-256.")
    # Independently check the membership, sizes and digests recorded by the publisher.
    with zipfile.ZipFile(io.BytesIO(data)) as wheel:
        record = DIST_INFO + "/RECORD"
        rows = list(csv.reader(io.StringIO(wheel.read(record).decode("utf-8"), newline="")))
        names = wheel.namelist()
        require(len(set(names)) == len(names) == len(rows) == 64 and
                all(len(row) == 3 for row in rows) and sorted(r[0] for r in rows) == sorted(names),
                "Wheel RECORD membership differs from the archive.")
        for name, expected, length in rows:
            if name == record:
                require(expected == length == "", "RECORD must omit its own digest and size.")
            else:
                content = wheel.read(name)
                digest = base64.urlsafe_b64encode(hashlib.sha256(content).digest()).decode().rstrip("=")
                require(expected == "sha256=" + digest and length == str(len(content)),
                        f"Invalid wheel RECORD entry: {name}")
    return archive


def add_wheel_path(site, archive, env_dir):
    entry = site / PTH_NAME
    relative = os.path.relpath(archive, site)
    require(relative.startswith("..") and "\n" not in relative and "\r" not in relative,
            "Wheel path must be a single relative non-executable line.")
    expected = (relative + "\n").encode("ascii")
    contents = list(site.iterdir())
    require(not contents or contents == [entry], f"Unexpected third-party or startup file in {site}")
    if not contents:
        # Publish an already complete file atomically without replacing a concurrent file.
        with tempfile.NamedTemporaryFile(dir=env_dir) as temp:
            temp.write(expected)
            temp.flush()
            os.fsync(temp.fileno())
            try:
                os.link(temp.name, entry)
            except FileExistsError:
                pass
    require(realfile(entry) == expected, "Unexpected wheel-path entry in .venv.")
    require((site / relative).resolve(strict=True) == archive, "Wheel-path entry resolves outside its target.")


def configure(env_dir, archive):
    cfg = env_dir / "pyvenv.cfg"
    action = "Reused"
    if not cfg.exists() and not any(env_dir.iterdir()):
        venv.EnvBuilder(with_pip=False, symlinks=True).create(env_dir)
        action = "Created"
    config = dict(line.split(" = ", 1) for line in realfile(cfg).decode().splitlines() if " = " in line)
    require(config.get("include-system-site-packages") == "false", "System site packages must be disabled.")
    python = env_dir / "bin/python"
    require(python.resolve(strict=True) == Path(sys._base_executable).resolve(strict=True),
            "The existing environment uses a different base interpreter.")
    # Inspect *all* site paths before launching the reused interpreter, including startup files.
    base_vars = {"base": str(env_dir), "platbase": str(env_dir)}
    sites = {Path(sysconfig.get_path(key, scheme="venv", vars=base_vars)).resolve(strict=True)
             for key in ("purelib", "platlib")}
    for site in sorted(sites):
        require(site.is_relative_to(env_dir) and site.is_dir(), "Unexpected site-packages location.")
        add_wheel_path(site, archive, env_dir)

    probe = """
import importlib.metadata as md, os, pathlib, sys
import pypdf
from pypdf import PdfReader
env_dir, archive = map(pathlib.Path, sys.argv[1:])
dist = sorted((d.metadata['Name'], d.version) for d in md.distributions())
valid = (sys.implementation.name == 'cpython' and sys.version_info[:2] == (3, 13)
         and pathlib.Path(sys.prefix) == env_dir and sys.prefix != sys.base_prefix
         and dist == [('pypdf', '6.21.4')] and pypdf.__version__ == '6.21.4'
         and pathlib.Path(pypdf.__file__) == archive / 'pypdf' / '__init__.py'
         and PdfReader.__module__ == 'pypdf._reader')
if not valid:
    raise SystemExit('Unexpected interpreter, import source or installed distribution set.')
"""
    subprocess.run([python, "-I", "-B", "-c", probe, str(env_dir), str(archive)],
                   cwd=ROOT, check=True, timeout=30,
                   env={k: v for k, v in os.environ.items() if not k.startswith("PYTHON")})
    print(f"{action} .venv offline: CPython 3.13; pypdf 6.21.4; wheel sha256={DIGEST}; "
          "64 RECORD entries verified; 1 third-party distribution.")


def main():
    require(platform.python_implementation() == "CPython" and sys.version_info[:2] == (3, 13),
            "Use CPython 3.13 to bootstrap this project.")
    archive = verify_wheel()
    env_dir = ROOT / ".venv"
    require(env_dir.resolve() == env_dir, "The repo-local .venv cannot be a symlink.")
    env_dir.mkdir(mode=0o700, exist_ok=True)
    descriptor = os.open(env_dir, os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX)
        configure(env_dir, archive)
    finally:
        os.close(descriptor)


if __name__ == "__main__":
    main()
