"""Strict wire format and independent source grounding for offline extraction replays."""

import json
import re

from document_identity import content_sha256
from invoice_errors import DocumentFormatError
from invoice_tax import METHODS, rate_fraction

MAX_PAYLOAD = 65_536
MAX_SOURCE = 1_048_576
MAX_DEPTH = 16
MAX_ITEMS = 128
DESCRIPTION = re.compile(r"Item [A-Z][0-9]{0,3}")
SHA256 = re.compile(r"[0-9a-f]{64}")
MONEY_FIELDS = ("declared_subtotal_cents", "declared_tax_cents", "declared_grand_total_cents")
FIELDS = {"currency", "line_items", "tax_rate_percent", "tax_method", "metadata", *MONEY_FIELDS}
EXTRACTED_FIELDS = {"currency", "line_items_cents", "tax_rate_percent", "tax_method_declarations", *MONEY_FIELDS}
REASONS = {
    "REPLAY_JSON_INVALID": "The candidate is outside the supported strict JSON encoding.",
    "REPLAY_SCHEMA_INVALID": "The candidate does not match the closed invoice replay schema.",
    "REPLAY_SOURCE_UNSUPPORTED": "The source does not supply complete evidence in the supported replay profile.",
    "REPLAY_UNGROUNDED": "Candidate values do not match the independent source evidence.",
}


class ReplayError(ValueError):
    def __init__(self, code):
        self.code = code
        super().__init__(REASONS[code])


def _pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate key")
        result[key] = value
    return result


def _reject_numeric(token):
    raise ValueError("unsupported numeric token")


def _integer(token):
    # The wire profile needs at most 18 digits for cents. A small lexical guard
    # also bounds conversion cost when CPython's process-wide int limit is disabled.
    if len(token) > 32:
        raise ValueError("integer digit limit")
    return int(token)


def _check_depth(text):
    # Only structural characters outside JSON strings change depth. The decoder checks syntax.
    depth = 0
    in_string = escaped = False
    for char in text:
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
        elif char == '"':
            in_string = True
        elif char in "[{":
            depth += 1
            if depth > MAX_DEPTH:
                raise ValueError("nesting limit")
        elif char in "]}":
            depth -= 1


def _parse(payload):
    if type(payload) is not bytes or len(payload) > MAX_PAYLOAD:
        raise ReplayError("REPLAY_JSON_INVALID")
    try:
        text = payload.decode("utf-8", errors="strict")
        _check_depth(text)
        return json.loads(text, object_pairs_hook=_pairs, parse_float=_reject_numeric,
                          parse_constant=_reject_numeric, parse_int=_integer)
    except (ValueError, RecursionError):
        raise ReplayError("REPLAY_JSON_INVALID") from None


def _schema(value, valid_cents):
    if type(value) is not dict or value.keys() != FIELDS:
        return False
    metadata = value["metadata"]
    if (type(metadata) is not dict or metadata.keys() != {"source_sha256"}
            or type(metadata["source_sha256"]) is not str
            or SHA256.fullmatch(metadata["source_sha256"]) is None):
        return False
    items = value["line_items"]
    if (value["currency"] != "USD"
            or type(value["tax_method"]) is not str or value["tax_method"] not in METHODS
            or rate_fraction(value["tax_rate_percent"]) is None
            or not all(valid_cents(value[key]) for key in MONEY_FIELDS)
            or type(items) is not list or not 1 <= len(items) <= MAX_ITEMS):
        return False
    names = set()
    for item in items:
        if type(item) is not dict or item.keys() != {"description", "amount_cents"}:
            return False
        name = item["description"]
        if (type(name) is not str or DESCRIPTION.fullmatch(name) is None or name in names
                or not valid_cents(item["amount_cents"])):
            return False
        names.add(name)
    return True


def grounded_record(document, payload, extractor, valid_cents):
    """Admit a proposal only after every typed field matches independent source extraction."""
    if type(document) is not bytes or len(document) > MAX_SOURCE:
        raise ReplayError("REPLAY_SOURCE_UNSUPPORTED")
    candidate = _parse(payload)
    if not _schema(candidate, valid_cents):
        raise ReplayError("REPLAY_SCHEMA_INVALID")
    try:
        record, names = extractor.extract_with_descriptions(document, reject_metadata=True)
    except DocumentFormatError:
        raise ReplayError("REPLAY_SOURCE_UNSUPPORTED") from None
    if (record.keys() != EXTRACTED_FIELDS or len(record["tax_method_declarations"]) != 1
            or len(names) != len(record["line_items_cents"])):
        raise ReplayError("REPLAY_SOURCE_UNSUPPORTED")
    expected = {
        "currency": record["currency"],
        "line_items": [{"description": name, "amount_cents": amount}
                       for name, amount in zip(names, record["line_items_cents"], strict=True)],
        "tax_method": record["tax_method_declarations"][0],
        "tax_rate_percent": record["tax_rate_percent"],
        "metadata": {"source_sha256": content_sha256(document)},
        **{key: record[key] for key in MONEY_FIELDS},
    }
    if not _schema(expected, valid_cents):
        raise ReplayError("REPLAY_SOURCE_UNSUPPORTED")
    if candidate != expected:
        raise ReplayError("REPLAY_UNGROUNDED")
    return record
