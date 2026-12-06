"""Extract a synthetic USD invoice from text or PDF and check its arithmetic."""

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Protocol

from invoice_money import format_usd
from invoice_errors import DocumentFormatError, PdfReviewError
from invoice_tax import METHODS, compute_tax, rate_fraction

# The grammar represents at most 16 whole-dollar digits and exactly two cents digits.
MONEY = r"\$(0|[1-9][0-9]{0,15})\.([0-9]{2})"
ITEM = re.compile(r"Item [A-Za-z0-9_-]{1,32} \| " + MONEY)
SUBTOTAL = re.compile(r"Declared subtotal \| " + MONEY)
MAX_CENTS = 10**18 - 1


class Extractor(Protocol):
    def extract(self, document: bytes) -> object:
        """Return an untrusted record for independent validation."""
        ...


def _amount(line: str, pattern: re.Pattern[str]) -> int:
    match = pattern.fullmatch(line)
    if match is None:
        raise DocumentFormatError
    dollars, cents = match.groups()
    return int(dollars) * 100 + int(cents)


class LocalMockExtractor:
    """Recognize the supported local text and PDF layouts deterministically."""

    def __init__(self, *, expect_pdf: bool = False):
        self.expect_pdf = expect_pdf

    def extract(self, document: bytes) -> object:
        if self.expect_pdf or document.startswith(b"%PDF"):
            from invoice_pdf_layouts import extract_pdf
            return extract_pdf(document)
        try:
            text = document.decode("utf-8", errors="strict")
        except UnicodeDecodeError as exc:
            raise DocumentFormatError from exc
        lines = text.replace("\r\n", "\n").removesuffix("\n").split("\n")
        if len(lines) < 3 or lines[0] != "SYNTHETIC INVOICE | USD":
            raise DocumentFormatError
        subtotal_index = 1
        while subtotal_index < len(lines) and lines[subtotal_index].startswith("Item "):
            subtotal_index += 1
        if subtotal_index == 1 or subtotal_index == len(lines):
            raise DocumentFormatError
        record = {
            "currency": "USD",
            "line_items_cents": [_amount(line, ITEM) for line in lines[1:subtotal_index]],
            "declared_subtotal_cents": _amount(lines[subtotal_index], SUBTOTAL),
        }
        for line in lines[subtotal_index + 1:]:
            label, separator, value = line.partition(" | ")
            if not separator:
                raise DocumentFormatError
            if label == "Tax method":
                record.setdefault("tax_method_declarations", []).append(value)
                continue
            if label == "Tax rate":
                field = "tax_rate_percent"
                extracted = value[:-1] if value.endswith("%") else None
            elif label in ("Declared tax", "Declared grand total"):
                field = "declared_tax_cents" if label == "Declared tax" else "declared_grand_total_cents"
                try:
                    extracted = _amount(value, re.compile(MONEY))
                except DocumentFormatError:
                    extracted = None
            else:
                raise DocumentFormatError
            # Duplicate single-valued fields are invalid, even when values agree.
            record[field] = extracted if field not in record else None
        return record


def _valid_cents(value: object) -> bool:
    return type(value) is int and 0 <= value <= MAX_CENTS


def _review(code: str, reason: str) -> dict:
    return {"route": "human_review", "reason_code": code, "reason": reason}


def validate_subtotal(record: object) -> dict:
    fields = {"currency", "line_items_cents", "declared_subtotal_cents"}
    invalid = _review("INVALID_EXTRACTION", "Extraction does not match the USD invoice schema.")
    if type(record) is not dict or record.keys() != fields:
        return invalid
    items = record["line_items_cents"]
    declared = record["declared_subtotal_cents"]
    if (type(record["currency"]) is not str or record["currency"] != "USD"
            or type(items) is not list or not items or not _valid_cents(declared)
            or not all(_valid_cents(amount) for amount in items)):
        return invalid
    computed = sum(items)
    computed_usd, declared_usd = format_usd(computed), format_usd(declared)
    if computed != declared:
        result = _review("SUBTOTAL_MISMATCH",
                         f"Line items sum to {computed_usd}, but the invoice declares {declared_usd}.")
    else:
        result = {"route": "subtotal_check_passed", "reason_code": "SUBTOTAL_MATCH",
                  "reason": "Line items sum to the declared subtotal."}
    return {
        **result, "currency": "USD",
        "line_items_sum_cents": computed, "declared_subtotal_cents": declared,
        "line_items_sum_usd": computed_usd, "declared_subtotal_usd": declared_usd,
    }


