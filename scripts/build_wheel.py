"""Build this project's pure-Python wheel with the standard library, directly or via PEP 517."""

import argparse
import base64
import csv
import hashlib
import io
import os
from pathlib import Path
import re
import stat
import tempfile
import tomllib
from zipfile import ZIP_STORED, ZipFile, ZipInfo

ROOT = Path(__file__).resolve().parents[1]
TAG = "py3-none-any"


def _wheel_parts(root):
    with (root / "pyproject.toml").open("rb") as stream:
        config = tomllib.load(stream)
    project = config["project"]
    distribution = re.sub(r"[-_.]+", "_", project["name"]).lower()
    stem = f'{distribution}-{project["version"]}'
    info = stem + ".dist-info"
    modules = config["tool"]["invoice-wheel"]["modules"]
    if len(set(modules)) != len(modules) or not all(re.fullmatch(r"[a-z][a-z0-9_]*", m) for m in modules):
        raise ValueError("expected unique top-level Python module names")
    files = {m + ".py": (root / (m + ".py")).read_bytes() for m in modules}

    headers = [
        "Metadata-Version: 2.4",
        f'Name: {project["name"]}',
        f'Version: {project["version"]}',
        f'Summary: {project["description"]}',
        f'Requires-Python: {project["requires-python"]}',
        f'License-Expression: {project["license"]}',
        *("License-File: " + name for name in project["license-files"]),
        *("Requires-Dist: " + item for item in project["dependencies"]),
        "Description-Content-Type: text/markdown",
    ]
    files[info + "/METADATA"] = ("\n".join(headers) + "\n\n").encode() + (root / project["readme"]).read_bytes()
    for name in project["license-files"]:
        files[info + "/licenses/" + name] = (root / name).read_bytes()
    files[info + "/WHEEL"] = (
        f"Wheel-Version: 1.0\nGenerator: invoice-wheel\nRoot-Is-Purelib: true\nTag: {TAG}\n"
    ).encode()
    scripts = sorted(project["scripts"].items())
    files[info + "/entry_points.txt"] = ("[console_scripts]\n" + "".join(
        f"{name} = {entry}\n" for name, entry in scripts)).encode()
    return f"{stem}-{TAG}.whl", info, files


def _wheel_bytes(root):
    filename, info, files = _wheel_parts(root)
    record = info + "/RECORD"
    index = io.StringIO(newline="")
    writer = csv.writer(index, lineterminator="\n")
    # Archive source modules before the metadata directory; RECORD is always last.
    names = sorted(files, key=lambda name: (name.startswith(info + "/"), name))
    for name in names:
        data = files[name]
        digest = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=").decode("ascii")
        writer.writerow((name, "sha256=" + digest, len(data)))
    writer.writerow((record, "", ""))
    files[record] = index.getvalue().encode()
    archive = io.BytesIO()
    with ZipFile(archive, "w", compression=ZIP_STORED) as wheel:
        for name in [*names, record]:
            # Fixed UNIX headers and stored bytes remove clock, umask, mtime and zlib variation.
            member = ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
            member.create_system = 3
            member.external_attr = (stat.S_IFREG | 0o644) << 16
            member.compress_type = ZIP_STORED
            wheel.writestr(member, files[name])
    return filename, archive.getvalue()


def build_wheel(wheel_directory, config_settings=None, metadata_directory=None):
    """PEP 517 hook. Publish a complete wheel and return its basename."""
    if config_settings:
        raise ValueError("this project has no configurable wheel build options")
    filename, data = _wheel_bytes(ROOT)
    directory = Path(wheel_directory)
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / filename
    with tempfile.NamedTemporaryFile(dir=directory) as stage:
        stage.write(data)
        stage.flush()
        try:
            os.link(stage.name, path)
        except FileExistsError:
            if path.is_symlink() or not path.is_file() or path.read_bytes() != data:
                raise FileExistsError(f"existing output differs or is not a regular wheel: {path}") from None
    return filename


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out-dir", type=Path, default=ROOT / "dist")
    args = parser.parse_args()
    path = args.out_dir / build_wheel(args.out_dir)
    print(f"{hashlib.sha256(path.read_bytes()).hexdigest()}  {path}")


if __name__ == "__main__":
    main()
