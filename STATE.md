# Flagship 2 state

## v1.0.0 deliverables

Target CPython 3.13, MIT, `Copyright (c) 2026 veyrit`. The release target
covers provider-agnostic extraction from multi-layout documents and PDFs,
schema checks, exact integer-cent validation of line-item subtotals, tax and
grand totals, and an explicit human review queue for discrepancies and
ambiguities with diagnostic codes. Unit, CI and Lenovo Debian 13 clean-room
verification use deterministic local mocks at zero API cost.

The release requires adversarial cases, mutation kills, hosted CI, a fresh
Lenovo clone reproducing the results and a claims audit against the code,
license, architecture diagram and walkthrough. Live-provider integration,
payment or accounting actions and automatic correction are outside the
current scope. Verify each remaining release slice before moving on.

## Completed and verified on Huawei — Step 1

The root checkpoint is `9db225e383cec2388b45bc46d66bacc8235eb3ac`.
It introduced the repository safeguards, a repo-local environment bootstrap,
one synthetic USD invoice, a deterministic extraction mock and a CLI that emits
a routing record. The invoice declared $101.00. The CLI independently summed
$60.25 and $39.75 to $100.00.

The CLI emitted `human_review`, `SUBTOTAL_MISMATCH`, both cent values
(10000 computed, 10100 declared), both dollar strings and the reason
"Line items sum to $100.00, but the invoice declares $101.00." A matching
subtotal cleared this rule only.

The operator's Huawei run of the Step 1 harness recorded 10 passing tests and
8 mutation kills with clean and restored controls. Bootstrap created an offline
CPython 3.13 environment with zero third-party packages. The hook blocked a
staged synthetic credential and allowed the clean control. The staged and
history Gitleaks scans passed. The static agy review covered 18 paths and
returned `CLEAR` on packet SHA-256
`93db0e22085d46c2fdbb57d416b57d245c95fcf7d9e4638b7c727f0a832f1c3c`.
The transcript reports the local receipt at `.git/flagship2-step1/receipt.json`.

## Completed and verified on Huawei — Step 2

The operator chose both `SUBTOTAL_HALF_UP` and `PER_LINE_HALF_UP`, selected
only by an explicit invoice declaration. For this synthetic profile all line
amounts are nonnegative and taxable at the same declared percentage. Apply the
rate to cents as an exact rational. Round half up once on the computed line
sum for the subtotal method, or once per line before summing for the per-line
method. An absent, duplicate or unsupported method routes to human review
even when the printed figures are consistent. The mock makes no legal tax
determination.

For two $0.05 lines at 10%, the unrounded tax is half a cent on each line.
The cases below all declared a 10-cent subtotal. All remaining
amounts in the table are cents.

| Method | Computed tax | Declared tax | Computed grand total | Declared grand total | Observed route |
| --- | ---: | ---: | ---: | ---: | --- |
| `SUBTOTAL_HALF_UP` | 1 | 1 | 11 | 11 | `arithmetic_checks_passed` |
| `PER_LINE_HALF_UP` | 2 | 2 | 12 | 12 | `arithmetic_checks_passed` |
| `SUBTOTAL_HALF_UP` | 1 | 2 | 11 | 12 | `human_review` |
| `PER_LINE_HALF_UP` | 2 | 1 | 12 | 11 | `human_review` |

In the crossed cases, the declared subtotal plus declared tax agrees with
the declared grand total. Independent recomputation still yields
`TAX_MISMATCH` and `GRAND_TOTAL_MISMATCH`. For a separate components check,
keep the subtotal method and change just the declared tax from 1 to 2 while
leaving the declared grand total at 11. The computed grand total remains 11,
but the declared components add to 12. The required diagnostics are
`TAX_MISMATCH` and `GRAND_TOTAL_COMPONENT_MISMATCH`.

The first Huawei Step 2 run (operator transcript 201.txt) passed its 19
candidate tests and detected 18 deliberate faults. Its mutation driver then
stopped before checking the remaining faults because it assumed the generated
rounding function contained exactly one return. The generation contract also
accepts early returns and if/else branches. That run ended before the static
review and checkpoint.

The recovery run (operator transcript 202.txt) reused the offline CPython
3.13 environment and generated rounding source. It passed 10 baseline and
21 candidate tests, killed 21 mutants with clean and restored controls and
checked 12 CLI cases, including the four above. The synthetic staged-secret
probe passed. The static agy review returned `CLEAR` on all 13 paths, packet
SHA-256 `1681940b350202cb6a3a4a01a3ba4404c396d4c93bebd46d3504eae78c7aa1f0`.
Gitleaks passed and the run reported local checkpoint
`bfe3e982649de84bc8effaaebe9b293ebaa47fe9`.
Its receipt was written to
`.git/flagship2-step2/9db225e383cec2388b45bc46d66bacc8235eb3ac-999d2eaca107a027/receipt.json`.