def _unsupported() -> dict:
    return _review("UNSUPPORTED_DOCUMENT",
                   "The mock could not extract a complete, unambiguous synthetic USD invoice.")


def _pdf_review(error: PdfReviewError) -> dict:
    return _review(error.code, str(error))


def process_subtotal_only(document: bytes, extractor: Extractor) -> dict:
    """Run only the original Step 1 subtotal contract on its three-field record."""
    try:
        record = extractor.extract(document)
    except PdfReviewError as error:
        return _pdf_review(error)
    except DocumentFormatError:
        return _unsupported()
    return validate_subtotal(record)


def _diagnostic(code: str, reason: str) -> dict:
    return {"code": code, "reason": reason}


def _record_amount(evidence: dict, field: str, cents: int) -> None:
    evidence[field + "_cents"] = cents
    evidence[field + "_usd"] = format_usd(cents)


def _method(record: dict, diagnostics: list) -> str | None:
    values = record.get("tax_method_declarations", [])
    if type(values) is not list or not all(type(value) is str for value in values):
        diagnostics.append(_diagnostic("INVALID_EXTRACTION", "Tax method declarations must be a list of strings."))
    elif not values or (len(values) == 1 and not values[0].strip()):
        diagnostics.append(_diagnostic("TAX_METHOD_MISSING", "The invoice declares no tax method."))
    elif len(values) > 1:
        diagnostics.append(_diagnostic("TAX_METHOD_AMBIGUOUS", "The invoice declares more than one tax method."))
    elif values[0] not in METHODS:
        diagnostics.append(_diagnostic("TAX_METHOD_UNSUPPORTED", "The declared tax method is unsupported."))
    else:
        return values[0]
    return None


def _declared(record: dict, field: str, label: str, diagnostics: list, evidence: dict) -> int | None:
    key = field + "_cents"
    if key not in record:
        diagnostics.append(_diagnostic(field.upper() + "_MISSING", f"The invoice is missing its {label}."))
    elif not _valid_cents(record[key]):
        diagnostics.append(_diagnostic(field.upper() + "_INVALID", f"The {label} is invalid or ambiguous."))
    else:
        _record_amount(evidence, field, record[key])
        return record[key]
    return None


def _compare(computed: int, declared: int, code: str, basis: str, field: str,
             diagnostics: list) -> None:
    if computed != declared:
        diagnostics.append(_diagnostic(
            code, f"{basis} is {format_usd(computed)}, but the declared {field} is {format_usd(declared)}."
        ))


def _invalid_full(result: dict) -> dict:
    return {**result, "diagnostics": [_diagnostic(result["reason_code"], result["reason"])]}


