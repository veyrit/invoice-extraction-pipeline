"""Real-PDF extraction, fail-closed routing and raw-byte queue identity regressions."""
import hashlib
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from invoice_pipeline import LocalMockExtractor, process_invoice
from invoice_pdf_layouts import extract_pdf
from invoice_pdf_reader import PdfReviewError, read_pdf
from pdf_money import pdf_money_cents
from review_queue import append_note, get_entry
from tests.pdf_fixtures import edge_pdf, invoice_pdf, layout_runs, pdf_pages

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests/fixtures/synthetic"
LAYOUTS = ("labeled", "table")
SUBTOTAL = "SUBTOTAL_HALF_UP"
PER_LINE = "PER_LINE_HALF_UP"
DEFAULT_FIELDS = (
    ("Declared subtotal", "$0.10"), ("Tax method", SUBTOTAL), ("Tax rate", "10%"),
    ("Declared tax", "$0.01"), ("Declared grand total", "$0.11"),
)


def routed(raw):
    return process_invoice(raw, LocalMockExtractor())


def declared(*, method=SUBTOTAL, subtotal="$0.10", tax="$0.01", grand="$0.11", rate="10%"):
    return (("Declared subtotal", subtotal), ("Tax method", method), ("Tax rate", rate),
            ("Declared tax", tax), ("Declared grand total", grand))