## Completed and verified on Huawei — Step 3

Queue persistence uses SQLite from the Python standard library. An entry
is identified by the operator's exact source document ID and the SHA-256
digest of the input bytes. A human-review decision stores the complete
routing evidence and creates its initial history event together. Later
notes append to that entry's history. A successful arithmetic result stays
outside the human review queue. The CLI uses the prior stdout-only behavior
unless the operator requests queue persistence.

| Situation | Required outcome |
| --- | --- |
| First review for a document ID and digest | One entry, the full routing evidence and one initial event |
| Same source replayed after adding a note | Same key, stored evidence and ordered history, with no duplicate event |
| Same ID, different bytes | Independent entry and history for the new digest |
| Different ID, identical bytes | Independent entry and history for the new ID |
| Same ID and digest with different routing evidence | Error with original evidence and history preserved |
| Concurrent duplicate submission or failed write | A single complete committed entry on success, and no partial entry on rollback |

The Huawei run recorded in operator transcript 203.txt passed 31 tests and
31 mutation checks. Reopening the database yielded three keys, two distinct
digests, and ordered history lengths of 2, 1 and 1. Four concurrent copies of
one submission created one review entry. The scoped full-diff review returned
`CLEAR` on nine paths, packet SHA-256
`89c4e8a1e618b78a86ed16f29ffc4e6f7d84d56d3569df34911a4192c8c548a9`.
The staged and three-commit Gitleaks scans passed. The local Step 3 checkpoint
is `1e9f1527ab0a5d879cbe931a53c798c0263193f9`.

## Step 4 candidate — text-based PDF invoices

The two checked-in PDFs print the same invoice using different layouts.
One uses separate description and amount columns. The other prints labels and
values on individual lines. The expected extraction is USD, line items
`[5, 5]` cents, declared subtotal `10`, rate `"10"` percent, method
`SUBTOTAL_HALF_UP`, declared tax `1` and declared grand total `11` cents.

The PDF path must call the existing arithmetic validator and preserve every
diagnostic. A declared tax of 2 with a grand total of 11 must retain
`TAX_MISMATCH` and `GRAND_TOTAL_COMPONENT_MISMATCH`. Each review uses the
Step 3 composite key computed from the raw PDF, including bytes which
do not change the visible document. An exact retry preserves evidence and
history. Passing invoices skip the review queue.

| Input | Expected route and primary reason |
| --- | --- |
| Matching labeled or tabular invoice | `arithmetic_checks_passed`, `INVOICE_ARITHMETIC_MATCH` |
| Page with an image XObject | `human_review`, `PDF_IMAGE_CONTENT` |
| Empty or whitespace-only page | `human_review`, `PDF_EMPTY_TEXT` |
| Encrypted PDF | `human_review`, `PDF_ENCRYPTED` |
| Truncated PDF or invalid classic cross-reference | `human_review`, `PDF_MALFORMED` |
| Unreadable amount or malformed rate | `human_review`, `PDF_INVALID_FIELD` |
| Syntactically valid, unsupported tax method | `human_review`, `TAX_METHOD_UNSUPPORTED` |

## Acceptance and remaining evidence

The Step 4 harness checks byte-for-byte regeneration, real-file CLI output,
independently reopened queue records, regressions and mutation kills, the
staged-secret hook, a scoped static review of the full diff and a protected
local checkpoint. Its receipt binds the observed local checks to the
checkpoint and review packet. Hosted Actions and Lenovo Debian 13 clean-room
execution require their own evidence. These controlled synthetic examples
measure conformance to the two layouts only. The v1.0.0 claims audit and
release remain open.

## Step 4 Huawei checkpoint

Operator transcript 206.txt records `fe9d058fbdc79784aba01b72e4328b40d77af664`,
42 passing unit tests and 46 isolated mutation kills. Both synthetic PDF layouts
used the hash-locked pypdf 6.21.4 wheel. The integrated review packet SHA-256 was
`5dbcea006013a326a27f08104560cc2320f6790a0d26a59d8759fb9280272363`.
That transcript covers the Huawei run.

## Step 5 candidate and verification

The replay CLI compares strict JSON with independent evidence from the exact
source bytes before invoking the existing arithmetic validator. A source-grounded
discrepancy and a provider fabrication have distinct outcomes and evidence.
The local fixtures cover both a match and an internally consistent fabrication.
The documented replay profile is deliberately narrower than the default local
extractor. The provider integration is an offline raw-response interface.

A Step 5 local checkpoint requires all existing tests and mutations, new replay
tests and mutation kills with controls, independent CLI checks including reopened
SQLite records, a complete static diff review, and the staged and history scans.
The harness identifies the resulting commit and writes the observed checks
under `.git/flagship2-step5/` in `receipt.json`. This file describes the gates.
Use that receipt and the matching Git child for claims about a completed run.

