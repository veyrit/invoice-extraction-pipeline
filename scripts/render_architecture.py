"""Generate the invoice routing diagram as a self-contained, deterministic SVG."""

import argparse
from pathlib import Path
import sys
from xml.sax.saxutils import escape


DEFAULT_OUTPUT = Path(__file__).resolve().parents[1] / "docs" / "architecture.svg"


def label(x, y, style, value):
    return f'<text x="{x}" y="{y}" class="{style}">{escape(value)}</text>'


def box(x, y, width, height, theme, title, detail):
    return [
        f'<rect x="{x}" y="{y}" width="{width}" height="{height}" rx="8" class="{theme}"/>',
        label(x + 18, y + 27, "heading", title),
        label(x + 18, y + 51, "body", detail),
    ]


def render():
    parts = [
        '<svg xmlns="http://www.w3.org/2000/svg" width="960" height="554" viewBox="0 0 960 554" '
        'role="img" aria-labelledby="title desc">',
        "<title id=\"title\">Invoice CLI and batch routing</title>",
        "<desc id=\"desc\">Source bytes and optional extractor JSON enter local validation. "
        "Successful arithmetic checks and human review are distinct routes. Both appear in a batch "
        "manifest. Only human review can enter the optional SQLite queue.</desc>",
        """<defs>
<marker id="arrow" viewBox="0 0 8 8" refX="7" refY="4" markerWidth="7" markerHeight="7" orient="auto">
<path d="M 1 1 L 7 4 L 1 7" fill="none" stroke="#43586a" stroke-width="1.3"/>
</marker>
<style>
text { font-family: "DejaVu Sans", Arial, sans-serif; fill: #172d3f; }
.title { font-size: 25px; font-weight: bold; }
.heading { font-size: 18px; font-weight: bold; }
.body { font-size: 15px; }
rect { stroke-width: 1.5; }
.input { fill: #f4f7fa; stroke: #8397a6; }
.validator { fill: #f2f7fc; stroke: #517698; }
.pass { fill: #eaf6f0; stroke: #487b63; }
.review { fill: #fff5e7; stroke: #9c713b; }
.store { fill: #fff; stroke: #677c8e; }
.edge { fill: none; stroke: #43586a; stroke-width: 2; marker-end: url(#arrow); }
</style>
</defs>""",
        '<rect width="960" height="554" fill="#fff"/>',
        label(32, 41, "title", "Invoice CLI and batch routing"),
    ]
    # Draw the connectors first. Each terminates just outside the receiving box.
    for path in (
        "M246 133 V171", "M713 133 V171",
        "M246 306 V347", "M713 306 V347",
        "M246 417 V466", "M713 417 V466", "M580 417 V441 H419 V466",
    ):
        parts.append(f'<path d="{path}" class="edge"/>')
    parts += box(32, 67, 430, 66, "input", "Original invoice", "Synthetic USD text or a supported text PDF")
    parts += box(498, 67, 430, 66, "input", "Optional replay", "Raw JSON proposed by an untrusted extractor")
    parts += [
        '<rect x="32" y="176" width="896" height="130" rx="8" class="validator"/>',
        label(50, 204, "heading", "Local validation"),
        label(50, 231, "body", "Read line items and declared fields from the source."),
        label(50, 253, "body", "For replay, check the JSON schema and match every proposed field to independent source evidence."),
        label(50, 281, "body", "For complete records, recompute subtotal, tax and grand total using integer cents."),
    ]
    parts += box(32, 352, 430, 65, "pass", "arithmetic_checks_passed", "Declared figures satisfy the invoice rules.")
    parts += box(498, 352, 430, 65, "review", "human_review", "Missing, ungrounded or inconsistent evidence")
    parts += box(32, 471, 430, 65, "store", "Batch manifest", "Source hashes and routing evidence for both routes")
    parts += box(498, 471, 430, 65, "store", "SQLite queue, when requested", "Original review evidence, notes and final disposition")
    return ("\n".join([*parts, "</svg>"]) + "\n").encode("utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--check", action="store_true", help="verify the existing file byte for byte")
    args = parser.parse_args()
    rendered = render()
    if args.check:
        try:
            existing = args.output.read_bytes()
        except FileNotFoundError:
            print(f"Architecture SVG is missing at {args.output}", file=sys.stderr)
            return 1
        if existing != rendered:
            print(f"Architecture SVG is stale at {args.output}", file=sys.stderr)
            return 1
    else:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_bytes(rendered)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
