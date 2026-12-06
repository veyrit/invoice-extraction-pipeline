# Invoice extraction pipeline

This local CLI checks synthetic USD invoices against their printed line amounts,
subtotal, tax and grand total. It emits a JSON routing decision and can retain
review evidence in SQLite. A provider can submit raw JSON for validation against
the original document. The included extractor and replay fixtures run without an
account, network access or API charges.

![Invoice source and optional replay feed validation. Both routes enter a batch manifest. Human review alone feeds the optional SQLite queue.](docs/architecture.svg)

## Build and run offline

Start in the checkout root on Linux with CPython 3.13 and its `venv` module.
The build uses the standard library. Installation also needs a local wheel
installer such as pip or uv. The verifier checks the supplied wheel against a
fresh build and the vendored `pypdf==6.21.4` wheel against its pinned SHA-256.
The commands below create a private working directory, build the 1.0.0 wheel,
install it in a fresh environment and exercise the console script outside the
checkout. Keep the shell open to use the same paths in later examples.

```sh
root="$PWD"
work=$(mktemp -d)
wheel="$root/dist/veyrit_invoice_extraction_pipeline-1.0.0-py3-none-any.whl"
fixtures="$root/tests/fixtures/synthetic"
python3.13 -I -B scripts/build_wheel.py --out-dir "$root/dist"
python3.13 -I -B scripts/verify_installed.py --wheel "$wheel" --venv "$work/venv"
cli="$work/venv/bin/invoice-pipeline"
(cd "$work" && "$cli" "$fixtures/invoice_table.pdf")
```

The table PDF prints two five-cent lines. The JSON result has
`route=arithmetic_checks_passed`, `computed_tax_cents=1` and
`computed_grand_total_cents=11`. For automation, read the JSON `route` field.
A `human_review` decision also exits successfully. A failure to read a file,
persist requested evidence or complete a command exits nonzero.

## Inputs and decisions

| Input | What the CLI checks |
| --- | --- |
| Synthetic UTF-8 text | Line amounts and declarations in the tracked pipe-delimited layout. Use `tax_subtotal_half_up.txt` as a template. |
| Text PDF | A single page in either the labeled or two-column layout. The supported profile uses positioned Helvetica text and a classic cross-reference table. Scans, encrypted PDFs and unsupported layouts route to review. |
| Optional extractor JSON | Original UTF-8 JSON with exact field names and types, a SHA-256 of the original invoice, and the same ordered line items and declarations as the independent local extraction. |

USD amounts use integer cents. The invoice must choose one tax method.
`SUBTOTAL_HALF_UP` applies the exact percentage to the sum and rounds once.
`PER_LINE_HALF_UP` rounds the tax for each line, then sums. For two five-cent
lines at 10%, those methods yield one and two cents of tax respectively. The
validator also checks whether the printed subtotal and tax add to the printed
grand total. A pass describes the arithmetic under the declared method.
The separate `process_subtotal_only` Python API can emit `subtotal_check_passed`.
The full CLI sends a subtotal-only document to review for missing tax evidence.
Purchasing authorization, tax-law compliance and payment are outside its scope.

Run both proposals against the same invoice to see the grounding check.

```sh
"$cli" "$fixtures/tax_subtotal_half_up.txt" --replay-json "$fixtures/replay/match.json"
"$cli" "$fixtures/tax_subtotal_half_up.txt" --replay-json "$fixtures/replay/invented_amounts.json"
```

The first passes. The second balances internally but substitutes a line amount.
It returns `human_review` with `reason_code=REPLAY_UNGROUNDED`. Duplicate JSON
keys, floats, booleans, nonfinite numbers, extra or missing fields and out-of-profile
strings also trigger review. The replay schema admits a narrow item-label grammar
and only the source digest in metadata. Preserve the original JSON bytes for
replay so the parser can detect duplicate keys. The precise bounds, rounding
rules and supported PDF features are documented in [AGENTS.md](AGENTS.md).

## Review a discrepancy and its correction

The sample job supplies two documents under `SYN-CORRECTION`. The first prints
two cents of tax under a method that yields one. The second corrects the tax
line. Their source hashes differ. This batch writes both decisions to a manifest
and queues only the discrepant version.

