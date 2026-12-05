"""Step 1. Extract a synthetic invoice locally and validate its USD subtotal."""

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Protocol

from invoice_money import format_usd

# The grammar represents at most 16 whole-dollar digits and exactly two cents digits.
MONEY = r"\$(0|[1-9][0-9]{0,15})\.([0-9]{2})"
ITEM = re.compile(r"Item [A-Za-z0-9_-]{1,32} \| " + MONEY)
SUBTOTAL = re.compile(r"Declared subtotal \| " + MONEY)
MAX_CENTS = 10**18 - 1


class DocumentFormatError(ValueError):
    """The mock cannot unambiguously extract the document."""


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
    """Recognize one explicit synthetic text layout. Never call a provider."""

    def extract(self, document: bytes) -> object:
        try:
            text = document.decode("utf-8", errors="strict")
        except UnicodeDecodeError as exc:
            raise DocumentFormatError from exc
        lines = text.replace("\r\n", "\n").removesuffix("\n").split("\n")
        if len(lines) < 3 or lines[0] != "SYNTHETIC INVOICE | USD":
            raise DocumentFormatError
        return {
            "currency": "USD",
            "line_items_cents": [_amount(line, ITEM) for line in lines[1:-1]],
            "declared_subtotal_cents": _amount(lines[-1], SUBTOTAL),
        }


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


def process_invoice(document: bytes, extractor: Extractor) -> dict:
    try:
        record = extractor.extract(document)
    except DocumentFormatError:
        return _review("UNSUPPORTED_DOCUMENT",
                       "The mock could not extract a complete, unambiguous synthetic USD invoice.")
    return validate_subtotal(record)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("invoice", type=Path)
    args = parser.parse_args()
    try:
        document = args.invoice.read_bytes()
    except OSError as exc:
        print(f"Cannot read invoice: {exc}", file=sys.stderr)
        return 2
    result = process_invoice(document, LocalMockExtractor())
    print(json.dumps(result, sort_keys=True, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
