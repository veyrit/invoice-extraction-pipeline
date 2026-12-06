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
current scope. Plan approximately 18–25 compact steps. Verify each slice
before moving on.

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
