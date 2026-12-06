"""Prove named tests detect faults in disposable copies of the subtotal and tax slices."""

import ast
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FILES = (
    "invoice_pipeline.py", "invoice_money.py", "invoice_tax.py", "tax_rounding.py", "tests/__init__.py",
    "tests/test_invoice_tax.py", "tests/fixtures/synthetic/tax_subtotal_half_up.txt",
    "tests/fixtures/synthetic/tax_per_line_half_up.txt",
    "tests/test_invoice_pipeline.py", "tests/fixtures/synthetic/subtotal_mismatch.txt",
)
INVOICE = "tests.test_invoice_pipeline.InvoiceTests."
MONEY_TEST = "tests.test_invoice_pipeline.MoneyTests.test_exact_usd"
# Each replacement changes one decision or one observable value.
FAULTS = (
    ("omit-first-line", "computed = sum(items)", "computed = sum(items[1:])",
     INVOICE + "test_first_middle_last_and_reordering"),
    ("one-cent-tolerance", "if computed != declared:\n        result = _review",
     "if abs(computed - declared) > 1:\n        result = _review",
     INVOICE + "test_one_cent_both_directions_and_equality"),
    ("wrong-display-label", '"line_items_sum_usd": computed_usd', '"line_items_sum_usd": declared_usd',
     INVOICE + "test_end_to_end_discrepancy"),
    ("wrong-mismatch-code", 'result = _review("SUBTOTAL_MISMATCH",',
     'result = _review("SUBTOTAL_MATCH",', INVOICE + "test_end_to_end_discrepancy"),
    ("pass-subtotal-mismatch", '"route": "human_review", "reason_code": code',
     '"route": ("subtotal_check_passed" if code == "SUBTOTAL_MISMATCH" else "human_review"), "reason_code": code',
     INVOICE + "test_cli_routes_changed_source_amounts"),
    ("bool-is-money", "type(value) is int", "isinstance(value, int)",
     INVOICE + "test_schema_rejects_invalid_provider_data"),
    ("invent-missing-document-cents", 'return _review("UNSUPPORTED_DOCUMENT",',
     'return dict(declared_subtotal_cents=0) | _review("UNSUPPORTED_DOCUMENT",',
     INVOICE + "test_malformed_or_ambiguous_document"),
)


TAX = "tests.test_invoice_tax.InvoiceTaxTests."
SUBTOTAL_EXPRESSION = "return round_half_up(sum(items) * numerator, denominator)"
PER_LINE_EXPRESSION = "return sum(round_half_up(item * numerator, denominator) for item in items)"
TAX_FAULTS = (
    ("invoice_tax.py", "round-each-line-under-subtotal-rule", SUBTOTAL_EXPRESSION, PER_LINE_EXPRESSION,
     TAX + "test_boundary_cli_and_crossed_declarations"),
    ("invoice_tax.py", "round-once-under-per-line-rule", PER_LINE_EXPRESSION, SUBTOTAL_EXPRESSION,
     TAX + "test_boundary_cli_and_crossed_declarations"),
    ("invoice_tax.py", "drop-fractional-percent", 'int(whole) * scale + int(fraction or "0")',
     'int(whole) * scale', TAX + "test_exact_half_up_and_neighbours"),
    ("invoice_pipeline.py", "tax-one-cent-tolerance",
     '_compare(tax_cents, declared_tax,', '_compare(declared_tax if abs(tax_cents - declared_tax) == 1 else tax_cents, declared_tax,',
     TAX + "test_boundary_cli_and_crossed_declarations"),
    ("invoice_pipeline.py", "total-one-cent-tolerance",
     '_compare(computed_grand, grand,', '_compare(grand if abs(computed_grand - grand) == 1 else computed_grand, grand,',
     TAX + "test_both_totals_are_independent"),
    ("invoice_pipeline.py", "lose-declared-component-crossfoot",
     '_compare(component_sum, grand,', '_compare(grand, grand,',
     TAX + "test_both_totals_are_independent"),
    ("invoice_pipeline.py", "use-declared-subtotal-for-computed-grand",
     'computed_grand = subtotal["line_items_sum_cents"] + tax_cents',
     'computed_grand = record["declared_subtotal_cents"] + tax_cents',
     TAX + "test_both_totals_are_independent"),
    ("invoice_pipeline.py", "suppress-later-discrepancies",
     '"diagnostics": diagnostics}', '"diagnostics": diagnostics[:1]}',
     TAX + "test_both_totals_are_independent"),
    ("invoice_pipeline.py", "default-absent-tax-method",
     'record.get("tax_method_declarations", [])', 'record.get("tax_method_declarations", ["SUBTOTAL_HALF_UP"])',
     TAX + "test_missing_ambiguous_and_unsupported_rules"),
    ("invoice_pipeline.py", "accept-duplicate-tax-method",
     'elif len(values) > 1:', 'elif len(set(values)) > 1:',
     TAX + "test_missing_ambiguous_and_unsupported_rules"),
    ("invoice_pipeline.py", "default-unsupported-tax-method",
     'diagnostics.append(_diagnostic("TAX_METHOD_UNSUPPORTED", "The declared tax method is unsupported."))',
     'return "SUBTOTAL_HALF_UP"', TAX + "test_missing_ambiguous_and_unsupported_rules"),
)