### First Step 5 review and revised candidate

Huawei transcript 207.txt records 53 passing unit tests, 57 mutation kills with
controls, and a hold at static review. In 208.txt both challenge strings and the
packet SHA-256 match. The reviewer returned `FINDINGS` on packet
`e64ed2229b3f30d810cf3dc9d3982c161f25a60232d6fa26985e1166b35f2d40`
for diff `f0d3d928cdd3b566cfaf9b5e94512bdb3b7cdc051a71c48816db7b9ccc441521`.
The observed Huawei HEAD was still the Step 4 commit.

At that parent, `invoice_tax.METHODS` is a tuple containing the two supported
method strings. A JSON array or object fails its membership check. The revised
adapter explicitly checks for a string first. Regression cases exercise candidate
method types and names, missing, repeated and unsupported methods in the source,
signed and unsigned integer tokens at the 32/33-character boundary, and a valid
128-item proposal for a 129-item source. The latter must fail at source validation
before arithmetic. The revised candidate requires a fresh full-diff review and
its own gate evidence before it can become the local checkpoint.

## Remaining path to v1.0.0

After the Step 5 receipt, the next slice adds queue list/inspect, notes and
explicit human dispositions, plus deterministic batch processing and a SHA-256
`manifest.json`. Discrepancies require a recorded human decision.

Then build the offline 1.0.0 wheel and console entry point, verify an isolated
install with `verify_installed.py`, run the synthetic cold throughput/memory
benchmark and produce the README and deterministic `docs/architecture.svg`.

The final gates require the public GitHub push, hosted `tests.yml` and
`secret-scan.yml`, a fresh Debian 13 clone on Lenovo, wheel-byte comparison
and benchmark verification, a roughly 52-second Huawei OBS walkthrough, the
claims audit and the `v1.0.0` GitHub Release. Record measured timing and memory
as observations from their respective machines.

## Step 5 Huawei checkpoint

Operator transcript 209.txt records the corrected Step 5 checkpoint at
`67e83ff59bbf9ebbd0af225a0f4124e624094595`. The harness reported 56 passing
unit tests, 63 mutation kills with clean and restored controls, 108 independent
CLI invocations, reopened SQLite checks and clean staged and history scans.
The 12-path static review returned `CLEAR` on packet SHA-256
`f0c5147c5f588427fd709c4651a180e5a4968e70049a6a6e392339052fad883c`.
The earlier Step 5 review findings and the revised run have separate evidence.

## Step 6 candidate and local acceptance

The operator chose correction or rejection only. A reviewer supplies an exact,
nonblank reason for each terminal decision. The queue preserves original
routing, ordered events and terminal state per source ID and raw content hash.
The new commands expose list, show, note and dispose. The batch example
validates two versions of an invoice under the same ID and writes a deterministic
SHA-256 manifest. A clean correction has an independent arithmetic result.

Step 6 verification exercises the normal CLI, reopens SQLite independently,
checks version 1 migration and rollback, concurrent decisions and notes,
manifest reproduction and a retry after interrupted publication. The harness
checks the scoped diff, unit tests, isolated mutations, legacy replay cases,
queue and batch CLI evidence, and Gitleaks. A successful run records its actual
Git child and receipts under `.git/flagship2-step6/` and prints the checkpoint.

After that local checkpoint, the next slice is the offline 1.0.0 wheel, console
entry point, isolated install verification, synthetic cold benchmark, production
README and code-generated architecture SVG. Hosted CI, the Lenovo clean-room
clone, OBS walkthrough, final claims audit and the GitHub release remain open.

## Step 6 Huawei checkpoint

The Huawei transcript in 210.txt records checkpoint
`e792d688f4d7f8638617696614f54ca85767978f`. It records 70 passing unit
tests, 81 mutation kills with clean and restored controls, and 151 CLI
invocations with reopened SQLite checks. The 12-path static review returned
`CLEAR` on packet `6106ca418ea3259eeff6b907afa3e1fdba4fb37eadbdbd5c12c7ae54d840063c`.
The staged and six-commit history scans reported no leaks.

## Step 7 release candidate

The package version is 1.0.0. The local harness builds the wheel from two
separate source trees and compares the bytes. It runs the installed CLI
outside the source tree, checks the generated architecture SVG and records a
synthetic cold-process benchmark. Each host measures elapsed time and peak
resident memory independently. Compare the wheel SHA-256 and the benchmark
workload and result identities across hosts. Local wheel bytes, the benchmark
report and receipt are retained under `.git/flagship2-step7/` after a
successful Huawei checkpoint.

Public push, hosted tests and secret scan, an independent Debian 13 clone
on Lenovo, a Huawei walkthrough of roughly 52 seconds, the final claims
audit and the GitHub v1.0.0 release require their own evidence.
