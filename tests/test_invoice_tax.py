"""Full-invoice contract tests. Use Fraction as an oracle independent of the production algorithm."""
import copy
import json
import random
import subprocess
import sys
import tempfile
import unittest
from fractions import Fraction
from pathlib import Path

from invoice_pipeline import LocalMockExtractor, process_invoice
from tax_rounding import round_half_up

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests/fixtures/synthetic"
SUBTOTAL = "SUBTOTAL_HALF_UP"
PER_LINE = "PER_LINE_HALF_UP"
STATED_TAX = "TAX_MISMATCH"
COMPONENTS = "GRAND_TOTAL_COMPONENT_MISMATCH"
GRAND_TOTAL = "GRAND_TOTAL_MISMATCH"


def oracle(items, percent, method):
    """Round a nonnegative Fraction to nearest cent, with exact ties rounded up."""
    rate = Fraction(percent) / 100

    def half_up(value):
        return int(value + Fraction(1, 2))

    if method == SUBTOTAL:
        return half_up(sum(items) * rate)
    if method == PER_LINE:
        return sum(half_up(amount * rate) for amount in items)
    raise ValueError(method)


def usd(cents):
    dollars, pennies = divmod(cents, 100)
    return f"${dollars}.{pennies:02d}"


def record(items, percent, method, *, declared_subtotal=None, declared_tax=None, grand=None):
    subtotal = sum(items)
    tax = oracle(items, percent, method)
    return {
        "line_items_cents": list(items), "currency": "USD",
        "declared_subtotal_cents": subtotal if declared_subtotal is None else declared_subtotal,
        "tax_method_declarations": [method], "tax_rate_percent": percent,
        "declared_tax_cents": tax if declared_tax is None else declared_tax,
        "declared_grand_total_cents": subtotal + tax if grand is None else grand,
    }


class Replay:
    def __init__(self, data):
        self.data = data

    def extract(self, document):
        return self.data


def run_record(data):
    return process_invoice(b"synthetic provider replay", Replay(data))


def codes(routing):
    return [diagnostic["code"] for diagnostic in routing["diagnostics"]]


def cli(path):
    run = subprocess.run([sys.executable, "-B", "-m", "invoice_pipeline", str(path)],
                         cwd=ROOT, capture_output=True, check=True, timeout=10)
    if run.stderr:
        raise AssertionError(run.stderr)
    return json.loads(run.stdout)


