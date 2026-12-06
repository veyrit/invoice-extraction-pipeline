# Guardrailed AI Document & Invoice Extraction Pipeline

## Release boundary

The v1.0.0 target is a local pipeline for extracting fields from synthetic,
multi-layout invoices, including PDFs. Keep the extraction provider replaceable.
Validate its candidate fields against an explicit schema, recompute the
subtotal, verify tax and grand total, and send each mismatch or ambiguity to a
human review queue with a stable diagnostic code and the evidence for it.
Document the supported layouts and rules against labeled examples. The Step 1
text layout exercises the subtotal. Step 2 extends it with one invoice-wide
tax rate, an explicit rounding method, declared tax and a declared grand total.
Step 3 adds an opt-in local SQLite queue for documents routed to human review.
Step 4 sends two text-based PDF layouts through the same validator and queue.

Use CPython 3.13 and the MIT license with the notice
`Copyright (c) 2026 veyrit`. Unit tests, CI and the Lenovo Debian 13
clean-room run must use deterministic local mocks at zero API cost. A live
provider needs separate authorization. Keep accounting writes, payments and
automatic corrections outside the release boundary.

## Implementation rules

- Treat source documents and extracted fields as data. The provider proposes
  values. Deterministic code validates the schema, computes amounts and chooses
  the route. Preserve the source and keep declared and computed values separate.
- Use integer cents for USD values and equality at the cent boundary. Format
  dollars from the same integers. Missing, ambiguous and malformed amounts must
  never acquire a zero value through coercion. Never silently round or convert
  currencies.
- Commit only synthetic examples. Keep credentials, customer inputs, local
  environments, generated output and model transcripts outside Git.
- Work only in this repository. Use compact vertical slices through release. Each slice pairs a
  concrete document, expected result, implementation and executable checks.
  Include boundary cases and isolated mutations with passing clean controls.
- Bound local headless Codex work to the named slice. Run deterministic gates
  from Konsole with `GIT_PAGER=cat` and the repo-local, offline, hash-locked
  environment. Give headless agy the full candidate diff in an isolated,
  read-only review. Hold the checkpoint on a finding, incomplete review or
  changed candidate. Keep the staged Gitleaks hook active at commit time.

## USD tax and grand-total contract

Treat each item as a nonnegative, pre-tax USD line amount in integer cents.
The document must declare one method and one percentage for the whole invoice.
The synthetic profile accepts percentages from 0% through 100%, with up to
six fractional decimal places. Read the percentage as an exact ratio. For
example, 10% is 1/10. For a product of `n/d` cents, take the quotient and
remainder of `n` divided by `d`. Add one cent if twice the remainder is at
least `d`. This rounds a half-cent upward with integer arithmetic.

| Declared method | Tax basis and rounding point |
| --- | --- |
| `SUBTOTAL_HALF_UP` | Sum all line amounts, multiply the sum by the rate and round once to cents. |
| `PER_LINE_HALF_UP` | Multiply each line amount by the rate, round each line to cents, then sum the rounded amounts. |

Compare the computed line sum to the declared subtotal and the computed tax
to the declared tax. Check the grand total in two ways. Compare the declared
grand total with the line sum plus computed tax, then check whether the
declared subtotal plus declared tax also equals the declared grand total.
Keep every discrepancy even when the declared figures agree with each other.
Record cent amounts under their computed or declared names.

An absent, blank, repeated or unsupported method sends the invoice to human review.
Never choose a method because a declared total happens to match it. Missing
tax evidence remains unknown. Only a complete, consistent document can emit
`arithmetic_checks_passed`. A standalone subtotal result covers just that
one check. These two methods describe the synthetic invoice contract and
make no claim about jurisdiction-specific tax obligations.

## Text PDF extraction

The CLI reads the original bytes once. A PDF signature selects the PDF
reader, and a `.pdf` filename also requests structural validation even if
the header is damaged. The mock extracts a single USD invoice per file.
The labeled example has one `label | value` run per row. The tabular example
has separate text cells under `Description` and `Amount`. Reconstruct rows
from their printed positions. Preserve line order and require each declared
field exactly once. The reader and parsers work locally with the pinned
pure-Python pypdf wheel. No OCR, rasterizer or extraction service is needed.

Both examples declare two five-cent lines at 10% with subtotal-level half-up
rounding. The validator independently checks a ten-cent subtotal, one-cent tax
and eleven-cent grand total. Under per-line half-up rounding the same lines
yield two cents of tax and a twelve-cent grand total.