class PDFInvoiceTests(unittest.TestCase):
    def cli(self, path, *options):
        result = subprocess.run([sys.executable, "-B", "-m", "invoice_pipeline", str(path), *options],
                                cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr.decode(errors="replace"))
        self.assertEqual(result.stderr, b"")
        return json.loads(result.stdout)

    def assertIssues(self, result, issues):
        self.assertEqual(result["route"], "human_review" if issues else "arithmetic_checks_passed")
        self.assertEqual(result["reason_code"], issues[0] if issues else "INVOICE_ARITHMETIC_MATCH")
        self.assertEqual([item["code"] for item in result["diagnostics"]], issues)
        if issues:
            self.assertTrue(result["reason"].strip())
            self.assertEqual(result["reason"], result["diagnostics"][0]["reason"])

    def assertNoAmounts(self, result):
        self.assertFalse(any(key.endswith(("_cents", "_usd")) for key in result), result)

    def assertAmount(self, result, name, cents):
        self.assertIs(type(result[name + "_cents"]), int)
        self.assertEqual(result[name + "_cents"], cents)
        self.assertEqual(result[name + "_usd"], f"${cents // 100}.{cents % 100:02d}")

    def test_real_fixtures_share_an_independent_contract(self):
        expected = {
            "currency": "USD", "line_items_cents": [5, 5], "declared_subtotal_cents": 10,
            "tax_method_declarations": [SUBTOTAL], "tax_rate_percent": "10",
            "declared_tax_cents": 1, "declared_grand_total_cents": 11,
        }
        for layout in LAYOUTS:
            with self.subTest(layout=layout):
                source = FIXTURES / ("invoice_" + layout + ".pdf")
                raw = source.read_bytes()
                self.assertTrue(raw.startswith(b"%PDF-"))
                self.assertEqual(raw, invoice_pdf(layout))
                self.assertEqual(extract_pdf(raw), expected)
                outcome = self.cli(source)
                self.assertEqual(outcome, routed(raw))
                self.assertIssues(outcome, [])
                for name, cents in (("line_items_sum", 10), ("declared_subtotal", 10), ("computed_tax", 1),
                                    ("declared_tax", 1), ("computed_grand_total", 11),
                                    ("declared_subtotal_plus_tax", 11), ("declared_grand_total", 11)):
                    self.assertAmount(outcome, name, cents)
                self.assertEqual(source.read_bytes(), raw)

    def test_both_layouts_feed_the_same_arithmetic_decisions(self):
        # Compare each rounding method to both possible declarations on two five-cent lines.
        for layout in LAYOUTS:
            for method, correct in ((SUBTOTAL, 1), (PER_LINE, 2)):
                for tax in (1, 2):
                    with self.subTest(layout=layout, method=method, tax=tax):
                        fields = declared(method=method, tax=f"$0.0{tax}", grand=f"$0.1{tax}")
                        result = routed(invoice_pdf(layout, fields=fields))
                        issues = [] if tax == correct else ["TAX_MISMATCH", "GRAND_TOTAL_MISMATCH"]
                        self.assertIssues(result, issues)
                        self.assertEqual(result["tax_method"], method)
                        self.assertAmount(result, "computed_tax", correct)
                        self.assertAmount(result, "declared_tax", tax)
                        self.assertAmount(result, "computed_grand_total", 10 + correct)
                        self.assertAmount(result, "declared_subtotal_plus_tax", 10 + tax)
            fields = declared(subtotal="$0.12", tax="$0.03", grand="$0.14")
            discrepant = routed(invoice_pdf(layout, fields=fields))
            self.assertIssues(discrepant, ["SUBTOTAL_MISMATCH", "TAX_MISMATCH",
                                           "GRAND_TOTAL_COMPONENT_MISMATCH", "GRAND_TOTAL_MISMATCH"])
            for name, cents in (("line_items_sum", 10), ("declared_subtotal", 12), ("declared_tax", 3),
                                ("computed_tax", 1), ("computed_grand_total", 11),
                                ("declared_subtotal_plus_tax", 15), ("declared_grand_total", 14)):
                self.assertAmount(discrepant, name, cents)

    def test_layout_geometry_and_nontrivial_line_values(self):
        items = (("Item A", "$60.25"), ("Item B", "$39.75"))
        fields = declared(subtotal="$100.00", tax="$10.00", grand="$110.00")
        for layout in LAYOUTS:
            with self.subTest(layout=layout):
                normally = invoice_pdf(layout, items=items, fields=fields)
                reversed_paint = invoice_pdf(layout, items=items, fields=fields, reverse_paint=True)
                self.assertNotEqual(normally, reversed_paint)
                for raw in (normally, reversed_paint):
                    entry = extract_pdf(raw)
                    self.assertEqual(entry["line_items_cents"], [6025, 3975])
                    self.assertEqual(entry["declared_subtotal_cents"], 10000)
                    self.assertIssues(routed(raw), [])
        table = layout_runs("table", items=items, fields=fields)
        selected = [i for i, (_, _, text) in enumerate(table) if text == "$60.25"]
        self.assertEqual(len(selected), 1)
        i = selected[0]
        x, y, value = table[i]
        for extra in ((x, y, "$60.26"), (x + 90, y, "$60.26")):
            with self.subTest(extra=extra):
                bad = routed(pdf_pages([*table, extra]))
                self.assertEqual(bad["route"], "human_review")
                self.assertIn(bad["reason_code"], {"PDF_INVALID_FIELD", "PDF_UNSUPPORTED_LAYOUT"})
                self.assertNoAmounts(bad)
        # A correctly spelled value in the wrong column must not be attached to a label.
        displaced = list(table)
        displaced[i] = (x + 12, y, value)
        self.assertIssues(routed(pdf_pages(displaced)), ["PDF_UNSUPPORTED_LAYOUT"])
        labeled = layout_runs("labeled")
        x1, y1, text1 = labeled[1]
        labeled[1] = (x1 + 12, y1, text1)
        self.assertIssues(routed(pdf_pages(labeled)), ["PDF_UNSUPPORTED_LAYOUT"])
        moved = list(table)
        moved[i] = (x, y - 7, value)
        bad = routed(pdf_pages(moved))
        self.assertEqual(bad["route"], "human_review")
        self.assertIn(bad["reason_code"], {"PDF_INVALID_FIELD", "PDF_UNSUPPORTED_LAYOUT"})
        self.assertNoAmounts(bad)

    def test_recognized_but_degraded_fields_never_become_zero(self):
        for layout in LAYOUTS:
            documents = {
                "subtotal": invoice_pdf(layout, fields=declared(subtotal="$1O0.00")),
                "one item": invoice_pdf(layout, items=(("Item A", "$0.O5"), ("Item B", "$0.05"))),
                "empty item": invoice_pdf(layout, items=(("Item A", "$"), ("Item B", "$0.05"))),
                "rate": invoice_pdf(layout, fields=declared(rate="1O%")),
                "method": invoice_pdf(layout, fields=declared(method="???")),
                "missing method": invoice_pdf(layout, fields=tuple(x for x in DEFAULT_FIELDS if x[0] != "Tax method")),
                "duplicate tax": invoice_pdf(layout, fields=(*DEFAULT_FIELDS, ("Declared tax", "$0.00"))),
                "duplicate item": invoice_pdf(layout, items=(("Item A", "$0.05"), ("Item A", "$0.05"))),
            }
            for label, raw in documents.items():
                with self.subTest(layout=layout, damage=label):
                    result = routed(raw)
                    self.assertIssues(result, ["PDF_INVALID_FIELD"])
                    self.assertNoAmounts(result)
            zero = routed(invoice_pdf(layout, items=(("Item Z", "$0.00"),),
                                      fields=declared(subtotal="$0.00", tax="$0.00", grand="$0.00")))
            self.assertIssues(zero, [])
            self.assertAmount(zero, "computed_grand_total", 0)
            wide = "$90071992547409.93"
            large = routed(invoice_pdf(layout, items=(("Item A", wide),),
                                       fields=declared(subtotal=wide, tax="$0.00", grand=wide, rate="0%")))
            self.assertIssues(large, [])
            self.assertAmount(large, "computed_grand_total", 2**53 + 1)
            unsupported = routed(invoice_pdf(layout, fields=declared(method="HALF_EVEN")))
            self.assertIssues(unsupported, ["TAX_METHOD_UNSUPPORTED"])
            self.assertNotIn("computed_tax_cents", unsupported)
            self.assertNotIn("computed_grand_total_cents", unsupported)

    def test_reader_failures_are_explicit_on_real_pdf_bytes(self):
        valid = invoice_pdf("labeled")
        cases = (
            ("image", edge_pdf("image"), "PDF_IMAGE_CONTENT"), ("mixed", edge_pdf("mixed"), "PDF_IMAGE_CONTENT"),
            ("blank", pdf_pages("blank"), "PDF_EMPTY_TEXT"),
            ("whitespace", edge_pdf("whitespace"), "PDF_EMPTY_TEXT"),
            ("encrypted", edge_pdf("encrypted"), "PDF_ENCRYPTED"),
            ("malformed", edge_pdf("malformed"), "PDF_MALFORMED"),
            ("wrong xref pointer", edge_pdf("bad_startxref"), "PDF_MALFORMED"),
            ("foreign bytes after EOF", valid + b"unparsed data\n", "PDF_MALFORMED"),
            ("truncated", valid[:len(valid) // 2], "PDF_MALFORMED"),
        )
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp, "synthetic.pdf")
            for label, raw, code in cases:
                with self.subTest(kind=label):
                    with self.assertRaises(PdfReviewError) as caught:
                        read_pdf(raw)
                    self.assertEqual(caught.exception.code, code)
                    path.write_bytes(raw)
                    outcome = self.cli(path)
                    self.assertIssues(outcome, [code])
                    self.assertEqual(outcome, routed(raw))
                    self.assertNoAmounts(outcome)
                    self.assertEqual(path.read_bytes(), raw)
            for raw in (b"", b"broken file signature\n" + valid[8:]):
                path.write_bytes(raw)
                outcome = self.cli(path)
                self.assertIssues(outcome, ["PDF_MALFORMED"])
                self.assertNoAmounts(outcome)

    def test_flate_decoding_preserves_text_and_rejects_bad_streams(self):
        for layout in LAYOUTS:
            with self.subTest(layout=layout):
                plain = invoice_pdf(layout)
                compressed = invoice_pdf(layout, compress=True)
                self.assertIn(b"/FlateDecode", compressed)
                self.assertNotEqual(plain, compressed)
                self.assertEqual(read_pdf(compressed), read_pdf(plain))
                self.assertEqual(routed(compressed), routed(plain))
                self.assertIssues(routed(compressed), [])
        exact = edge_pdf("exact_flate")
        self.assertEqual(read_pdf(exact), read_pdf(invoice_pdf("labeled")))
        self.assertIssues(routed(exact), [])
        unknown = invoice_pdf("table", compress=True).replace(b"/FlateDecode", b"/BogusFilter")
        self.assertIn(b"/BogusFilter", unknown)
        rejected = routed(unknown)
        self.assertIssues(rejected, ["PDF_UNSUPPORTED_FEATURE"])
        self.assertNoAmounts(rejected)
        for form, code in (("bad_flate", "PDF_MALFORMED"), ("trailing_flate", "PDF_MALFORMED"),
                           ("oversize_flate", "PDF_UNSUPPORTED_FEATURE")):
            with self.subTest(form=form):
                raw = edge_pdf(form)
                with self.assertRaises(PdfReviewError) as error:
                    read_pdf(raw)
                self.assertEqual(error.exception.code, code)
                result = routed(raw)
                self.assertIssues(result, [code])
                self.assertNoAmounts(result)

    def test_unsupported_layouts_never_guess_fields(self):
        labels = layout_runs("labeled")
        table = layout_runs("table")
        cases = (
            pdf_pages([(72, 700, "unrecognized document"), (72, 650, "$100.00")]),
            pdf_pages(labels, table),
        )
        for raw in cases:
            with self.subTest(length=len(raw)):
                outcome = routed(raw)
                self.assertIssues(outcome, ["PDF_UNSUPPORTED_LAYOUT"])
                self.assertNoAmounts(outcome)

    def test_raw_pdf_version_identity_and_independent_histories(self):
        raw = invoice_pdf("table", fields=declared(tax="$0.02", grand="$0.12"))
        marker = b"startxref"
        self.assertEqual(raw.count(marker), 1)
        # Additional trailer whitespace leaves page contents and earlier xref offsets unchanged.
        version = raw.replace(marker, b" \n" + marker)
        self.assertNotEqual(raw, version)
        self.assertEqual(read_pdf(raw), read_pdf(version))
        self.assertEqual(routed(raw), routed(version))
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp, "review.db")
            path = Path(tmp, "invoice.pdf")
            def submit(doc, source):
                path.write_bytes(doc)
                out = self.cli(path, "--queue", str(db), "--source-document-id", source)
                self.assertEqual(path.read_bytes(), doc)
                return out
            self.assertIssues(submit(invoice_pdf("labeled"), "A"), [])
            self.assertFalse(db.exists())
            key = hashlib.sha256(raw).hexdigest()
            vkey = hashlib.sha256(version).hexdigest()
            self.assertNotEqual(key, vkey)
            for doc, source, hashed, created in ((raw, "A", key, True), (raw, "B", key, True),
                                                  (version, "A", vkey, True), (raw, "A", key, False)):
                result = submit(doc, source)
                self.assertEqual(result.pop("queue"), {"source_document_id": source, "content_hash": hashed,
                                                       "created": created})
                self.assertIssues(result, ["TAX_MISMATCH", "GRAND_TOTAL_MISMATCH"])
            append_note(db, "A", key, "inspect the first PDF")
            entries = [get_entry(db, source, hashed) for source, hashed in (("A", key), ("B", key), ("A", vkey))]
            self.assertTrue(all(entry is not None for entry in entries))
            self.assertEqual([[ev["note"] for ev in entry["history"]] for entry in entries],
                             [[None, "inspect the first PDF"], [None], [None]])
            self.assertIs(submit(raw, "A")["queue"]["created"], False)
            self.assertEqual(get_entry(db, "A", key), entries[0])
            # Extraction failures carry their own raw hash and independent diagnostic evidence.
            for code, damaged in (("PDF_IMAGE_CONTENT", edge_pdf("image")),
                                  ("PDF_INVALID_FIELD", invoice_pdf("labeled", fields=declared(tax="$0.O1")))):
                rejected = submit(damaged, "A")
                saved_key = hashlib.sha256(damaged).hexdigest()
                self.assertEqual(rejected.pop("queue"), {"source_document_id": "A",
                                                        "content_hash": saved_key, "created": True})
                self.assertIssues(rejected, [code])
                self.assertNoAmounts(rejected)
                stored = get_entry(db, "A", saved_key)
                self.assertIsNotNone(stored)
                self.assertEqual(stored["routing"], rejected)
            self.assertEqual(get_entry(db, "A", key), entries[0])

    def test_pdf_currency_token_is_exact_and_strict(self):
        for raw, amount in (("$0.00", 0), ("$0.01", 1), ("$19.99", 1999),
                            ("$90071992547409.93", 9007199254740993)):
            self.assertIs(type(pdf_money_cents(raw)), int)
            self.assertEqual(pdf_money_cents(raw), amount)
        for raw in ("", "$1O0.00", "$1.0", "1.00", "$01.00", "$0.001", "$-1.00", " $1.00"):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                pdf_money_cents(raw)
        for raw in (None, 0, False, b"$0.00"):
            with self.subTest(raw=raw), self.assertRaises(TypeError):
                pdf_money_cents(raw)
