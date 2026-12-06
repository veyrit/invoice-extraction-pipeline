"""Domain errors shared by the local extractors and routing pipeline."""

PDF_REASONS = {
    "PDF_MALFORMED": "The PDF structure is incomplete or inconsistent.",
    "PDF_ENCRYPTED": "The PDF declares encryption.",
    "PDF_IMAGE_CONTENT": "The PDF contains image content and requires visual review.",
    "PDF_EMPTY_TEXT": "A PDF page has no usable text.",
    "PDF_UNSUPPORTED_FEATURE": "The PDF uses a feature outside the supported text profile.",
    "PDF_UNSUPPORTED_LAYOUT": "The PDF text does not identify a supported invoice layout unambiguously.",
    "PDF_INVALID_FIELD": "The PDF contains an unreadable, missing or ambiguous invoice field.",
}


class DocumentFormatError(ValueError):
    """The mock cannot unambiguously extract the document."""


class PdfReviewError(DocumentFormatError):
    """A PDF could not supply a complete invoice within the supported profile."""

    def __init__(self, code: str):
        self.code = code
        super().__init__(PDF_REASONS[code])
