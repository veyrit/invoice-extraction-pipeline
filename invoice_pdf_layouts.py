"""Extract two explicit, one-page USD invoice layouts from visible PDF text runs."""

from itertools import groupby
import re

from invoice_pdf_reader import PdfReviewError, read_pdf
from invoice_tax import rate_fraction
from pdf_money import pdf_money_cents

_TITLE = "SYNTHETIC INVOICE | USD"
_ITEM = re.compile(r"Item [A-Za-z0-9_-]{1,32}")
_SUMMARY = {"Declared subtotal", "Tax method", "Tax rate", "Declared tax", "Declared grand total"}


def _cells(page):
    # The reader checks fixed 12-point Helvetica. Equal baselines define one row.
    # Close but unequal baselines or potentially overlapping columns are ambiguous.
    ordered = sorted(page, key=lambda run: (-run[1], run[0]))
    rows = []
    previous_y = None
    for y, group in groupby(ordered, key=lambda run: run[1]):
        if previous_y is not None and previous_y - y < 12:
            raise PdfReviewError("PDF_UNSUPPORTED_LAYOUT")
        rows.append([(x, text) for x, _, text in group])
        previous_y = y
    return rows


def _fields(page):
    rows = _cells(page)
    if not rows or len(rows[0]) != 1 or rows[0][0][1] != _TITLE:
        raise PdfReviewError("PDF_UNSUPPORTED_LAYOUT")
    if len(rows) == 1:
        raise PdfReviewError("PDF_INVALID_FIELD")

    header = rows[1]
    if [text for _, text in header] == ["Description", "Amount"]:
        left, right = (x for x, _ in header)
        # Upper bound of one em per glyph in the supported standard Helvetica/ASCII profile.
        for row in rows[1:]:
            if (len(row) != 2 or row[0][0] != left or row[1][0] != right
                    or left + 12 * len(row[0][1]) >= right):
                raise PdfReviewError("PDF_UNSUPPORTED_LAYOUT")
        return [(row[0][1], row[1][1]) for row in rows[2:]]

    if len(header) != 1 or " | " not in header[0][1]:
        raise PdfReviewError("PDF_UNSUPPORTED_LAYOUT")
    anchor = header[0][0]
    fields = []
    for row in rows[1:]:
        if len(row) != 1 or row[0][0] != anchor:
            raise PdfReviewError("PDF_UNSUPPORTED_LAYOUT")
        text = row[0][1]
        if text.count(" | ") != 1:
            raise PdfReviewError("PDF_INVALID_FIELD")
        fields.append(text.split(" | ", 1))
    return fields


def _money(text):
    try:
        return pdf_money_cents(text)
    except (TypeError, ValueError):
        raise PdfReviewError("PDF_INVALID_FIELD") from None


def extract_pdf(raw: bytes) -> dict:
    """Return a complete extraction record. Monetary disagreements go to the shared validator."""
    record, _ = extract_pdf_with_descriptions(raw)
    return record


def extract_pdf_with_descriptions(raw: bytes, *, reject_metadata: bool = False) -> tuple[dict, list[str]]:
    pages = read_pdf(raw, reject_metadata=reject_metadata)
    if len(pages) != 1:
        raise PdfReviewError("PDF_UNSUPPORTED_LAYOUT")
    items = {}  # Maps each unique printed label to its amount, in source order.
    summary = {}
    for label, value in _fields(pages[0]):
        if _ITEM.fullmatch(label):
            if summary or label in items:
                raise PdfReviewError("PDF_INVALID_FIELD")
            items[label] = _money(value)
        elif label in _SUMMARY and label not in summary:
            summary[label] = value
        else:
            raise PdfReviewError("PDF_INVALID_FIELD")
    if not items or summary.keys() != _SUMMARY:
        raise PdfReviewError("PDF_INVALID_FIELD")
    method = summary["Tax method"]
    rate = summary["Tax rate"]
    if (re.fullmatch(r"[A-Z][A-Z0-9_]{0,31}", method) is None or not rate.endswith("%")
            or rate_fraction(rate[:-1]) is None):
        raise PdfReviewError("PDF_INVALID_FIELD")
    record = {"currency": "USD", "line_items_cents": list(items.values()),
            "declared_subtotal_cents": _money(summary["Declared subtotal"]),
            "tax_method_declarations": [method], "tax_rate_percent": rate[:-1],
            "declared_tax_cents": _money(summary["Declared tax"]),
            "declared_grand_total_cents": _money(summary["Declared grand total"])}
    return record, list(items)