```sh
db="$work/review.sqlite"
original="$fixtures/tax_requires_correction.txt"
version=$(sha256sum "$original" | cut -d' ' -f1)
"$cli" batch "$fixtures/correction_batch.json" --manifest "$work/manifest.json" --queue "$db"
"$cli" queue list --queue "$db"
"$cli" queue note --queue "$db" --source-document-id SYN-CORRECTION --content-hash "$version" \
  --note "Checked the declared rounding method."
"$cli" queue dispose --queue "$db" --source-document-id SYN-CORRECTION --content-hash "$version" \
  --disposition correction_requested --reason "Declared tax is two cents. The line sum yields one cent of tax."
"$cli" queue show --queue "$db" --source-document-id SYN-CORRECTION --content-hash "$version"
```

`show` returns the original `human_review` payload and the ordered events
`queued`, `note`, `correction_requested`. A reviewer can also choose `rejected`.
Both terminal decisions require a nonblank reason. An exact retry returns the
same receipt. Changing the decision or reason, or adding a note after closure,
fails. Re-ingestion preserves closure. The corrected version passes independently.

To persist a single invoice's review result, supply `--queue DB` and
`--source-document-id ID` together. Use private storage on a local Linux
filesystem with SQLite locking and no-replace rename support. The queue stores
the original routing evidence and reviewer text. File access controls who can
make decisions. Keep the original documents, review database, SQLite journal
files and generated results under appropriate access controls.

## Verify batch provenance

A batch job lists an ID and a relative invoice path for each input, with an
optional `replay_json` path. Paths resolve inside the job directory. The manifest
orders results by source ID and the SHA-256 of the complete invoice. Each result
records the path, byte count and routing evidence, plus the replay path, size and
hash when present. Notes and dispositions belong to the version's SQLite history.

Reordering the job reproduces the same manifest bytes. To verify its internal
digest, hash the canonical JSON body with the digest field removed.

```sh
python3.13 -I -B - "$work/manifest.json" <<'PY'
import hashlib
import json
from pathlib import Path
import sys

manifest = json.loads(Path(sys.argv[1]).read_bytes())
expected = manifest.pop("manifest_sha256")
body = json.dumps(manifest, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False)
if hashlib.sha256(body.encode("utf-8")).hexdigest() != expected:
    raise SystemExit("Manifest checksum mismatch")
print(expected)
PY
```

This check detects a mismatch between the body and the stored digest. Independent
provenance verification also requires the original inputs and a trusted reference.
The queue commits its review rows together before manifest publication. If
publication is interrupted after that commit, retry the same job and destination.
A different existing manifest causes an error.

## Reproduce the checks

Run these source checks from the checkout root. Bootstrap verifies the vendored
PDF wheel and prepares an offline development environment.

```sh
python3.13 -I -B scripts/bootstrap.py
.venv/bin/python -B -m unittest discover -v
.venv/bin/python -I -B scripts/verify_mutations.py
python3.13 -I -B scripts/render_architecture.py --check
```

For a second wheel build and a cold-process throughput and memory measurement,
use the installed environment from the quickstart.

```sh
python3.13 -I -B scripts/build_wheel.py --out-dir "$work/rebuild"
cmp "$wheel" "$work/rebuild/${wheel##*/}"
sha256sum "$wheel"
python3.13 -I -B scripts/benchmark.py --python "$work/venv/bin/python" --output "$work/benchmark.json"
```

The benchmark starts one fresh installed CLI process for a synthetic batch.
Timing includes process startup, validation, queue writes and manifest
publication. Workload generation and verification occur outside that interval.
The report records elapsed time, invoices per second and Linux peak resident
memory for the child. OS file caches retain their normal state. By default the
workload cycles through six fixture cases for 1,200 documents, with 800
arithmetic passes and 400 reviews. For cross-host verification, compare wheel
SHA-256 values and the benchmark report’s `contract` object, including the
workload and manifest digests. Record elapsed time, throughput and peak memory
separately for each host and run.

For checkpoint and release evidence see [STATE.md](STATE.md). The application
uses the [MIT license](LICENSE). For the PDF dependency’s upstream origin, checksum and BSD-3-Clause
license location, see [vendor/README.md](vendor/README.md).
