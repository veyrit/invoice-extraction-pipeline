"""Read visible text positions from the supported classic-xref PDF text profile."""

import re
import zlib
from io import BytesIO

from invoice_errors import PdfReviewError
from pypdf import PdfReader
from pypdf.generic import (
    ArrayObject, DictionaryObject, FloatObject, IndirectObject, NameObject, NumberObject,
    StreamObject, TextStringObject, read_object,
)

MALFORMED = "PDF_MALFORMED"
UNSUPPORTED = "PDF_UNSUPPORTED_FEATURE"
MAX_BYTES, MAX_OBJECTS, MAX_PAGES, MAX_RUNS = 1_048_576, 256, 16, 2048
MAX_PAGE_BYTES = 131_072
WS = b"\x00\t\n\x0c\r "
_END = re.compile(rb"(?m)^startxref[ \t]*[\r\n]+([0-9]{1,10})[ \t]*[\r\n]+%%EOF[\r\n\t ]*\Z")
_XREF = re.compile(rb"([0-9]{10}) ([0-9]{5}) ([nf])[ ]?(?:\r\n|\n|\r)")
_STREAM = re.compile(rb">>[\t \r\n]*stream(?:\r\n|\n)")
_NUMBER = re.compile(rb"[+\-]?(?:[0-9]{1,8}(?:\.[0-9]{0,8})?|\.[0-9]{1,8})\Z")


def _require(condition, code=MALFORMED):
    if not condition:
        raise PdfReviewError(code)


class _References:
    # Bind references while pypdf parses an isolated dictionary. Never resolve them here.
    strict = True


def _object(data: bytes):
    stream = BytesIO(data)
    if data.startswith(b"<<"):
        _require(data.endswith(b">>"))
    value = read_object(stream, _References())
    _require(not stream.read().strip(WS))
    return value


def _references(value, count):
    # A classic table lists every supported object. Do not let a damaged reference
    # trigger a library search for an apparent object inside unrelated bytes.
    if isinstance(value, IndirectObject):
        _require(value.generation == 0 and 0 < value.idnum < count)
    elif isinstance(value, DictionaryObject):
        for key, child in value.items():
            if key in ("/Type", "/Subtype", "/BaseFont", "/PageMode"):
                _require(isinstance(child, NameObject))
            _references(child, count)
    elif isinstance(value, ArrayObject):
        for child in value:
            _references(child, count)


def _classic_xref(raw: bytes) -> None:
    """Check every offset, object boundary and declared stream length before decoding."""
    header = re.match(rb"%PDF-([0-9])\.([0-9])(?:\r\n|\r|\n)", raw)
    _require(header is not None)
    _require(header[1] == b"1" and header[2] <= b"7", UNSUPPORTED)
    end = _END.search(raw)
    _require(end is not None)
    start = int(end[1])
    _require(start < end.start())
    table = raw[start:end.start()]
    if not table.startswith(b"xref"):
        # Cross-reference streams require a different profile; a damaged pointer is malformed.
        if re.match(rb"\d+ 0 obj\b", table) and re.search(rb"/Type\s*/XRef\b", table[:256]):
            raise PdfReviewError(UNSUPPORTED)
        raise PdfReviewError(MALFORMED)
    header = re.match(rb"xref[ \t]*(?:\r\n|\r|\n)0[ \t]+([0-9]{1,8})[ \t]*(?:\r\n|\r|\n)", table)
    _require(header is not None)
    count = int(header[1])
    _require(count > 1)
    _require(count <= MAX_OBJECTS + 1, UNSUPPORTED)
    pos, offsets = header.end(), {}
    for number in range(count):
        entry = _XREF.match(table, pos)
        _require(entry is not None)
        pos = entry.end()
        offset, generation, used = int(entry[1]), int(entry[2]), entry[3]
        if number == 0:
            _require((offset, generation, used) == (0, 65535, b"f"))
        else:
            _require(generation == 0 and used == b"n", UNSUPPORTED)
            _require(0 < offset < start and offset not in offsets)
            offsets[offset] = number
    trailer = table[pos:].strip(WS)
    _require(trailer.startswith(b"trailer") and trailer[7:8] in (b"<", b" ", b"\n", b"\r", b"\t"))
    fields = _object(trailer[7:].strip(WS))
    _require(isinstance(fields, DictionaryObject) and fields.get("/Size") == count)
    if "/Encrypt" in fields:
        raise PdfReviewError("PDF_ENCRYPTED")
    _require(set(fields) <= {"/Size", "/Root", "/Info", "/ID"}, UNSUPPORTED)
    _require(isinstance(fields.get("/Root"), IndirectObject))
    _references(fields, count)
    positions = sorted(offsets)
    # Leading comments (including the optional binary marker) are allowed after the header.
    _require(all(not line.strip() or line.startswith(b"%") for line in raw[:positions[0]].splitlines()))
    for offset, stop in zip(positions, positions[1:] + [start]):
        chunk = raw[offset:stop]
        head = re.match(rb"([0-9]{1,8})[ \t]+0[ \t]+obj(?=[\s</(])", chunk)
        _require(head is not None and int(head[1]) == offsets[offset])
        body = chunk[head.end():].strip(WS)
        _require(body.endswith(b"endobj"))
        body = body[:-6].strip(WS)
        stream = _STREAM.search(body)
        if stream is None:
            value = _object(body)
            _require(not isinstance(value, StreamObject))
            _references(value, count)
            continue
        fields = _object(body[:stream.start() + 2])
        _references(fields, count)
        _require(isinstance(fields, DictionaryObject))
        size = fields.get("/Length")
        _require(isinstance(size, NumberObject) and 0 <= size <= MAX_BYTES)
        rest = body[stream.end() + size:]
        _require(rest in (b"endstream", b"\nendstream", b"\rendstream", b"\r\nendstream"))
        _require(stream.end() + size <= len(body))


