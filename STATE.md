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

## Completed in the Step 1 candidate

The candidate contains the repository safeguards, a repo-local environment
bootstrap, one synthetic USD invoice, a deterministic extraction mock and a
CLI that emits a routing record. The invoice declares $101.00. The expected
computed subtotal is $100.00 from $60.25 and $39.75.

The subtotal rule emits `human_review` with `SUBTOTAL_MISMATCH`, both cent
values (10000 computed, 10100 declared), both dollar strings and an explanation.
A matching subtotal clears this rule only. The initial CLI emits the review
record on standard output. Queue storage, multi-layout PDF support and the tax
and grand-total rules belong to later slices.

## Verified

Use the Step 1 harness result for the tested candidate. It must identify
the computed and declared amounts, verify the route and reason, exercise
edge cases and mutations, obtain `CLEAR` on the complete diff and pass the
Gitleaks-guarded root commit. The harness writes the observed checkpoint, routing evidence and review
digests to `.git/flagship2-step1/receipt.json` on success.
Hosted CI, Lenovo reproduction and v1.0.0 release evidence remain pending.

## Known edge cases

A declared subtotal a cent above or below the line-item sum is a discrepancy.
Explicit zero is an amount. Missing or malformed values require a diagnostic.
The Step 1 mock has one synthetic text grammar. Unsupported documents and
malformed provider output route to human review. An unreadable CLI path is an
input error. The mock gives no measure of extraction accuracy on real invoices.

## Exact next atomic step

After Step 1 passes, extend the same synthetic flow to one explicit tax and
grand-total contract. Pin the tax basis and rounding rule, verify the result
and diagnostic for an exact match and a one-cent discrepancy, then demonstrate
a mutation that breaks the rule and is caught by its test.
