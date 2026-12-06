"""Prove named tests detect faults in disposable copies of the arithmetic, review-queue and extraction slices, plus release verification."""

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
    "review_queue.py", "document_identity.py", "tests/test_review_queue.py",
    "invoice_replay.py", "tests/test_invoice_replay.py",
    "invoice_batch.py", "tests/test_dispositions.py", "tests/test_batch_manifest.py",
    "tests/fixtures/synthetic/replay/match.json", "tests/fixtures/synthetic/replay/invented_amounts.json",
    "invoice_errors.py", "invoice_pdf_reader.py", "invoice_pdf_layouts.py", "pdf_money.py", "tests/test_pdf_invoice.py",
    "tests/pdf_fixtures.py", "tests/fixtures/synthetic/invoice_labeled.pdf", "tests/fixtures/synthetic/invoice_table.pdf",
    "tests/test_invoice_tax.py", "tests/fixtures/synthetic/tax_subtotal_half_up.txt",
    "tests/fixtures/synthetic/tax_per_line_half_up.txt",
    "tests/test_invoice_pipeline.py", "tests/fixtures/synthetic/subtotal_mismatch.txt",
)
RELEASE_FILES = (
    "pyproject.toml", "LICENSE", "README.md", "scripts/build_wheel.py", "tests/test_wheel.py",
    "docs/architecture.svg", "scripts/render_architecture.py", "tests/test_release_controls.py",
    "scripts/benchmark.py", "tests/test_benchmark.py", "tests/fixtures/synthetic/tax_requires_correction.txt",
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

QUEUE = "tests.test_review_queue.ReviewQueueTests."
RETRY_LOOKUP = ('prior = conn.execute(\n            "SELECT routing_json FROM review_entries '
                'WHERE source_document_id=? AND content_hash=?", key,')
EVENT_LOOKUP = "SELECT sequence,kind,note FROM review_events WHERE source_document_id=? AND content_hash=?"
CONFLICT = 'raise QueueError("different routing evidence already exists for this source ID and content hash")'
QUEUE_FAULTS = (
    ("review_queue.py", "hash-normalized-line-endings",
     "digest = content_sha256(document)",
     'digest = content_sha256(document.replace(b"\\r\\n", b"\\n"))', QUEUE + "test_modified_bytes_preserve_all_versions"),
    ("review_queue.py", "ignore-source-id-on-retry",
     RETRY_LOOKUP, RETRY_LOOKUP.replace("source_document_id=?", "? IS NOT NULL"),
     QUEUE + "test_distinct_ids_share_only_the_raw_hash"),
    ("review_queue.py", "ignore-content-hash-on-retry",
     RETRY_LOOKUP, RETRY_LOOKUP.replace("content_hash=?", "? IS NOT NULL"),
     QUEUE + "test_modified_bytes_preserve_all_versions"),
    ("review_queue.py", "lose-annotations-on-retry", CONFLICT,
     CONFLICT + '\n        else:\n            conn.execute("DELETE FROM review_events '
     'WHERE source_document_id=? AND content_hash=? AND sequence>1", key)',
     QUEUE + "test_retry_preserves_original_rows_and_notes"),
    ("review_queue.py", "mix-histories-across-source-ids", EVENT_LOOKUP,
     EVENT_LOOKUP.replace("source_document_id=?", "? IS NOT NULL"),
     QUEUE + "test_distinct_ids_share_only_the_raw_hash"),
    ("review_queue.py", "mix-histories-across-versions", EVENT_LOOKUP,
     EVENT_LOOKUP.replace("content_hash=?", "? IS NOT NULL"),
     QUEUE + "test_modified_bytes_preserve_all_versions"),
    ("review_queue.py", "ignore-conflicting-retry-evidence",
     "elif prior[0] != data:", "elif not data:", QUEUE + "test_same_key_conflict_is_atomic"),
    ("review_queue.py", "commit-entry-before-initial-event",
     '_add_event(conn, *key, 1, "queued", None)',
     'conn.commit()\n            conn.execute("BEGIN IMMEDIATE")\n            _add_event(conn, *key, 1, "queued", None)',
     QUEUE + "test_atomic_initial_event_and_retry"),
    ("review_queue.py", "skip-hot-journal-recovery",
     'if exc.sqlite_errorcode != sqlite3.SQLITE_READONLY_ROLLBACK:\n            raise', 'raise',
     QUEUE + "test_replay_recovers_real_hot_rollback_journal"),
    ("invoice_pipeline.py", "send-passing-invoice-to-queue",
     'if args.queue is not None and result["route"] == "human_review":', 'if args.queue is not None:',
     QUEUE + "test_only_human_review_enters_queue"),
)


PDF = "tests.test_pdf_invoice.PDFInvoiceTests."
PDF_FAULTS = (
    ("invoice_pdf_layouts.py", "ignore-label-column", "if len(row) != 1 or row[0][0] != anchor:",
     "if len(row) != 1:", PDF + "test_layout_geometry_and_nontrivial_line_values"),
    ("invoice_pdf_layouts.py", "ignore-value-column", "or row[1][0] != right", "",
     PDF + "test_layout_geometry_and_nontrivial_line_values"),
    ("invoice_pdf_layouts.py", "guess-unreadable-money", "return pdf_money_cents(text)",
     'return pdf_money_cents(text.replace("O", "0"))', PDF + "test_recognized_but_degraded_fields_never_become_zero"),
    ("invoice_pdf_layouts.py", "float-pdf-money", "return pdf_money_cents(text)",
     "return round(float(text[1:]) * 100)", PDF + "test_recognized_but_degraded_fields_never_become_zero"),
    ("invoice_pdf_layouts.py", "overwrite-duplicate-pdf-field", "elif label in _SUMMARY and label not in summary:",
     "elif label in _SUMMARY:", PDF + "test_recognized_but_degraded_fields_never_become_zero"),
    ("invoice_pdf_layouts.py", "drop-extra-invoice-page", "if len(pages) != 1:", "if not pages:",
     PDF + "test_unsupported_layouts_never_guess_fields"),
    ("invoice_pdf_reader.py", "skip-declared-encryption-check", 'if "/Encrypt" in fields:', "if False:",
     PDF + "test_reader_failures_are_explicit_on_real_pdf_bytes"),
    ("invoice_pdf_reader.py", "skip-image-resource-check",
     'if any(_ref_dict(ref).get("/Subtype") == "/Image" for ref in xobjects.values()):', "if False:",
     PDF + "test_reader_failures_are_explicit_on_real_pdf_bytes"),
    ("invoice_pdf_reader.py", "accept-empty-page-runs", "if any(not runs for runs in result):", "if False:",
     PDF + "test_reader_failures_are_explicit_on_real_pdf_bytes"),
    ("invoice_pdf_reader.py", "skip-cross-reference-validation", "_classic_xref(raw)\n", "pass\n",
     PDF + "test_reader_failures_are_explicit_on_real_pdf_bytes"),
    ("invoice_pdf_reader.py", "accept-trailing-compressed-data",
     "decoder.eof and not decoder.unused_data and not decoder.unconsumed_tail",
     "decoder.eof and not decoder.unconsumed_tail",
     PDF + "test_flate_decoding_preserves_text_and_rejects_bad_streams"),
    ("invoice_pdf_reader.py", "allow-decoded-page-over-limit",
     "limit = MAX_PAGE_BYTES - used", "limit = MAX_PAGE_BYTES + 1 - used",
     PDF + "test_flate_decoding_preserves_text_and_rejects_bad_streams"),
    ("invoice_pipeline.py", "require-extension-despite-valid-pdf-magic",
     'if self.expect_pdf or document.startswith(b"%PDF"):', 'if self.expect_pdf:',
     PDF + "test_real_fixtures_share_an_independent_contract"),
    ("invoice_pipeline.py", "ignore-pdf-extension-on-damaged-file",
     'LocalMockExtractor(expect_pdf=args.invoice.suffix.lower() == ".pdf")', "LocalMockExtractor()",
     PDF + "test_reader_failures_are_explicit_on_real_pdf_bytes"),
    ("invoice_pipeline.py", "hash-pdf-routing-instead-of-bytes",
     "enqueue_review(args.queue, args.source_document_id, document, result)",
     'enqueue_review(args.queue, args.source_document_id, json.dumps(result).encode() '
     'if document.startswith(b"%PDF") else document, result)',
     PDF + "test_raw_pdf_version_identity_and_independent_histories"),
)




REPLAY = "tests.test_invoice_replay.ReplayTests."
REPLAY_FAULTS = (
    ("invoice_replay.py", "replay-last-key-wins",
     'if key in result:', 'if False:',
     REPLAY + "test_raw_parser_duplicates_and_non_json_numbers"),
    ("invoice_replay.py", "replay-coerce-float",
     'parse_float=_reject_numeric', 'parse_float=lambda token: int(float(token))',
     REPLAY + "test_raw_parser_duplicates_and_non_json_numbers"),
    ("invoice_replay.py", "replay-admit-nonfinite",
     'parse_constant=_reject_numeric', 'parse_constant=lambda token: 10',
     REPLAY + "test_raw_parser_duplicates_and_non_json_numbers"),
    ("invoice_replay.py", "replay-loose-object-fields",
     'value.keys() != FIELDS', 'not FIELDS <= value.keys()',
     REPLAY + "test_exact_types_fields_and_bounds"),
    ("invoice_replay.py", "replay-allow-boolean-cents",
     'not all(valid_cents(value[key]) for key in MONEY_FIELDS)', 'not all(valid_cents(int(value[key])) if type(value[key]) is bool else valid_cents(value[key]) for key in MONEY_FIELDS)',
     REPLAY + "test_exact_types_fields_and_bounds"),
    ("invoice_replay.py", "replay-admit-free-form-labels",
     ' or DESCRIPTION.fullmatch(name) is None', '',
     REPLAY + "test_instruction_text_cannot_become_control_or_amounts"),
    ("invoice_replay.py", "replay-admit-ungrounded-fields",
     'if candidate != expected:', 'if False:',
     REPLAY + "test_comparison_includes_every_amount_order_and_raw_source_identity"),
    ("invoice_replay.py", "replay-trust-provider-hash",
     '"metadata": {"source_sha256": content_sha256(document)}', '"metadata": candidate["metadata"]',
     REPLAY + "test_comparison_includes_every_amount_order_and_raw_source_identity"),
    ("invoice_replay.py", "replay-accept-deep-json",
     'if depth > MAX_DEPTH:', 'if depth > MAX_DEPTH + 1:',
     REPLAY + "test_nesting_limit_counts_structure_only"),
    ("invoice_replay.py", "replay-oversize-payload",
     'len(payload) > MAX_PAYLOAD', 'len(payload) > MAX_PAYLOAD + 1',
     REPLAY + "test_exact_packet_limit_and_one_byte_over"),
    ("invoice_replay.py", "replay-missing-line-limit",
     'not 1 <= len(items) <= MAX_ITEMS', 'not 1 <= len(items)',
     REPLAY + "test_line_limit_checks_a_complete_source"),
    ("invoice_replay.py", "replay-lookup-nonstring-tax-method",
     'type(value["tax_method"]) is not str or ', '',
     REPLAY + "test_candidate_tax_method_type_and_membership"),
    ("invoice_replay.py", "replay-admit-unknown-tax-method",
     ' or value["tax_method"] not in METHODS', '',
     REPLAY + "test_candidate_tax_method_type_and_membership"),
    ("invoice_replay.py", "replay-use-first-tax-declaration",
     'len(record["tax_method_declarations"]) != 1', 'len(record["tax_method_declarations"]) == 0',
     REPLAY + "test_source_requires_exactly_one_supported_tax_method"),
    ("invoice_replay.py", "replay-truncate-grounded-lines",
     'zip(names, record["line_items_cents"], strict=True)',
     'zip(names[:MAX_ITEMS], record["line_items_cents"][:MAX_ITEMS], strict=True)',
     REPLAY + "test_line_limit_checks_a_complete_source"),
    ("invoice_replay.py", "replay-allow-33-character-integer",
     'if len(token) > 32:', 'if len(token) > 33:',
     REPLAY + "test_integer_tokens_at_wire_length_boundary"),
    ("invoice_replay.py", "replay-reject-32-character-integer",
     'if len(token) > 32:', 'if len(token) >= 32:',
     REPLAY + "test_integer_tokens_at_wire_length_boundary"),
)


DISPOSITION = "tests.test_dispositions.DispositionTests."
BATCH = "tests.test_batch_manifest.BatchManifestTests."
SIX_FAULTS = (
    ("review_queue.py", "disposition-strip-reason",
     '_text(reason, "reviewer reason")', '_text(reason, "reviewer reason")\n    reason = reason.strip()',
     DISPOSITION + "test_terminal_policy_and_exact_retry"),
    ("review_queue.py", "disposition-ignore-retry-reason",
     'elif (kind, text) != (disposition, reason):', 'elif kind != disposition:',
     DISPOSITION + "test_terminal_policy_and_exact_retry"),
    ("review_queue.py", "disposition-ignore-retry-kind",
     'elif (kind, text) != (disposition, reason):', 'elif text != reason:',
     DISPOSITION + "test_terminal_policy_and_exact_retry"),
    ("review_queue.py", "disposition-forget-terminal-on-ingestion",
     CONFLICT,
     CONFLICT + '\n        else:\n            conn.execute("DELETE FROM review_events WHERE '
     'source_document_id=? AND content_hash=? AND kind NOT IN (\'queued\',\'note\')", key)',
     DISPOSITION + "test_correction_lifecycle_cli"),
    ("review_queue.py", "disposition-migration-drop-notes",
     'sequence,kind,note FROM legacy_review_events"', "sequence,kind,note FROM legacy_review_events WHERE kind='queued'\"",
     DISPOSITION + "test_legacy_read_and_transactional_upgrade"),
    ("review_queue.py", "disposition-list-crosses-version-boundary",
     'AND v.content_hash=e.content_hash ORDER BY v.sequence DESC LIMIT 1)',
     'ORDER BY v.sequence DESC LIMIT 1)',
     DISPOSITION + "test_composite_key_isolation_and_list_order"),
    ("review_queue.py", "disposition-allow-notes-after-closure",
     'AND kind IN {_TERMINAL_SQL}); ', 'AND kind IN {_TERMINAL_SQL} AND 0); ',
     DISPOSITION + "test_terminal_policy_and_exact_retry"),
    ("review_queue.py", "disposition-permit-raw-accepted-event",
     '_TERMINAL_SQL = "(\'correction_requested\',\'rejected\')"', '_TERMINAL_SQL = "(\'correction_requested\',\'rejected\',\'accepted\')"',
     DISPOSITION + "test_storage_enforces_immutable_history"),
    ("review_queue.py", "disposition-permit-raw-blank-reason",
     'length(trim(note,{_WHITESPACE})) > 0', 'length(note) > 0',
     DISPOSITION + "test_storage_enforces_immutable_history"),
    ("review_queue.py", "disposition-permit-routing-rewrite",
     'BEFORE UPDATE ON review_entries', 'BEFORE UPDATE OF content_hash ON review_entries',
     DISPOSITION + "test_storage_enforces_immutable_history"),
    ("invoice_batch.py", "batch-ignore-version-order",
     'rows.sort(key=lambda row: (row["source_document_id"], row["content_hash"]))',
     'rows.sort(key=lambda row: row["source_document_id"])',
     BATCH + "test_manifest_hashes_order_and_reproducibility"),
    ("invoice_batch.py", "batch-hash-only-source-digests",
     'hashlib.sha256(_canonical(body)).hexdigest()',
     'hashlib.sha256(_canonical([row["content_hash"] for row in rows])).hexdigest()',
     BATCH + "test_manifest_hashes_order_and_reproducibility"),
    ("invoice_batch.py", "batch-use-invoice-hash-for-replay",
     '"sha256": payload_hash', '"sha256": content_hash',
     BATCH + "test_manifest_hashes_order_and_reproducibility"),
    ("invoice_batch.py", "batch-hash-prefix-only",
     'hasher.update(block)', 'pass',
     BATCH + "test_oversized_replay_uses_complete_input_hashes"),
    ("invoice_batch.py", "batch-admit-duplicate-source-version",
     'if key in keys:', 'if False:',
     BATCH + "test_input_identity_and_destination_collisions"),
    ("invoice_batch.py", "batch-trust-existing-manifest",
     'if stream.read(len(encoded) + 1) != encoded:', 'if False:',
     BATCH + "test_input_identity_and_destination_collisions"),
    ("invoice_batch.py", "batch-admit-unbound-sidecar-manifest",
     'if manifest.name.endswith(SIDECARS):', 'if queue_path is not None and manifest.name.endswith(SIDECARS):',
     BATCH + "test_input_identity_and_destination_collisions"),
    ("invoice_batch.py", "batch-commit-each-review-separately",
     '_enqueue_batch(queue_path, reviews)',
     'for review in reviews:\n                    _enqueue_batch(queue_path, [review])',
     BATCH + "test_batch_conflict_rolls_back_new_review_entries"),
)


WHEEL = "tests.test_wheel.WheelTests."
RELEASE_FAULTS = (
    ("scripts/build_wheel.py", "wheel-record-hashes-filenames", "hashlib.sha256(data).digest()",
     "hashlib.sha256(name.encode()).digest()", WHEEL + "test_record_covers_exact_sources"),
    ("scripts/build_wheel.py", "wheel-leaks-checkout-mtime",
     "ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))",
     'ZipInfo.from_file(root / "pyproject.toml", arcname=name)',
     WHEEL + "test_reproducible_across_roots_mtimes_and_modes"),
    ("scripts/benchmark.py", "benchmark-drops-workload-file-hashes",
     'workload = {"job_sha256": sha256(job_bytes).hexdigest(), "files": files}',
     'workload = {"job_sha256": sha256(job_bytes).hexdigest()}',
     "tests.test_benchmark.BenchmarkTests.test_workload_fingerprint"),
    ("scripts/benchmark.py", "benchmark-ignores-wrong-routing-reason",
     '(routing["route"], routing["reason_code"]) == (route, reason)', 'routing["route"] == route',
     "tests.test_benchmark.BenchmarkTests.test_manifest_requires_expected_routing"),
    ("scripts/render_architecture.py", "diagram-accepts-stale-bytes",
     "if existing != rendered:", "if False:",
     "tests.test_release_controls.ArchitectureTests.test_generated_svg_is_reproducible_and_check_is_read_only"),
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
                               check=True, timeout=75)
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
        for relative in (*FILES, *RELEASE_FILES):
            target = directory / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / relative, target)
        edits = [("invoice_pipeline.py", *spec) for spec in FAULTS]
        edits.extend((*TAX_FAULTS, *QUEUE_FAULTS, *PDF_FAULTS, *REPLAY_FAULTS, *SIX_FAULTS, *RELEASE_FAULTS))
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
    count = len(edits) + len(ROUNDING_FAULTS) + 1
    print(f"PASS {count} mutations; clean and restored controls passed")


if __name__ == "__main__":
    if len(sys.argv) == 4 and sys.argv[1] == "--probe":
        probe(Path(sys.argv[2]), sys.argv[3])
    elif len(sys.argv) == 1:
        main()
    else:
        raise SystemExit("Usage: verify_mutations.py")
