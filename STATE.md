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

## Step 2 candidate — declared tax method and grand total

The operator chose both `SUBTOTAL_HALF_UP` and `PER_LINE_HALF_UP`, selected
only by an explicit invoice declaration. For this synthetic profile all line
amounts are nonnegative and taxable at the same declared percentage. Apply the
rate to cents as an exact rational. Round half up once on the computed line
sum for the subtotal method, or once per line before summing for the per-line
method. An absent, duplicate or unsupported method routes to human review
even when the printed figures are consistent. The mock makes no legal tax
determination.

For two $0.05 lines at 10%, the unrounded tax is half a cent on each line.
The expected cases below all declare a 10-cent subtotal. All remaining
amounts in the table are cents.

| Method | Computed tax | Declared tax | Computed grand total | Declared grand total | Expected route |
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

Step 2 acceptance requires passing the retained subtotal checks and new
integration and mutation gates, a static `CLEAR` on the full candidate diff
and a Gitleaks-guarded local checkpoint. These figures are test expectations.
The Huawei harness records its observed results separately. Hosted CI,
Lenovo reproduction and v1.0.0 release evidence remain pending.

The first Huawei Step 2 run (operator transcript 201.txt) passed its 19
candidate tests and detected 18 deliberate faults. Its mutation driver then
stopped before checking the remaining faults because it assumed the generated
rounding function contained exactly one return. The generation contract also
accepts early returns and if/else branches. That run ended before the static
review and checkpoint. The recovery tests those valid forms and reruns the
complete gate on the corrected candidate.

## Known edge cases

A declared subtotal a cent above or below the line-item sum is a discrepancy.
Explicit zero is an amount. Missing or malformed values require a diagnostic.
Step 2 keeps the subtotal-only check available for the original input layout.
The full public CLI also checks for the tax method, rate and required totals.
Unsupported documents and malformed provider output route to human review.
An unreadable CLI path is an input error. Scope remains a local synthetic
text mock and a JSON review record on stdout. Durable queue storage and
multi-layout PDF ingestion are later deliverables. The mock gives no measure
of extraction accuracy on real invoices.

## Exact next atomic step

Verify and checkpoint Step 2 on Huawei. After that checkpoint, the proposed
next slice is to persist one human review record locally, preserving the
diagnostic evidence and proving a replay avoids duplicate queue entries.
