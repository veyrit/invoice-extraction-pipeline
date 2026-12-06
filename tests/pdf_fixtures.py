"""Build small, deterministic synthetic PDFs without an extraction library.

The fixtures specify their printed values literally. They use standard Helvetica,
a classic cross-reference table, absolute text positions and no timestamps.
"""

import argparse
import hashlib
import zlib
from pathlib import Path


DEFAULT_ITEMS = (("Item A", "$0.05"), ("Item B", "$0.05"))
DEFAULT_FIELDS = (
    ("Declared subtotal", "$0.10"),
    ("Tax method", "SUBTOTAL_HALF_UP"),
    ("Tax rate", "10%"),
    ("Declared tax", "$0.01"),
    ("Declared grand total", "$0.11"),
)
FIXTURE_DIR = Path(__file__).resolve().parent / "fixtures" / "synthetic"


def layout_runs(layout, *, items=DEFAULT_ITEMS, fields=DEFAULT_FIELDS):
    """Return visible (x, y, text) runs, in points from the lower-left corner."""
    if layout not in ("labeled", "table"):
        raise ValueError("unknown layout")
    runs = [(72, 740, "SYNTHETIC INVOICE | USD")]
    if layout == "table":
        runs.extend([(72, 690, "Description"), (380, 690, "Amount")])
    y = 660
    for group in (items, fields):
        for label, value in group:
            if layout == "labeled":
                runs.append((72, y, f"{label} | {value}"))
            else:
                runs.extend([(72, y, label), (380, y, value)])
            y -= 24
        y -= 18
    return runs


def _text_stream(runs):
    commands = []
    for x, y, visible in runs:
        if type(x) not in (int, float) or type(y) not in (int, float):
            raise ValueError("fixture positions must be numbers")
        if any(not 32 <= ord(c) < 127 for c in visible):
            raise ValueError("fixture text must use printable ASCII")
        escaped = visible.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        commands.append(f"BT /F1 12 Tf 1 0 0 1 {x} {y} Tm ({escaped}) Tj ET\n")
    return "".join(commands).encode("ascii")


def _stream(data, attributes=b""):
    return (b"<< /Length " + str(len(data)).encode("ascii") + attributes
            + b" >>\nstream\n" + data + b"\nendstream")


def _serialize(objects, trailer_fields=b""):
    pdf = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for number, body in enumerate(objects, 1):
        offsets.append(len(pdf))
        pdf.extend(f"{number} 0 obj\n".encode("ascii") + body + b"\nendobj\n")
    xref = len(pdf)
    pdf.extend(f"xref\n0 {len(offsets)}\n0000000000 65535 f \n".encode("ascii"))
    for offset in offsets[1:]:
        pdf.extend(f"{offset:010} 00000 n \n".encode("ascii"))
    pdf.extend(f"trailer\n<< /Size {len(offsets)} /Root 1 0 R".encode("ascii"))
    pdf.extend(trailer_fields + f" >>\nstartxref\n{xref}\n%%EOF\n".encode("ascii"))
    return bytes(pdf)


# PDF Standard Security revision 2 test vector. The keys and encrypted page
# are fixed synthetic test data. The user password is "fixture". Decrypting
# content object 5 reveals the phrase LOCKED SYNTHETIC INVOICE.
_LOCKED_STREAM = bytes.fromhex(
    "607a8531c1e9e0f7443688eefbf4ccceca87c75d1e6ab8cd518b85c9407b9b3"
    "e3577382b5ffb36c45c468023de9e1d3393366e568e5db69f228b362ef5f6096c"
)
_ENCRYPT = (
    b"<< /Filter /Standard /V 1 /R 2 /Length 40 /P -4 "
    b"/O <b808eec1af4f5058ec4a29cb0b9b1fb9145a8c4b3f166f1585619adfaa3dac99> "
    b"/U <79e7af1001a89c9ee778843f17f69e9bc5a6539ba071db52e4cdd015fff6b6e6> >>"
)
_FILE_ID = b"<5044462d666978747572652d69642d31>"


