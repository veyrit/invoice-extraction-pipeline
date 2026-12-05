"""Prove named tests detect faults in disposable copies of the Step 1 slice."""

import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FILES = (
    "invoice_pipeline.py", "invoice_money.py", "tests/__init__.py",
    "tests/test_invoice_pipeline.py", "tests/fixtures/synthetic/subtotal_mismatch.txt",
)
INVOICE = "tests.test_invoice_pipeline.InvoiceTests."
MONEY_TEST = "tests.test_invoice_pipeline.MoneyTests.test_exact_usd"
# Each replacement changes one decision or one observable value.
FAULTS = (
    ("omit-first-line", "computed = sum(items)", "computed = sum(items[1:])",
     INVOICE + "test_first_middle_last_and_reordering"),
    ("one-cent-tolerance", "if computed != declared:", "if abs(computed - declared) > 1:",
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
    clean = {"ran": 1, "errors": 0, "skipped": 0, "failures": []}
    if run_probe(directory, test_id) != clean:
        raise RuntimeError(f"{name}: clean control failed")
    path.write_text(changed, encoding="utf-8")
    try:
        result = run_probe(directory, test_id)
        if (result["ran"] != 1 or result["errors"] or result["skipped"]
                or not result["failures"]
                or set(result["failures"]) != {"AssertionError"}):
            raise RuntimeError(f"{name}: expected a test assertion, observed {result}")
    finally:
        path.write_text(original, encoding="utf-8")
    if run_probe(directory, test_id) != clean:
        raise RuntimeError(f"{name}: restored control failed")
    print(f"KILLED {name} ({test_id})")


def main() -> None:
    with tempfile.TemporaryDirectory(prefix="invoice-step1-mutations-") as tmp:
        directory = Path(tmp)
        for relative in FILES:
            target = directory / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / relative, target)
        source = (directory / "invoice_pipeline.py").read_text(encoding="utf-8")
        for name, before, after, test_id in FAULTS:
            if source.count(before) != 1:
                raise RuntimeError(f"{name}: expected exactly one mutation site")
            trial(directory, "invoice_pipeline.py", source, source.replace(before, after), name, test_id)
        # Replace the formatter's behavior independently of which implementation Codex drafted.
        money = (directory / "invoice_money.py").read_text(encoding="utf-8")
        lossy = "def format_usd(cents: int) -> str:\n    return f'${cents / 100:.2f}'\n"
        trial(directory, "invoice_money.py", money, lossy, "float-display-rounding", MONEY_TEST)
    print(f"PASS {len(FAULTS) + 1} mutations; clean and restored controls passed")


if __name__ == "__main__":
    if len(sys.argv) == 4 and sys.argv[1] == "--probe":
        probe(Path(sys.argv[2]), sys.argv[3])
    elif len(sys.argv) == 1:
        main()
    else:
        raise SystemExit("Usage: verify_mutations.py")