def _keys(obj, needed, allowed):
    _require(isinstance(obj, DictionaryObject))
    _require(set(needed) <= set(obj))
    _require(set(obj) <= set(allowed), UNSUPPORTED)


def _ref_dict(value):
    if isinstance(value, IndirectObject):
        value = value.get_object()
    _require(isinstance(value, DictionaryObject))
    return value


def _pages(reader):
    root = _ref_dict(reader.trailer.get("/Root"))
    _keys(root, ("/Type", "/Pages"), ("/Type", "/Pages", "/PageMode", "/Outlines"))
    _require(root.get("/PageMode", "/UseNone") == "/UseNone", UNSUPPORTED)
    if "/Outlines" in root:
        outlines = _ref_dict(root.get("/Outlines"))
        _require(set(outlines) <= {"/Type", "/Count"} and outlines.get("/Count", 0) == 0
                 and outlines.get("/Type", "/Outlines") == "/Outlines", UNSUPPORTED)
    _require(root.get("/Type") == "/Catalog")
    tree_ref = root.get("/Pages")
    _require(isinstance(tree_ref, IndirectObject))
    tree = _ref_dict(tree_ref)
    _keys(tree, ("/Type", "/Kids", "/Count"), ("/Type", "/Kids", "/Count"))
    _require(tree.get("/Type") == "/Pages")
    kids, count = tree.get("/Kids"), tree.get("/Count")
    _require(isinstance(count, NumberObject) and isinstance(kids, ArrayObject))
    _require(len(kids) <= MAX_PAGES and count <= MAX_PAGES, UNSUPPORTED)
    if not kids and count == 0:
        raise PdfReviewError("PDF_EMPTY_TEXT")
    _require(count == len(kids) and count > 0)
    seen, pages = set(), []
    for child in kids:
        _require(isinstance(child, IndirectObject) and child not in seen)
        seen.add(child)
        page = _ref_dict(child)
        _require(page.get("/Type") == "/Page", UNSUPPORTED)
        _keys(page, ("/Type", "/Parent", "/MediaBox", "/Resources"),
              ("/Type", "/Parent", "/MediaBox", "/Resources", "/Contents", "/Rotate", "/CropBox", "/Trans"))
        if "/Trans" in page:
            _require(not _ref_dict(page.get("/Trans")), UNSUPPORTED)
        _require(page.get("/Parent") == tree_ref)
        _require(page.get("/Rotate", 0) == 0, UNSUPPORTED)
        media = page.get("/MediaBox")
        _require(isinstance(media, ArrayObject) and len(media) == 4
                 and all(isinstance(n, (NumberObject, FloatObject)) for n in media))
        _require(media[:2] == [0, 0] and 0 < media[2] <= 2000 and 0 < media[3] <= 2000, UNSUPPORTED)
        _require(page.get("/CropBox", media) == media, UNSUPPORTED)
        pages.append((page, float(media[2]), float(media[3])))
    return pages


