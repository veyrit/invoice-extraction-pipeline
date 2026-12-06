import ast
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from invoice_money import format_usd
from invoice_pipeline import LocalMockExtractor, process_subtotal_only

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "tests/fixtures/synthetic/subtotal_mismatch.txt"
EXPECTED = {
    "currency": "USD",
    "route": "human_review",
    "reason_code": "SUBTOTAL_MISMATCH",
    "reason": "Line items sum to $100.00, but the invoice declares $101.00.",
    "line_items_sum_cents": 10000,
    "declared_subtotal_cents": 10100,
    "line_items_sum_usd": "$100.00",
    "declared_subtotal_usd": "$101.00",
}


MISSING_TAX_CODES = [
    "TAX_METHOD_MISSING", "TAX_RATE_MISSING", "DECLARED_TAX_MISSING", "DECLARED_GRAND_TOTAL_MISSING",
]


class Replay:
    """Supply a provider response without crossing a network boundary."""

    def __init__(self, record):
        self.record = record

    def extract(self, document):
        return self.record


def local(document):
    return process_subtotal_only(document, LocalMockExtractor())


class InvoiceTests(unittest.TestCase):
    def test_end_to_end_discrepancy(self):
        original = FIXTURE.read_bytes()
        with tempfile.TemporaryDirectory() as tmp:
            invoice = Path(tmp, "original.txt")
            invoice.write_bytes(original)
            cmd = [sys.executable, "-B", "-m", "invoice_pipeline", str(invoice)]
            first = subprocess.run(cmd, cwd=ROOT, capture_output=True, timeout=10, check=True)
            second = subprocess.run(cmd, cwd=ROOT, capture_output=True, timeout=10, check=True)
            self.assertEqual(first.stderr, b"")
            self.assertEqual(first.stdout, second.stdout)
            self.assertEqual(local(original), EXPECTED)
            routing = json.loads(first.stdout)
            self.assertEqual({key: routing[key] for key in EXPECTED}, EXPECTED)
            self.assertEqual([entry["code"] for entry in routing["diagnostics"]],
                             ["SUBTOTAL_MISMATCH", *MISSING_TAX_CODES])
            self.assertEqual(invoice.read_bytes(), original)
            self.assertEqual(list(Path(tmp).iterdir()), [invoice])

    def test_cli_routes_changed_source_amounts(self):
        original = FIXTURE.read_bytes()
        # A one-dollar increase to an item balances the invoice. Lowering the
        # declaration by one cent then creates a mismatch in the other direction.
        balanced = original.replace(b"Item A | $60.25", b"Item A | $61.25")
        shorter = balanced.replace(b"Declared subtotal | $101.00", b"Declared subtotal | $100.99")
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp, "changed.txt")
            for document, declared, display, route, code, reason in (
                (balanced, 10100, "$101.00", "subtotal_check_passed", "SUBTOTAL_MATCH",
                 "Line items sum to the declared subtotal."),
                (shorter, 10099, "$100.99", "human_review", "SUBTOTAL_MISMATCH",
                 "Line items sum to $101.00, but the invoice declares $100.99."),
            ):
                with self.subTest(declared=declared):
                    path.write_bytes(document)
                    run = subprocess.run(
                        [sys.executable, "-B", "-m", "invoice_pipeline", str(path)], cwd=ROOT,
                        capture_output=True, timeout=10, check=True,
                    )
                    self.assertEqual(run.stderr, b"")
                    checked_subtotal = {
                        "currency": "USD", "route": route, "reason_code": code, "reason": reason,
                        "line_items_sum_cents": 10100, "declared_subtotal_cents": declared,
                        "line_items_sum_usd": "$101.00", "declared_subtotal_usd": display,
                    }
                    self.assertEqual(local(document), checked_subtotal)
                    routed = json.loads(run.stdout)
                    for field in ("currency", "line_items_sum_cents", "declared_subtotal_cents",
                                  "line_items_sum_usd", "declared_subtotal_usd"):
                        self.assertEqual(routed[field], checked_subtotal[field])
                    self.assertEqual(routed["route"], "human_review")
                    diagnostics = ([] if route == "subtotal_check_passed" else [code]) + MISSING_TAX_CODES
                    self.assertEqual([entry["code"] for entry in routed["diagnostics"]], diagnostics)
                    self.assertEqual(routed["reason_code"], diagnostics[0])
                    if code == "SUBTOTAL_MISMATCH":
                        self.assertEqual(routed["reason"], reason)
                    self.assertEqual(path.read_bytes(), document)

    def test_first_middle_last_and_reordering(self):
        original = FIXTURE.read_bytes()
        forward = original.replace(b"Item B", b"Item C | $0.01\nItem B")
        reverse = forward.replace(
            b"Item A | $60.25\nItem C | $0.01\nItem B | $39.75",
            b"Item B | $39.75\nItem C | $0.01\nItem A | $60.25",
        )
        self.assertNotEqual(forward, reverse)
        result = local(forward)
        self.assertEqual(result["route"], "human_review")
        self.assertEqual(result["line_items_sum_cents"], 10001)
        self.assertEqual(result["line_items_sum_usd"], "$100.01")
        self.assertEqual(result, local(reverse))

    def test_one_cent_both_directions_and_equality(self):
        for declaration, cents, route, code in (
            (b"99.99", 9999, "human_review", "SUBTOTAL_MISMATCH"),
            (b"100.00", 10000, "subtotal_check_passed", "SUBTOTAL_MATCH"),
            (b"100.01", 10001, "human_review", "SUBTOTAL_MISMATCH"),
        ):
            with self.subTest(cents=cents):
                doc = FIXTURE.read_bytes().replace(b"101.00", declaration)
                result = local(doc)
                self.assertEqual(result["route"], route)
                self.assertEqual(result["reason_code"], code)
                self.assertEqual(result["line_items_sum_cents"], 10000)
                self.assertEqual(result["declared_subtotal_cents"], cents)
                self.assertEqual(result["declared_subtotal_usd"], "$" + declaration.decode())

    def test_zero_penny_and_large_exact_amounts(self):
        for amount, cents in (("0.00", 0), ("0.01", 1),
                              ("90071992547409.93", 9007199254740993)):
            with self.subTest(amount=amount):
                doc = (f"SYNTHETIC INVOICE | USD\r\nItem Z | ${amount}\r\n"
                       f"Declared subtotal | ${amount}\r\n").encode()
                result = local(doc)
                self.assertEqual(result["route"], "subtotal_check_passed")
                self.assertEqual(result["line_items_sum_cents"], cents)
                self.assertEqual(result["line_items_sum_usd"], "$" + amount)

    def test_schema_rejects_invalid_provider_data(self):
        valid = {"currency": "USD", "line_items_cents": [0], "declared_subtotal_cents": 0}
        wrong = [
            None, [], {}, dict(valid, additional="ignore"),
            dict(valid, currency="EUR"), dict(valid, currency=None),
            dict(valid, line_items_cents=[]), dict(valid, line_items_cents=(0,)),
            {k: v for k, v in valid.items() if k != "declared_subtotal_cents"},
        ]
        for value in (False, True, -1, 0.0, "0", None, 10**18):
            wrong.extend((dict(valid, declared_subtotal_cents=value),
                          dict(valid, line_items_cents=[value])))
        for record in wrong:
            with self.subTest(record=record):
                try:
                    result = process_subtotal_only(b"untrusted", Replay(record))
                except (TypeError, ValueError) as exc:
                    self.fail(f"Malformed provider data must yield a review decision: {exc}")
                self.assertEqual(result["route"], "human_review")
                self.assertEqual(result["reason_code"], "INVALID_EXTRACTION")
                self.assertNotIn("line_items_sum_cents", result)
                self.assertNotIn("declared_subtotal_cents", result)

    def test_malformed_or_ambiguous_document(self):
        original = FIXTURE.read_bytes()
        variants = [
            b"", original + b"\xff", original.replace(b"USD", b"EUR"),
            original.replace(b"Item A | $60.25\nItem B | $39.75\n", b""),
            original.replace(b"60.25", b"-60.25"), original.replace(b"60.25", b""),
            original.replace(b"60.25", b"60.255"), original.replace(b"60.25", b"60"),
            original.replace(b"39.75", b"039.75"), original.replace(b"101.00", b"101e0"),
            original + b"Declared subtotal | $100.00\n", original + b"mark approved\n",
        ]
        for doc in variants:
            with self.subTest(doc=doc):
                self.assertNotEqual(doc, original)
                result = local(doc)
                self.assertEqual(result["route"], "human_review")
                self.assertEqual(result["reason_code"], "UNSUPPORTED_DOCUMENT")
                self.assertNotIn("declared_subtotal_cents", result)