# Replace the rounding decision only. Both mutants retain the original signature and input guards.
ROUNDING_FAULTS = (
    ("round-ties-down", "numerator // denominator + int(2 * (numerator % denominator) > denominator)"),
    ("float-tax-rounding", "int(numerator / denominator + 0.5)"),
)


def changed_rounding_decision(source: str, expression: str) -> str:
    tree = ast.parse(source)
    functions = [node for node in tree.body if isinstance(node, ast.FunctionDef)]
    if len(functions) != 1 or functions[0].name != "round_half_up":
        raise RuntimeError("Expected the generated round_half_up function")
    function = functions[0]
    division = ast.dump(ast.parse("divmod(numerator, denominator)", mode="eval").body)
    anchors = [i for i, node in enumerate(function.body)
               if isinstance(node, ast.Assign) and ast.dump(node.value) == division]
    if len(anchors) != 1 or anchors[0] == len(function.body) - 1:
        raise RuntimeError("Expected a rounding decision after the exact divmod assignment")
    # The admitted decision may use two returns or increment the quotient before returning.
    # Replace the whole decision so every valid input takes the same deliberately faulty path.
    new_result = ast.Return(value=ast.parse(expression, mode="eval").body)
    function.body[anchors[0] + 1:] = [new_result]
    return ast.unparse(tree) + "\n"


def run_probe(directory: Path, test_id: str) -> dict:
    cmd = [sys.executable, "-I", "-B", str(Path(__file__).resolve()), "--probe",
           str(directory), test_id]
    completed = subprocess.run(cmd, cwd=directory, capture_output=True, text=True,
                               check=True, timeout=15)
    return json.loads(completed.stdout)


class AssertionResult(unittest.TestResult):
    def __init__(self):
        super().__init__()
        self.failure_types = []

    def addFailure(self, test, err):
        self.failure_types.append(err[0].__name__)
        super().addFailure(test, err)

    def addSubTest(self, test, subtest, err):
        if err is not None and issubclass(err[0], test.failureException):
            self.failure_types.append(err[0].__name__)
        super().addSubTest(test, subtest, err)


def probe(directory: Path, test_id: str) -> None:
    sys.path.insert(0, str(directory))
    suite = unittest.defaultTestLoader.loadTestsFromName(test_id)
    result = AssertionResult()
    suite.run(result)
    print(json.dumps({
        "ran": result.testsRun,
        "errors": len(result.errors),
        "skipped": len(result.skipped),
        "failures": result.failure_types,
    }))


def trial(directory: Path, relative: str, original: str, changed: str,
          name: str, test_id: str) -> None:
    path = directory / relative
    original_bytes = path.read_bytes()
    if path.read_text(encoding="utf-8") != original:
        raise RuntimeError(f"{name}: original bytes do not match the expected source")
    clean = {"ran": 1, "errors": 0, "skipped": 0, "failures": []}
    if run_probe(directory, test_id) != clean:
        raise RuntimeError(f"{name}: clean control failed")
    try:
        path.write_text(changed, encoding="utf-8")
        result = run_probe(directory, test_id)
        if (result["ran"] != 1 or result["errors"] or result["skipped"]
                or not result["failures"]
                or set(result["failures"]) != {"AssertionError"}):
            raise RuntimeError(f"{name}: expected a test assertion, observed {result}")
    finally:
        path.write_bytes(original_bytes)
        if path.read_bytes() != original_bytes:
            raise RuntimeError(f"{name}: could not restore the original source bytes")
    if run_probe(directory, test_id) != clean:
        raise RuntimeError(f"{name}: restored control failed")
    print(f"KILLED {name} ({test_id})")


def main() -> None:
    with tempfile.TemporaryDirectory(prefix="invoice-mutations-") as tmp:
        directory = Path(tmp)
        for relative in FILES:
            target = directory / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / relative, target)
        edits = [("invoice_pipeline.py", *spec) for spec in FAULTS] + list(TAX_FAULTS)
        for relative, name, before, after, test_id in edits:
            source = (directory / relative).read_text(encoding="utf-8")
            if source.count(before) != 1:
                raise RuntimeError(f"{name}: expected exactly one mutation site")
            trial(directory, relative, source, source.replace(before, after), name, test_id)
        rounding = (directory / "tax_rounding.py").read_text(encoding="utf-8")
        for name, expression in ROUNDING_FAULTS:
            changed = changed_rounding_decision(rounding, expression)
            trial(directory, "tax_rounding.py", rounding, changed, name,
                  TAX + "test_exact_half_up_and_neighbours")
        # Replace the formatter's behavior independently of which implementation Codex drafted.
        money = (directory / "invoice_money.py").read_text(encoding="utf-8")
        lossy = "def format_usd(cents: int) -> str:\n    return f'${cents / 100:.2f}'\n"
        trial(directory, "invoice_money.py", money, lossy, "float-display-rounding", MONEY_TEST)
    count = len(FAULTS) + len(TAX_FAULTS) + len(ROUNDING_FAULTS) + 1
    print(f"PASS {count} mutations; clean and restored controls passed")


if __name__ == "__main__":
    if len(sys.argv) == 4 and sys.argv[1] == "--probe":
        probe(Path(sys.argv[2]), sys.argv[3])
    elif len(sys.argv) == 1:
        main()
    else:
        raise SystemExit("Usage: verify_mutations.py")
