"""Exercise mutation placement across the integer rounding implementations accepted by Step 2."""
import ast
import contextlib
import io
import tempfile
import textwrap
import unittest
from pathlib import Path

from scripts.verify_mutations import ROUNDING_FAULTS, changed_rounding_decision, trial

PREFIX = '''"""Synthetic alternative implementation used only in tests."""
def round_half_up(numerator: int, denominator: int) -> int:
    """Use half-up rounding."""
    if type(numerator) is not int:
        raise TypeError("numerator type")
    if type(denominator) is not int:
        raise TypeError("denominator type")
    if numerator < 0 or denominator < 1:
        raise ValueError("invalid rational")
    whole_cents, residual = divmod(numerator, denominator)
'''

DECISIONS = (
    "return whole_cents + ({check})",
    "return whole_cents + int({check})",
    "return whole_cents + (1 if {check} else 0)",
    "return whole_cents + 1 if {check} else whole_cents",
    "if {check}:\n    return whole_cents + 1\nreturn whole_cents",
    "if {check}:\n    return whole_cents + 1\nelse:\n    return whole_cents",
    "if {check}:\n    whole_cents += 1\nreturn whole_cents",
)


def compile_fixture(source):
    namespace = {}
    exec(compile(source, "<synthetic-rounding-variant>", "exec"), namespace)
    return namespace["round_half_up"]


def protected_prefix(source):
    statements = ast.parse(source).body[-1].body
    for i, statement in enumerate(statements):
        if isinstance(statement, ast.Assign):
            return [ast.dump(item) for item in statements[:i + 1]]
    raise AssertionError("Fixture lost its quotient and remainder assignment")


class RoundingMutationTests(unittest.TestCase):
    def test_every_admitted_decision_shape(self):
        # Columns are the correct result, ties-down result and floating-point result, respectively.
        # Separate witnesses ensure that installing the same mutant twice cannot satisfy the test.
        big = 2**53 + 1
        cases = ((0, 3, 0, 0, 0), (1, 3, 0, 0, 0), (2, 3, 1, 1, 1),
                 (1, 2, 1, 0, 1), (3, 2, 2, 1, 2), (2 * big, 2, big, big, big - 1))
        variants = set()
        column = {"round-ties-down": 3, "float-tax-rounding": 4}
        self.assertEqual(set(column), {name for name, _ in ROUNDING_FAULTS})
        for doubled in ("2 * residual", "residual * 2"):
            for check in (doubled + " >= denominator", "denominator <= " + doubled):
                for tail in DECISIONS:
                    source = PREFIX + textwrap.indent(tail.format(check=check), "    ") + "\n"
                    variants.add(ast.dump(ast.parse(source)))
                    clean = compile_fixture(source)
                    with self.subTest(tail=tail, check=check):
                        self.assertEqual([clean(row[0], row[1]) for row in cases], [row[2] for row in cases])
                    for name, expression in ROUNDING_FAULTS:
                        with self.subTest(name=name, tail=tail, check=check):
                            mutated = changed_rounding_decision(source, expression)
                            self.assertEqual(protected_prefix(mutated), protected_prefix(source))
                            faulty = compile_fixture(mutated)
                            self.assertEqual([faulty(row[0], row[1]) for row in cases],
                                             [row[column[name]] for row in cases])
                            for args, error, reason in (
                                ((True, 2), TypeError, "numerator type"),
                                ((1, False), TypeError, "denominator type"),
                                ((-1, 2), ValueError, "invalid rational"),
                                ((1, 0), ValueError, "invalid rational"),
                            ):
                                with self.assertRaisesRegex(error, reason):
                                    faulty(*args)
        self.assertEqual(len(variants), 28)

    def test_trial_restores_bytes_and_rejects_survivor(self):
        # Exercise the real isolated probes on a two-return decision, including a surviving no-op.
        source = PREFIX + "    if 2 * residual >= denominator:\n        return whole_cents + 1\n    return whole_cents\n"
        original_bytes = source.replace("\n", "\r\n").encode("utf-8")
        probes = """from unittest import TestCase
from tax_rounding import round_half_up

class Checks(TestCase):
    def test_decision(self):
        self.assertEqual(round_half_up(1, 2), 1)
        self.assertEqual(round_half_up(18014398509481986, 2), 9007199254740993)
"""
        with tempfile.TemporaryDirectory(prefix="rounding-mutation-controls-") as tmp:
            directory = Path(tmp)
            path = directory / "tax_rounding.py"
            path.write_bytes(original_bytes)
            (directory / "probe_test.py").write_text(probes, encoding="utf-8")
            test_id = "probe_test.Checks.test_decision"
            for name, expression in ROUNDING_FAULTS:
                with self.subTest(name=name), contextlib.redirect_stdout(io.StringIO()):
                    changed = changed_rounding_decision(source, expression)
                    trial(directory, path.name, source, changed, name, test_id)
                    self.assertEqual(path.read_bytes(), original_bytes)
            with self.assertRaisesRegex(RuntimeError, "expected a test assertion"):
                trial(directory, path.name, source, source, "no-op control", test_id)
            self.assertEqual(path.read_bytes(), original_bytes)
