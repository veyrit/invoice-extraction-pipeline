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
- Work only in this repository. Use compact vertical slices with a planning
  target of approximately 18–25 steps across the project. Each slice pairs a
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

## Local checks

Run from the repository root. Bootstrap creates or reuses the repo-local
CPython 3.13 environment. The first two slices use the standard library.

```sh
export GIT_PAGER=cat
python3.13 -I -B scripts/bootstrap.py
.venv/bin/python -B -m unittest discover -v
.venv/bin/python -I -B scripts/verify_mutations.py
.venv/bin/python -B -m invoice_pipeline tests/fixtures/synthetic/subtotal_mismatch.txt
.venv/bin/python -B -m invoice_pipeline tests/fixtures/synthetic/tax_subtotal_half_up.txt
.venv/bin/python -B -m invoice_pipeline tests/fixtures/synthetic/tax_per_line_half_up.txt
```

The Step 1 harness enables the tracked hook in its checkout. In a fresh clone
with Gitleaks installed, run `git config --local core.hooksPath .githooks` and
`bash tests/test-pre-commit.sh` before committing.

Before release, verify the adversarial fixtures and mutation failures, record
the hosted CI runs and repeat the setup and result checks in a fresh Lenovo
Debian 13 clone. Check the README, architecture diagram and demo against that
revision. Track local, hosted and clean-room evidence separately in `STATE.md`.
