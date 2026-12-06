# PDF parser dependency

The locked runtime uses the original PyPI release file `pypdf-6.21.4-py3-none-any.whl` for CPython 3.13. The archive is 410,430 bytes and its upstream SHA-256 is `33e4fb41ca352810eb4e9838aa0d82d6888a5f8bf682f43e99cce5faa666255c`. The wheel is distributed unchanged. [PyPI release and hashes](https://pypi.org/project/pypdf/6.21.4/#files) · [Upstream wheel](https://files.pythonhosted.org/packages/3f/4b/77e8ad4ac42c9d93600f40541a50e9feb3a61d2bbee2d76f659346072051/pypdf-6.21.4-py3-none-any.whl)

pypdf is licensed under BSD-3-Clause. Its copyright notices, conditions and disclaimer are included in `pypdf-6.21.4.dist-info/licenses/LICENSE` inside the wheel. The license file's SHA-256 is `a97ac230e5f33ef10a5367a850eb01f91f1a0b064e34742c7794d2294557f524`. The repository's MIT license covers first-party code.

Run `python3.13 -I -B scripts/bootstrap.py` from the checkout. The bootstrap checks the lock and the wheel hash, verifies all 64 entries in the publisher's RECORD, and exposes the wheel through one relative, path-only entry in the repo-local virtual environment. It verifies the imported package location and version in an isolated interpreter. A fresh checkout, an empty Step 3 environment, and an already configured Step 4 environment use the same command. The environment needs no package index, third-party installer or optional pypdf extras.