def validate_invoice(record: object) -> dict:
    base = {"currency", "line_items_cents", "declared_subtotal_cents"}
    tax = {"tax_method_declarations", "tax_rate_percent", "declared_tax_cents", "declared_grand_total_cents"}
    if type(record) is not dict or record.keys() - (base | tax):
        return _invalid_full(_review("INVALID_EXTRACTION", "Extraction does not match the USD invoice schema."))
    subtotal = validate_subtotal({key: record[key] for key in base if key in record})
    if "line_items_sum_cents" not in subtotal:
        return _invalid_full(subtotal)
    diagnostics = []
    if subtotal["route"] == "human_review":
        diagnostics.append(_diagnostic(subtotal["reason_code"], subtotal["reason"]))
    evidence = {k: v for k, v in subtotal.items() if k not in ("route", "reason_code", "reason")}
    method = _method(record, diagnostics)
    if method is not None:
        evidence["tax_method"] = method
    rate = rate_fraction(record.get("tax_rate_percent"))
    if "tax_rate_percent" not in record:
        diagnostics.append(_diagnostic("TAX_RATE_MISSING", "The invoice declares no tax rate."))
    elif rate is None:
        diagnostics.append(_diagnostic("TAX_RATE_INVALID", "The tax rate is invalid or ambiguous."))
    else:
        evidence["tax_rate_percent"] = record["tax_rate_percent"]

    declared_tax = _declared(record, "declared_tax", "declared tax", diagnostics, evidence)
    grand = _declared(record, "declared_grand_total", "declared grand total", diagnostics, evidence)
    computed_grand = None
    if method is not None and rate is not None:
        tax_cents = compute_tax(record["line_items_cents"], method, rate)
        _record_amount(evidence, "computed_tax", tax_cents)
        computed_grand = subtotal["line_items_sum_cents"] + tax_cents
        _record_amount(evidence, "computed_grand_total", computed_grand)
        if declared_tax is not None:
            _compare(tax_cents, declared_tax, "TAX_MISMATCH", "Computed tax", "tax", diagnostics)
    if declared_tax is not None:
        component_sum = record["declared_subtotal_cents"] + declared_tax
        _record_amount(evidence, "declared_subtotal_plus_tax", component_sum)
        if grand is not None:
            _compare(component_sum, grand, "GRAND_TOTAL_COMPONENT_MISMATCH",
                     "Declared subtotal plus declared tax", "grand total", diagnostics)
    if computed_grand is not None and grand is not None:
        _compare(computed_grand, grand, "GRAND_TOTAL_MISMATCH",
                 "Line-item sum plus computed tax", "grand total", diagnostics)
    if diagnostics:
        result = _review(diagnostics[0]["code"], diagnostics[0]["reason"])
    else:
        result = {"route": "arithmetic_checks_passed", "reason_code": "INVOICE_ARITHMETIC_MATCH",
                  "reason": "The subtotal, tax and grand total satisfy the declared arithmetic rules."}
    return {**evidence, **result, "diagnostics": diagnostics}


def process_invoice(document: bytes, extractor: Extractor) -> dict:
    try:
        record = extractor.extract(document)
    except PdfReviewError as error:
        return _invalid_full(_pdf_review(error))
    except DocumentFormatError:
        return _invalid_full(_unsupported())
    return validate_invoice(record)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("invoice", type=Path)
    parser.add_argument("--queue", metavar="PATH", help="persist human-review results in this SQLite file")
    parser.add_argument("--source-document-id", metavar="ID", help="explicit source identifier for --queue")
    args = parser.parse_args()
    if (args.queue is None) != (args.source_document_id is None):
        parser.error("--queue and --source-document-id must be supplied together")
    if args.queue is not None:
        from review_queue import QueueError, check_destination, enqueue_review, validate_source_document_id
        try:
            validate_source_document_id(args.source_document_id)
        except QueueError as exc:
            parser.error(str(exc))
    try:
        document = args.invoice.read_bytes()
    except OSError as exc:
        print(f"Cannot read invoice: {exc}", file=sys.stderr)
        return 2
    result = process_invoice(document, LocalMockExtractor(expect_pdf=args.invoice.suffix.lower() == ".pdf"))
    if args.queue is not None and result["route"] == "human_review":
        try:
            check_destination(args.queue, args.invoice)
            receipt = enqueue_review(args.queue, args.source_document_id, document, result)
        except (QueueError, OSError) as exc:
            print(f"Cannot persist review: {exc}", file=sys.stderr)
            return 3
        result = {**result, "queue": receipt}
    print(json.dumps(result, sort_keys=True, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
