"""Create or validate the project's empty, offline CPython 3.13 environment."""

import hashlib
import os
import platform
import subprocess
import sys
import sysconfig
import venv
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LOCK_SHA256 = "740efe9650aabbf16697e22cbdbd778107bdd5de272b3165999979150ea0f4b4"


def require(condition, message):
    if not condition:
        raise SystemExit(message)


def main():
    require(platform.python_implementation() == "CPython" and sys.version_info[:2] == (3, 13),
            "Use CPython 3.13 to bootstrap this project.")
    lock = ROOT / "requirements.lock"
    require(hashlib.sha256(lock.read_bytes()).hexdigest() == LOCK_SHA256,
            "requirements.lock differs from the verified empty dependency set.")
    env_dir = ROOT / ".venv"
    require(env_dir.resolve() == env_dir, "The repo-local .venv cannot be a symlink.")
    if not env_dir.exists():
        env_dir.mkdir(mode=0o700)
        venv.EnvBuilder(with_pip=False, symlinks=True).create(env_dir)
        action = "Created"
    else:
        action = "Reused"
    cfg = env_dir / "pyvenv.cfg"
    require(cfg.resolve() == cfg and cfg.is_file(), "Missing or redirected pyvenv.cfg.")
    config = dict(line.split(" = ", 1) for line in cfg.read_text().splitlines() if " = " in line)
    require(config.get("include-system-site-packages") == "false", "System site packages must be disabled.")
    python = env_dir / "bin/python"
    require(python.resolve(strict=True) == Path(sys._base_executable).resolve(strict=True),
            "The existing environment uses a different base interpreter.")
    # Check site paths before starting the reused interpreter. This also rejects .pth startup code.
    for name in ("purelib", "platlib"):
        site = Path(sysconfig.get_path(name, scheme="venv", vars={"base": str(env_dir),
                                                                  "platbase": str(env_dir)}))
        require(site.is_relative_to(env_dir) and site.resolve().is_relative_to(env_dir)
                and site.is_dir() and not any(site.iterdir()),
                "The locked environment requires empty repo-local site packages.")
    probe = ("import importlib.metadata as m, pathlib, sys; "
             "valid = (sys.implementation.name == 'cpython' and sys.version_info[:2] == (3,13) "
             "and sys.prefix != sys.base_prefix and pathlib.Path(sys.prefix) == pathlib.Path(sys.argv[1]) "
             "and not list(m.distributions())); sys.exit(0 if valid else 1)")
    subprocess.run([python, "-I", "-B", "-c", probe, env_dir], cwd=ROOT, check=True, timeout=30,
                   env={k: v for k, v in os.environ.items() if not k.startswith("PYTHON")})
    print(f"{action} .venv offline: CPython 3.13; verified lock {LOCK_SHA256}; 0 third-party packages.")


if __name__ == "__main__":
    main()