def pdf_pages(*pages, compress=False):
    """Each page is a run sequence, 'blank', 'image', or a lone 'encrypted'."""
    kids = " ".join(f"{4 + 2 * i} 0 R" for i in range(len(pages)))
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        f"<< /Type /Pages /Kids [{kids}] /Count {len(pages)} >>".encode("ascii"),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    extra_id = 4 + 2 * len(pages)
    for i, page in enumerate(pages):
        resources = b"<< /Font << /F1 3 0 R >>"
        filter_entry = b""
        if page == "image":
            # A 2x2 grayscale checkerboard is painted onto the page.
            resources += f" /XObject << /Im1 {extra_id} 0 R >>".encode("ascii")
            data = b"q 144 0 0 144 72 500 cm /Im1 Do Q\n"
        elif page == "encrypted":
            if len(pages) != 1:
                raise ValueError("encrypted fixture must be a single page")
            data = _LOCKED_STREAM
        elif page == "blank":
            data = b""
        elif isinstance(page, str) and page in ("bad_flate", "exact_flate", "oversize_flate", "trailing_flate"):
            plain = _text_stream(layout_runs("labeled"))
            if page in ("exact_flate", "oversize_flate"):
                length = 131_072 if page == "exact_flate" else 131_073
                plain = plain.ljust(length, b" ")
            data = zlib.compress(plain)
            if page == "bad_flate":
                data = data[:-1] + bytes([data[-1] ^ 1])  # Invalid checksum.
            elif page == "trailing_flate":
                data += b"trailing"
            filter_entry = b" /Filter /FlateDecode"
        elif isinstance(page, str):
            raise ValueError("unknown fixture page")
        else:
            data = _text_stream(page)
            if compress:
                data = zlib.compress(data)
                filter_entry = b" /Filter /FlateDecode"
        contents = 5 + 2 * i
        objects.extend([
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources "
            + resources + f" >> /Contents {contents} 0 R >>".encode("ascii"),
            _stream(data, filter_entry),
        ])
    trailer = b""
    if "image" in pages:
        image = b" /Type /XObject /Subtype /Image /Width 2 /Height 2"
        image += b" /ColorSpace /DeviceGray /BitsPerComponent 8"
        objects.append(_stream(bytes((0, 255, 255, 0)), image))
    if "encrypted" in pages:
        objects.append(_ENCRYPT)
        trailer = f" /Encrypt {extra_id} 0 R /ID [".encode("ascii") + _FILE_ID + b" " + _FILE_ID + b"]"
    return _serialize(objects, trailer)


def invoice_pdf(layout, *, items=DEFAULT_ITEMS, fields=DEFAULT_FIELDS, reverse_paint=False, compress=False):
    runs = layout_runs(layout, items=items, fields=fields)
    if reverse_paint:
        runs.reverse()
    return pdf_pages(runs, compress=compress)


def edge_pdf(kind):
    if kind == "whitespace":
        return pdf_pages([(72, 740, "   ")])
    if kind in ("blank", "image", "encrypted", "bad_flate", "exact_flate", "oversize_flate", "trailing_flate"):
        return pdf_pages(kind)
    if kind == "mixed":
        return pdf_pages(layout_runs("labeled"), "image")
    if kind == "bad_startxref":
        # Keep all objects intact but give the trailer a wrong xref offset.
        before, _, after = invoice_pdf("table").rpartition(b"startxref\n")
        return before + b"startxref\n0\n" + after.split(b"\n", 1)[1]
    if kind == "malformed":
        # Cut inside the page dictionary: no complete page, xref or trailer.
        complete = invoice_pdf("labeled")
        return complete[:complete.index(b"/MediaBox") + 4]
    raise ValueError("unknown fixture kind")


# These hashes pin the reviewed visual inputs independently of the builder.
GOLDEN_HASHES = {
    "labeled": "e86655388d7197b7ec93ac37bfd143c336372acadf9556c8529d7d201df824d9",
    "table": "73a38e6d365be9ced475097e6ac45b7240b2d05f7ce6509bb4ad28d29a5eaba8",
}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--write", action="store_true", help="regenerate the two reviewed PDFs")
    args = parser.parse_args()
    for layout in ("labeled", "table"):
        path = FIXTURE_DIR / f"invoice_{layout}.pdf"
        expected = invoice_pdf(layout)
        digest = hashlib.sha256(expected).hexdigest()
        if digest != GOLDEN_HASHES[layout]:
            raise SystemExit(f"fixture builder changed for {layout}: {digest}")
        if args.write:
            path.write_bytes(expected)
        if path.read_bytes() != expected:
            raise SystemExit(f"fixture bytes differ: {path.name}")
        print(f"{digest}  {path.name}")


if __name__ == "__main__":
    main()