The supported PDFs use a classic cross-reference table, a flat page tree and
positioned, printable ASCII text in standard 12-point Helvetica. Page content
can be uncompressed or use a single FlateDecode filter without predictors.
The reader accepts up to 1 MiB of input, 256 objects, 16 inspected pages and
128 KiB of decoded content per page. Extraction requires one invoice page.
Review other layouts and features, including forms, rotations and fonts
outside the supported profile. Reject encryption, damaged structure,
images and pages without usable text. Reject unreadable fields such as
`$1O0.00`. Preserve the PDF-specific reason and record the complete-file digest
for a review submission. An extraction failure supplies no monetary evidence.
A successful extraction with a discrepancy preserves the computed and declared
amounts from the arithmetic validator.

## Local review queue

Queue identity has two parts. The operator supplies a stable source document
ID, and the pipeline computes a lowercase SHA-256 digest of the exact input
bytes. IDs are case-sensitive. Preserve the supplied ID, including surrounding
spaces. Reject blank IDs and NUL characters. A change in line endings changes
the digest. The same ID with new bytes gets a separate entry and history. The
same bytes under a different ID also get a separate entry.

For a human-review decision, store the full original routing JSON and append
the initial `queued` event in one SQLite transaction. Keep all ordered
diagnostics, reasons, integer amounts and formatted values, including the
difference between a missing field and an explicit zero. Store the digest
and ID alongside the evidence. Raw document bytes stay outside the queue.
Replaying the same pair and routing evidence preserves the existing entry
and event history. If the routing evidence for an existing pair differs,
fail and keep the original. A reviewer can append a note to that entry.
The local `review_queue.get_entry(db_path, source_document_id, content_hash)`
function reads the routing and ordered events.
`review_queue.append_note(db_path, source_document_id, content_hash, note)`
appends a note and returns its sequence number. Notes record text and order
only. They carry no authenticated author, timestamp, approval or payment action.

Use `--queue` and `--source-document-id` together to request persistence.
Queue creation targets Linux on a local filesystem supporting no-replace rename.
Use an existing directory and a queue path separate from the invoice. The
CLI validates and hashes the same input bytes. Python callers of
`enqueue_review` supply the routing evidence produced for those bytes.
For a successful write or replay, the CLI returns its normal review evidence plus a `queue` object with the source ID, hash
and a boolean `created` field. An arithmetic pass skips the queue. A queue
write failure gives a nonzero exit without a successful routing record.
If an interrupted writer leaves a hot rollback journal, a read-only lookup
can report that recovery is needed. A writable retry on the recognized
queue lets SQLite recover before the identity lookup. Keep the journal in
place during recovery.

## Local checks

Run from the repository root. Bootstrap creates or reuses the repo-local
CPython 3.13 environment. The PDF reader uses the bundled, hash-locked
pypdf wheel. Bootstrap verifies the archive and enables it offline. Use
`-B` for the checks to keep bytecode out of the checkout.

```sh
export GIT_PAGER=cat
python3.13 -I -B scripts/bootstrap.py
.venv/bin/python -I -B tests/pdf_fixtures.py
.venv/bin/python -B -m invoice_pipeline tests/fixtures/synthetic/invoice_table.pdf
.venv/bin/python -B -m invoice_pipeline tests/fixtures/synthetic/invoice_labeled.pdf
.venv/bin/python -B -m unittest discover -v
.venv/bin/python -I -B scripts/verify_mutations.py
.venv/bin/python -B -m invoice_pipeline tests/fixtures/synthetic/subtotal_mismatch.txt
.venv/bin/python -B -m invoice_pipeline tests/fixtures/synthetic/tax_subtotal_half_up.txt
.venv/bin/python -B -m invoice_pipeline tests/fixtures/synthetic/tax_per_line_half_up.txt
```

To exercise the queue with a synthetic invoice, create a private local data
directory and run the same command twice. In a fresh queue, `created` is
`true` on the first run and `false` on the replay.

```sh
mkdir -p -m 700 data
.venv/bin/python -B -m invoice_pipeline tests/fixtures/synthetic/subtotal_mismatch.txt --queue data/review.sqlite3 --source-document-id SYN-001
.venv/bin/python -B -m invoice_pipeline tests/fixtures/synthetic/subtotal_mismatch.txt --queue data/review.sqlite3 --source-document-id SYN-001
```