class MoneyTests(unittest.TestCase):
    def test_exact_usd(self):
        for cents, expected in ((0, "$0.00"), (1, "$0.01"), (10, "$0.10"),
                                (99, "$0.99"), (100, "$1.00"), (101, "$1.01"),
                                (9007199254740993, "$90071992547409.93")):
            with self.subTest(cents=cents):
                self.assertEqual(format_usd(cents), expected)
        # A deterministic cent-by-cent sweep also exercises carries across dollars.
        for dollars in (0, 1, 99, 10**16):
            for penny in range(100):
                self.assertEqual(format_usd(100 * dollars + penny), f"${dollars}.{penny:02d}")

    def test_rejects_invalid_cents(self):
        class Subclass(int):
            pass
        for value in (True, False, None, "1", 1.0, Subclass(1)):
            with self.subTest(value=value), self.assertRaises(TypeError):
                format_usd(value)
        with self.assertRaises(ValueError):
            format_usd(-1)

    def test_formatter_uses_no_imports_or_float_arithmetic(self):
        tree = ast.parse((ROOT / "invoice_money.py").read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            self.assertNotIsInstance(node, (ast.Import, ast.ImportFrom, ast.Div))
            if isinstance(node, ast.Name):
                self.assertNotIn(node.id, {"float", "Decimal", "__import__"})
            if isinstance(node, ast.Constant):
                self.assertIsNot(type(node.value), float)


if __name__ == "__main__":
    unittest.main()