def _fonts(page):
    resources = _ref_dict(page.get("/Resources"))
    xobjects = _ref_dict(resources.get("/XObject", DictionaryObject()))
    if any(_ref_dict(ref).get("/Subtype") == "/Image" for ref in xobjects.values()):
        raise PdfReviewError("PDF_IMAGE_CONTENT")
    _require(not xobjects and set(resources) <= {"/XObject", "/Font", "/ProcSet"}, UNSUPPORTED)
    if "/ProcSet" in resources:
        declared = resources.get("/ProcSet")
        _require(isinstance(declared, ArrayObject) and all(isinstance(n, NameObject) for n in declared))
    fonts = _ref_dict(resources.get("/Font", DictionaryObject()))
    for name, ref in fonts.items():
        font = _ref_dict(ref)
        _keys(font, ("/Type", "/Subtype", "/BaseFont"), ("/Type", "/Subtype", "/BaseFont", "/Encoding", "/Name"))
        _require(font.get("/Type") == "/Font" and font.get("/Subtype") == "/Type1"
                 and font.get("/BaseFont") == "/Helvetica"
                 and ("/Encoding" not in font or isinstance(font.get("/Encoding"), NameObject)
                      and font.get("/Encoding") in ("/StandardEncoding", "/WinAnsiEncoding")), UNSUPPORTED)
    return set(fonts)


def _tokens(data):
    """Read printable literal strings as PDF objects; other profile tokens are short ASCII words."""
    stream = BytesIO(data)
    while byte := stream.read(1):
        if byte in WS:
            continue
        if byte == b"%":
            while (b := stream.read(1)) and b not in b"\r\n":
                pass
            continue
        if byte == b"(":
            start = stream.tell() - 1
            stream.seek(start)
            obj = read_object(stream, _References())
            _require(isinstance(obj, TextStringObject) and stream.tell() > start)
            original = obj.original_bytes
            _require(len(original) <= 256 and all(32 <= b <= 126 for b in original), UNSUPPORTED)
            yield original.decode("ascii")
            continue
        token = bytearray(byte)
        while (b := stream.read(1)):
            if b in WS:
                break
            if b in b"()/<>[]%":
                stream.seek(-1, 1)
                break
            token.extend(b)
            _require(len(token) <= 64, UNSUPPORTED)
        yield bytes(token)


def _contents(page):
    obj = page.get("/Contents")
    if obj is None:
        return b""
    if isinstance(obj, ArrayObject):
        _require(len(obj) <= 8, UNSUPPORTED)
        refs = obj
    else:
        refs = [obj]
    parts, used = [], 0
    for ref in refs:
        stream = _ref_dict(ref)
        _require(isinstance(stream, StreamObject))
        # pypdf has consumed the verified direct /Length. Read encoded bytes so
        # decompression is explicitly bounded before any decoded output is accepted.
        used += bool(parts)  # streams are joined by a single separating newline
        limit = MAX_PAGE_BYTES - used
        _require(limit >= 0, UNSUPPORTED)
        encoded = stream._data
        if "/Filter" not in stream:
            _require(not stream, UNSUPPORTED)
            decoded = encoded
        else:
            _require(set(stream) <= {"/Filter", "/DecodeParms"}, UNSUPPORTED)
            method = stream.get("/Filter")
            if isinstance(method, ArrayObject) and len(method) == 1:
                method = method[0]
            _require(isinstance(method, NameObject) and method == "/FlateDecode", UNSUPPORTED)
            params = stream.get("/DecodeParms")
            _require(params is None or isinstance(params, DictionaryObject) and not params, UNSUPPORTED)
            decoder = zlib.decompressobj()
            decoded = decoder.decompress(encoded, limit + 1)
            _require(len(decoded) <= limit, UNSUPPORTED)
            _require(decoder.eof and not decoder.unused_data and not decoder.unconsumed_tail)
        _require(len(decoded) <= limit, UNSUPPORTED)
        parts.append(decoded)
        used += len(decoded)
    return b"\n".join(parts)