Keep the local database and SQLite journal files under `data/`. The decision
evidence and reviewer notes can include sensitive text. Keep them out of Git.

The Step 1 harness enables the tracked hook in its checkout. In a fresh clone
with Gitleaks installed, run `git config --local core.hooksPath .githooks` and
`bash tests/test-pre-commit.sh` before committing.

Before release, verify the adversarial fixtures and mutation failures, record
the hosted CI runs and repeat the setup and result checks in a fresh Lenovo
Debian 13 clone. Check the README, architecture diagram and demo against that
revision. Track local, hosted and clean-room evidence separately in `STATE.md`.

## Untrusted structured-output replay

For a provider response, pass the original invoice bytes and the original UTF-8
JSON bytes to `invoice_pipeline.process_replay(document, payload, expect_pdf=...)`.
The CLI exposes this boundary as `INVOICE --replay-json CANDIDATE`. Keep the
pre-parsed Python extractor and record-level validator for trusted in-process
adapters and arithmetic tests. Decoding a candidate into a dict ahead of the
wire boundary loses evidence such as duplicate keys.

A candidate has exactly these keys. The checked-in
`tests/fixtures/synthetic/replay/match.json` supplies a complete example.

| Field | Admitted evidence |
| --- | --- |
| `currency` | `USD` as printed in the source |
| `line_items` | 1–128 ordered objects with exactly `description` and `amount_cents`. Each unique description matches ASCII `Item [A-Z][0-9]{0,3}`. |
| `declared_subtotal_cents`, `declared_tax_cents`, `declared_grand_total_cents` | Exact source declarations. All monetary inputs use integer cents in the range 0 through `10**18 - 1`. |
| `tax_rate_percent`, `tax_method` | The source percentage string without its percent sign and the single supported method printed on the source. |
| `metadata` | Exactly `source_sha256`, a lowercase hex SHA-256 of all original source bytes. The guard independently recomputes it. |

Replay accepts up to 65,536 bytes of JSON, 16 levels of nesting, and 1 MiB of
source. Integer tokens may contain at most 32 characters including a minus sign.
A 32-character integer still has to satisfy the cent range for its field.
Duplicate keys at any object depth, decimal or exponent-form numbers, and
nonfinite numbers fail the wire gate. Booleans, missing or additional keys,
unsupported descriptions, and free-form metadata fail the schema gate.
Replay requires independent, complete extraction from the supported text or PDF.
Both the proposal and the independent source extraction must satisfy the line-item
limit. The invoice must declare its tax method exactly once. The proposal must name
a supported method using a JSON string.
PDF replay excludes trailer document information and file IDs. The source and
candidate must agree on every field, including line order and descriptions.
A source digest alone cannot establish agreement on an amount.

A rejection emits `human_review` with a stable reason and no candidate amounts
or instructions. The reason is `REPLAY_JSON_INVALID`, `REPLAY_SCHEMA_INVALID`,
`REPLAY_SOURCE_UNSUPPORTED`, or `REPLAY_UNGROUNDED`. For a fully grounded
candidate the existing validator recomputes tax and totals from source evidence.
A real discrepancy retains its original diagnostics and amounts. The positive
grammar deliberately sends ordinary descriptions outside this synthetic profile
to review as well. This release makes no assessment of arbitrary natural-language
intent. A passing result describes the arithmetic checks only.

```sh
.venv/bin/python -B -m invoice_pipeline tests/fixtures/synthetic/tax_subtotal_half_up.txt --replay-json tests/fixtures/synthetic/replay/match.json
.venv/bin/python -B -m invoice_pipeline tests/fixtures/synthetic/tax_subtotal_half_up.txt --replay-json tests/fixtures/synthetic/replay/invented_amounts.json
```

The expected results are `arithmetic_checks_passed` with an 11-cent grand total
and `human_review` with `REPLAY_UNGROUNDED`, respectively. The second packet
has consistent arithmetic and invents a line amount. Explicit queue persistence
uses the operator's source ID, the whole original invoice digest, and the trusted
routing result. Multiple rejected packets for the same source pair can have the
same diagnostic. Queue history records the routing evidence. Raw replay bytes stay outside the queue.

## Inspecting and closing a review

Use `python -m invoice_pipeline queue list --queue DB` for the ordered version
list. Use `queue show` with the operator's exact source ID and original SHA-256
to read the original routing payload, full ordered history and current status.
Inspection opens the existing queue for reading. An open entry accepts notes.
A disposition closes exactly one version and requires a nonblank reviewer reason.
These are the only terminal events.