class InvoiceTaxTests(unittest.TestCase):
    def assertDecision(self, result, issues):
        self.assertEqual(codes(result), issues)
        self.assertEqual(result["route"], "human_review" if issues else "arithmetic_checks_passed")
        self.assertEqual(result["reason_code"], issues[0] if issues else "INVOICE_ARITHMETIC_MATCH")
        if issues:
            self.assertEqual(result["reason"], result["diagnostics"][0]["reason"])
        for issue in result["diagnostics"]:
            self.assertTrue(isinstance(issue["reason"], str) and issue["reason"].strip())

    def assertAmount(self, result, stem, expected):
        self.assertIs(type(result[stem + "_cents"]), int)
        self.assertEqual(result[stem + "_cents"], expected)
        self.assertEqual(result[stem + "_usd"], usd(expected))

    def test_boundary_cli_and_crossed_declarations(self):
        examples = (
            ("tax_subtotal_half_up.txt", SUBTOTAL, PER_LINE, 1, 2),
            ("tax_per_line_half_up.txt", PER_LINE, SUBTOTAL, 2, 1),
        )
        with tempfile.TemporaryDirectory() as tmp:
            for name, declared, opposite, tax, crossed_tax in examples:
                with self.subTest(method=declared):
                    source = (FIXTURES / name).read_bytes()
                    self.assertEqual(source.count(b"| $0.05"), 2)
                    self.assertEqual(source.count(b"Tax rate | 10%"), 1)
                    marker = ("Tax method | " + declared).encode()
                    self.assertEqual(source.count(marker), 1)
                    fixture = Path(tmp) / name
                    for method, document, computed, issues in (
                        (declared, source, tax, []),
                        (opposite, source.replace(marker, ("Tax method | " + opposite).encode()),
                         crossed_tax, [STATED_TAX, GRAND_TOTAL]),
                    ):
                        fixture.write_bytes(document)
                        result = cli(fixture)
                        self.assertEqual(result, process_invoice(document, LocalMockExtractor()))
                        self.assertEqual(fixture.read_bytes(), document)
                        self.assertDecision(result, issues)
                        self.assertEqual(result["tax_method"], method)
                        self.assertAmount(result, "line_items_sum", 10)
                        self.assertAmount(result, "declared_subtotal", 10)
                        self.assertAmount(result, "computed_tax", computed)
                        self.assertAmount(result, "declared_tax", tax)
                        self.assertAmount(result, "computed_grand_total", 10 + computed)
                        self.assertAmount(result, "declared_subtotal_plus_tax", 10 + tax)
                        self.assertAmount(result, "declared_grand_total", 10 + tax)
                        if issues:
                            reason = result["diagnostics"][0]["reason"]
                            for cents in (tax, computed):
                                self.assertIn(usd(cents), reason)
            self.assertEqual(sorted(p.name for p in Path(tmp).iterdir()), sorted(x[0] for x in examples))

    def test_both_totals_are_independent(self):
        # Under PER_LINE, two 5-cent items yield a 10-cent subtotal, 2-cent tax and 12-cent total.
        cases = (
            (10, 2, 12, []),
            (10, 1, 11, [STATED_TAX, GRAND_TOTAL]),
            (10, 1, 12, [STATED_TAX, COMPONENTS]),
            (10, 2, 11, [COMPONENTS, GRAND_TOTAL]),
            (10, 2, 13, [COMPONENTS, GRAND_TOTAL]),
            (11, 1, 12, ["SUBTOTAL_MISMATCH", STATED_TAX]),
            (11, 2, 13, ["SUBTOTAL_MISMATCH", GRAND_TOTAL]),
            (11, 2, 12, ["SUBTOTAL_MISMATCH", COMPONENTS]),
            (11, 1, 14, ["SUBTOTAL_MISMATCH", STATED_TAX, COMPONENTS, GRAND_TOTAL]),
        )
        for subtotal, tax, grand, issues in cases:
            with self.subTest(subtotal=subtotal, tax=tax, grand=grand):
                data = record([5, 5], "10", PER_LINE, declared_subtotal=subtotal, declared_tax=tax, grand=grand)
                original = copy.deepcopy(data)
                result = run_record(data)
                self.assertDecision(result, issues)
                self.assertAmount(result, "computed_tax", 2)
                self.assertAmount(result, "computed_grand_total", 12)
                self.assertAmount(result, "declared_subtotal_plus_tax", subtotal + tax)
                self.assertEqual(data, original)
        # The subtotal method must derive its taxable basis from the independently summed items.
        data = record([5, 5], "10", SUBTOTAL, declared_subtotal=25, declared_tax=3, grand=28)
        result = run_record(data)
        self.assertDecision(result, ["SUBTOTAL_MISMATCH", STATED_TAX, GRAND_TOTAL])
        self.assertAmount(result, "computed_tax", 1)
        self.assertAmount(result, "computed_grand_total", 11)
        self.assertAmount(result, "declared_subtotal_plus_tax", 28)

    def test_exact_half_up_and_neighbours(self):
        # Just below, exactly at and just above half a cent on a 1-cent item.
        for method in (SUBTOTAL, PER_LINE):
            for percent, expected in (("49.999999", 0), ("50.000000", 1), ("50.000001", 1)):
                with self.subTest(percent=percent, method=method):
                    result = run_record(record([1], percent, method))
                    self.assertDecision(result, [])
                    self.assertAmount(result, "computed_tax", expected)
            # Exact decimal precision at large magnitudes; binary64 cannot preserve every integer cent here.
            for cents in (2**53 - 1, 2**53 + 1, 2**53 + 3, 10**17 + 1):
                with self.subTest(cents=cents, method=method):
                    result = run_record(record([cents], "50", method))
                    self.assertDecision(result, [])
                    self.assertAmount(result, "computed_tax", (cents + 1) // 2)
            for items, rate, tax in (([0], "10", 0), ([0, 5], "0", 0), ([2, 98], "100", 100),
                                     ([100], "0.5", 1), ([100], "12.5", 13)):
                with self.subTest(items=items, rate=rate, method=method):
                    result = run_record(record(items, rate, method))
                    self.assertDecision(result, [])
                    self.assertAmount(result, "computed_tax", tax)

    def test_rounding_primitive(self):
        for numerator, denominator in ((0, 9), (1, 3), (1, 2), (2, 3), (5, 2), (7, 2),
                                       (2**100 + 1, 2), (10**45 - 1, 10**40)):
            with self.subTest(numerator=numerator, denominator=denominator):
                expected = int(Fraction(numerator, denominator) + Fraction(1, 2))
                actual = round_half_up(numerator, denominator)
                self.assertIs(type(actual), int)
                self.assertEqual(actual, expected)
        for numerator, denominator in ((True, 1), (1, True), (1.0, 2), (3, "2")):
            with self.subTest(numerator=numerator, denominator=denominator):
                with self.assertRaises(TypeError):
                    round_half_up(numerator, denominator)
        for numerator, denominator in ((-1, 1), (0, 0), (1, -1)):
            with self.subTest(numerator=numerator, denominator=denominator):
                with self.assertRaises(ValueError):
                    round_half_up(numerator, denominator)

    def test_fraction_oracle_and_item_order(self):
        rng = random.Random(947)
        for _ in range(120):
            items = [rng.randrange(10**12) for _ in range(rng.randrange(1, 8))]
            numerator = rng.randint(0, 100_000_000)
            percent = f"{numerator // 1_000_000}.{numerator % 1_000_000:06d}"
            for method in (SUBTOTAL, PER_LINE):
                with self.subTest(items=items, percent=percent, method=method):
                    expected = oracle(items, percent, method)
                    data = record(items, percent, method)
                    result = run_record(data)
                    self.assertDecision(result, [])
                    self.assertAmount(result, "computed_tax", expected)
                    self.assertAmount(result, "computed_grand_total", sum(items) + expected)
                    data["line_items_cents"].reverse()
                    self.assertEqual(run_record(data), result)

    def test_missing_ambiguous_and_unsupported_rules(self):
        base = (FIXTURES / "tax_subtotal_half_up.txt").read_bytes()
        line = b"Tax method | SUBTOTAL_HALF_UP\n"
        self.assertEqual(base.count(line), 1)
        for replacements, issue in (
            ([], "TAX_METHOD_MISSING"), ([b"Tax method | \n"], "TAX_METHOD_MISSING"),
            ([b"Tax method |   \n"], "TAX_METHOD_MISSING"), ([line, line], "TAX_METHOD_AMBIGUOUS"),
            ([line, b"Tax method | PER_LINE_HALF_UP\n"], "TAX_METHOD_AMBIGUOUS"),
            ([b"Tax method | ROUND_DOWN\n"], "TAX_METHOD_UNSUPPORTED"),
        ):
            with self.subTest(replacements=replacements):
                doc = base.replace(line, b"".join(replacements))
                result = process_invoice(doc, LocalMockExtractor())
                self.assertDecision(result, [issue])
                self.assertNotIn("computed_tax_cents", result)
                self.assertNotIn("computed_grand_total_cents", result)
                self.assertAmount(result, "declared_tax", 1)
                self.assertAmount(result, "declared_subtotal_plus_tax", 11)
                # The declared-component equality is still decidable when the method is unknown.
                changed = doc.replace(b"Declared grand total | $0.11", b"Declared grand total | $0.10")
                self.assertNotEqual(changed, doc)
                self.assertDecision(process_invoice(changed, LocalMockExtractor()), [issue, COMPONENTS])

    def test_duplicate_and_malformed_field_evidence(self):
        doc = (FIXTURES / "tax_subtotal_half_up.txt").read_bytes()
        for label, original, code in (
            (b"Tax rate", b"10%", "TAX_RATE_INVALID"),
            (b"Declared tax", b"$0.01", "DECLARED_TAX_INVALID"),
            (b"Declared grand total", b"$0.11", "DECLARED_GRAND_TOTAL_INVALID"),
        ):
            line = label + b" | " + original + b"\n"
            self.assertEqual(doc.count(line), 1)
            for replacement in (line * 2, line.replace(original, b""), line.replace(original, b"1e-2")):
                with self.subTest(field=label, replacement=replacement):
                    result = process_invoice(doc.replace(line, replacement), LocalMockExtractor())
                    self.assertDecision(result, [code])
        for declaration, code in (([], "TAX_METHOD_MISSING"), (["ROUND_DOWN"], "TAX_METHOD_UNSUPPORTED"),
                                  ([PER_LINE, SUBTOTAL], "TAX_METHOD_AMBIGUOUS")):
            with self.subTest(zero_rate=declaration):
                data = record([0], "0", SUBTOTAL)
                data["tax_method_declarations"] = declaration
                result = run_record(data)
                self.assertDecision(result, [code])
                self.assertNotIn("computed_tax_cents", result)
                self.assertNotIn("computed_grand_total_cents", result)
                self.assertAmount(result, "declared_tax", 0)

    def test_incomplete_amounts_never_become_zero(self):
        source = record([0], "0", SUBTOTAL)
        for field, issue in (("tax_rate_percent", "TAX_RATE_MISSING"),
                             ("declared_tax_cents", "DECLARED_TAX_MISSING"),
                             ("declared_grand_total_cents", "DECLARED_GRAND_TOTAL_MISSING")):
            with self.subTest(field=field):
                data = {key: value for key, value in source.items() if key != field}
                result = run_record(data)
                self.assertDecision(result, [issue])
                self.assertNotIn(field, result)
                if field == "tax_rate_percent":
                    self.assertNotIn("computed_tax_cents", result)
                    self.assertNotIn("computed_grand_total_cents", result)
                else:
                    self.assertAmount(result, "computed_tax", 0)

    def test_rate_and_provider_types_fail_closed(self):
        base = record([5, 5], "10", SUBTOTAL)
        for value in ("-1", "100.000001", "0.0000001", "1e1", "NaN", " 10", True, 10.0, None):
            with self.subTest(rate=value):
                result = run_record(dict(base, tax_rate_percent=value))
                self.assertDecision(result, ["TAX_RATE_INVALID"])
                self.assertNotIn("computed_tax_cents", result)
                self.assertNotIn("computed_grand_total_cents", result)
        for field, bad_values in (
            ("tax_method_declarations", (SUBTOTAL, None, True, [3])),
            ("declared_tax_cents", (True, 1.0, -1, "1", 10**18)),
            ("declared_grand_total_cents", (True, 11.0, -1, "11", 10**18)),
        ):
            for value in bad_values:
                with self.subTest(field=field, value=value):
                    result = run_record(dict(base, **{field: value}))
                    issue = ("INVALID_EXTRACTION" if field == "tax_method_declarations"
                             else field.removesuffix("_cents").upper() + "_INVALID")
                    self.assertDecision(result, [issue])


if __name__ == "__main__":
    unittest.main()