def _runs(data, width, height, fonts):
    runs, operands = [], []
    in_text = font_ok = positioned = shown = False
    x = y = 0.0
    for token in _tokens(data):
        if isinstance(token, str) or token.startswith(b"/") or _NUMBER.fullmatch(token):
            operands.append(token)
            _require(len(operands) <= 6)
            continue
        if token == b"BI":
            raise PdfReviewError("PDF_IMAGE_CONTENT")
        if token == b"BT":
            _require(not in_text and not operands)
            in_text, positioned, shown = True, False, False
        elif token == b"ET":
            _require(in_text and not operands)
            in_text = False
        elif token == b"cm":
            _require(not in_text and len(operands) == 6 and
                     all(isinstance(n, bytes) and _NUMBER.fullmatch(n) for n in operands))
            _require([float(n) for n in operands] == [1, 0, 0, 1, 0, 0], UNSUPPORTED)
        elif token == b"TL":
            _require(in_text and len(operands) == 1 and isinstance(operands[0], bytes)
                     and _NUMBER.fullmatch(operands[0]))
        elif token == b"T*":
            # A trailing line advance after the one allowed show has no visible effect.
            _require(in_text and shown and not operands, UNSUPPORTED)
        elif token == b"Tf":
            _require(in_text and not shown and len(operands) == 2)
            name, size = operands
            _require(isinstance(name, bytes) and name.startswith(b"/") and name.decode("ascii") in fonts)
            _require(isinstance(size, bytes) and _NUMBER.fullmatch(size))
            _require(float(size) == 12, UNSUPPORTED)
            font_ok = True
        elif token in (b"Tm", b"Td"):
            _require(in_text and not positioned and not shown)
            _require(len(operands) == (6 if token == b"Tm" else 2)
                     and all(isinstance(n, bytes) and _NUMBER.fullmatch(n) for n in operands))
            numbers = [float(n) for n in operands]
            if token == b"Tm":
                _require(numbers[:4] == [1, 0, 0, 1], UNSUPPORTED)
            x, y = numbers[-2:]
            positioned = True
        elif token == b"Tj":
            _require(in_text and font_ok and positioned and not shown and len(operands) == 1
                     and isinstance(operands[0], str))
            text = operands[0]
            if text.strip():
                _require(0 <= x and x + 12 * len(text) <= width and 3 <= y <= height - 12, UNSUPPORTED)
                _require(len(runs) < MAX_RUNS, UNSUPPORTED)
                runs.append((x, y, text))
            shown = True
        else:
            raise PdfReviewError(UNSUPPORTED)
        operands.clear()
    _require(not in_text and not operands)
    return runs


def read_pdf(raw: bytes, *, reject_metadata: bool = False) -> list[list[tuple[float, float, str]]]:
    """Read visible ASCII text runs or return a typed review reason by exception."""
    _require(type(raw) is bytes)
    _require(len(raw) <= MAX_BYTES, UNSUPPORTED)
    try:
        _classic_xref(raw)
        reader = PdfReader(BytesIO(raw), strict=True, root_object_recovery_limit=0)
        if reject_metadata:
            # The replay evidence schema has no document-info or file-ID channel.
            _require(set(reader.trailer) <= {"/Size", "/Root"}, UNSUPPORTED)
        pages = _pages(reader)
        fonts = [_fonts(page) for page, _, _ in pages]
        streams = [_contents(page) for page, _, _ in pages]
        # Inline images can follow graphics operators outside the text profile.
        # Look only at complete tokens, skipping PDF comments and literal strings.
        if any(token == b"BI" for data in streams for token in _tokens(data)):
            raise PdfReviewError("PDF_IMAGE_CONTENT")
        result, count = [], 0
        for (_, width, height), data, names in zip(pages, streams, fonts):
            runs = _runs(data, width, height, names)
            count += len(runs)
            _require(count <= MAX_RUNS, UNSUPPORTED)
            result.append(runs)
        if any(not runs for runs in result):
            raise PdfReviewError("PDF_EMPTY_TEXT")
        return result
    except PdfReviewError:
        raise
    except Exception as exc:
        # Untrusted bounded input may raise distinct pypdf, Unicode, reference or number errors.
        # Every such parse failure is a review outcome; no partial pages escape.
        raise PdfReviewError(MALFORMED) from exc