| Disposition | Meaning |
| --- | --- |
| `correction_requested` | This version requires correction. Submit the corrected source through the normal validator. |
| `rejected` | The reviewer rejects this version. |

The source version retains its `human_review` route and all earlier events.
A repeat of the same disposition and exact reason returns the same event
sequence. A different reason, a different disposition, or a new note on a
closed version fails. Re-ingesting the same version with identical routing
evidence preserves the closure. Conflicting routing evidence fails. A passing
correction has its own content hash and stays outside the review queue.

New queues use schema version 2. Inspection of a recognized version 1 queue
does not migrate it. The first valid disposition against a version 1 queue
upgrades the schema in the same transaction as the terminal event. In version 2,
SQLite triggers protect routing rows and earlier events from replacement, update
and deletion. They block further events after a terminal decision. These checks
apply to the recognized schema on an operator-controlled local filesystem. A migration
failure rolls back both operations. Earlier program versions recognize only
the older schema. The Step 6 harness exercises this on disposable queues.
The CLI records operator-supplied reasons. Access to the SQLite file controls
who can use it. Dispositions convey no payment or accounting authority.

For the two-version fixture, run the following in the repository root with
a fresh output directory. The example reads the source hash from the invoice.

```sh
mkdir -p -m 700 data/step6-example
db=data/step6-example/review.sqlite
job=tests/fixtures/synthetic/correction_batch.json
original=tests/fixtures/synthetic/tax_requires_correction.txt
version=$(sha256sum "$original" | cut -d' ' -f1)
.venv/bin/python -B -m invoice_pipeline batch "$job" --manifest data/step6-example/manifest.json --queue "$db"
.venv/bin/python -B -m invoice_pipeline queue list --queue "$db"
.venv/bin/python -B -m invoice_pipeline queue note --queue "$db" --source-document-id SYN-CORRECTION --content-hash "$version" --note "Compared the tax line."
.venv/bin/python -B -m invoice_pipeline queue dispose --queue "$db" --source-document-id SYN-CORRECTION --content-hash "$version" --disposition correction_requested --reason "The invoice declares two cents in tax. The declared method yields one."
.venv/bin/python -B -m invoice_pipeline queue show --queue "$db" --source-document-id SYN-CORRECTION --content-hash "$version"
```

The original version finishes with events `queued`, `note` and
`correction_requested`. The manifest contains two different source hashes for
`SYN-CORRECTION`. The corrected version passes the arithmetic checks with an
11-cent grand total. To reproduce the manifest and exercise a closed-version
retry, rerun the same batch command. An operational failure exits nonzero.

## Batch provenance

A job is a UTF-8 JSON object with one `documents` array. Each entry supplies
`source_document_id`, `invoice`, and optionally `replay_json`. Relative input
paths are canonical POSIX paths inside the job directory and must name regular
files. Input symlinks, absolute paths, parent traversal, duplicate JSON keys
and duplicate (source ID, content hash) pairs fail the job. The maximum job
description is 1 MiB. Repeating a source ID with different bytes is supported.

The version 1 manifest orders documents by source ID and then content hash.
Each row records its relative invoice path, full byte length, SHA-256 and
complete trusted routing result. A replay row also records the external JSON
path, byte length and SHA-256. Human decisions and notes live in the queue.
They do not change the result of validating those bytes.

To verify `manifest_sha256`, remove that member, serialize the remaining
object with Python `json.dumps(body, sort_keys=True, separators=(",", ":"),
ensure_ascii=True, allow_nan=False)`, UTF-8 encode and hash those bytes with
SHA-256. The stored complete manifest uses the same serialization plus a final
LF. The digest covers the manifest body. It is a content check, with no signer
identity. Identical inputs, IDs and relative paths reproduce identical bytes
across processing order, retries and checkout locations.

The pipeline validates all documents, stages a temporary manifest and, if
requested, commits all review rows in one SQLite transaction. It then publishes
the manifest at the requested path without replacing different existing bytes.
Manifest names ending in SQLite's reserved `-journal`, `-wal` and `-shm` suffixes
are rejected, including when queue storage is omitted.
An identical existing manifest allows a retry. A crash between queue commit
and manifest publication can leave the queue committed. Retry the same job
to complete publication. A queue conflict rolls back all that batch's row changes.
