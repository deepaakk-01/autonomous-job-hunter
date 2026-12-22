from __future__ import annotations

from contextlib import contextmanager
from io import BytesIO
from uuid import uuid4

import pytest
from docx import Document
from docx.opc.constants import RELATIONSHIP_TYPE
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject, NumberObject

from app.services.resume_parsing import (
    DocumentParseLimitExceededError,
    EncryptedDocumentError,
    MalformedDocumentError,
    ResumeParsingService,
    SourceLocation,
    UnsupportedDocumentFormatError,
    normalize_extracted_text,
)
from app.services.application_layout import Row, Span, render_pair

PDF_MIME = "application/pdf"
DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


class ReaderIntegrityFailure(RuntimeError):
    pass


class ReaderOwnershipFailure(RuntimeError):
    pass


class VerifiedBytes:
    def __init__(self, content: bytes, mime_type: str, file_hash: str = "a" * 64):
        self.document_id = uuid4()
        self.file_hash = file_hash
        self.mime_type = mime_type
        self.size = len(content)
        self._stream = BytesIO(content)

    @property
    def stream(self) -> BytesIO:
        self._stream.seek(0)
        return self._stream

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self._stream.close()


class StubReader:
    def __init__(self, verified=None, error: Exception | None = None):
        self.verified = verified
        self.error = error
        self.call = None

    @contextmanager
    def read_verified(self, session, *, candidate_id, document_id):
        self.call = (session, candidate_id, document_id)
        if self.error:
            raise self.error
        with self.verified as document:
            yield document


@pytest.mark.parametrize("mime,index", [(PDF_MIME, 0), (DOCX_MIME, 1)])
def test_resume_captures_embedded_link_destinations(mime, index):
    expected = "https://github.com/example/inventory-api"
    data = render_pair([Row("entry", (Span("Inventory API  /  "), Span("Repository", expected)))])[index]
    uploaded = VerifiedBytes(data, mime)
    parser = ResumeParsingService(StubReader(uploaded), include_links=True)
    parsed = parser.parse_document(None, candidate_id=uuid4(), document_id=uploaded.document_id)
    assert len(parsed.source_links) == 1
    uri, label = parsed.source_links[0]
    assert uri == expected
    assert "Inventory API" in label


def _pdf_bytes(page_texts: list[str], *, encrypted: bool = False) -> bytes:
    writer = PdfWriter()
    for page_text in page_texts:
        page = writer.add_blank_page(width=612, height=792)
        font = DictionaryObject(
            {
                NameObject("/Type"): NameObject("/Font"),
                NameObject("/Subtype"): NameObject("/Type1"),
                NameObject("/BaseFont"): NameObject("/Helvetica"),
            }
        )
        font_ref = writer._add_object(font)
        page[NameObject("/Resources")] = DictionaryObject(
            {NameObject("/Font"): DictionaryObject({NameObject("/F1"): font_ref})}
        )
        content = DecodedStreamObject()
        escaped = page_text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        content.set_data(f"BT /F1 12 Tf 72 720 Td ({escaped}) Tj ET".encode("ascii"))
        page[NameObject("/Contents")] = writer._add_object(content)
    if encrypted:
        writer.encrypt("synthetic-password")
    output = BytesIO()
    writer.write(output)
    return output.getvalue()


def _image_only_pdf_bytes() -> bytes:
    writer = PdfWriter()
    page = writer.add_blank_page(width=612, height=792)
    image = DecodedStreamObject()
    image.set_data(b"\xff\xff\xff")
    image.update(
        {
            NameObject("/Type"): NameObject("/XObject"),
            NameObject("/Subtype"): NameObject("/Image"),
            NameObject("/Width"): NumberObject(1),
            NameObject("/Height"): NumberObject(1),
            NameObject("/ColorSpace"): NameObject("/DeviceRGB"),
            NameObject("/BitsPerComponent"): NumberObject(8),
        }
    )
    image_ref = writer._add_object(image)
    page[NameObject("/Resources")] = DictionaryObject(
        {NameObject("/XObject"): DictionaryObject({NameObject("/Im0"): image_ref})}
    )
    content = DecodedStreamObject()
    content.set_data(b"q 100 0 0 100 0 0 cm /Im0 Do Q")
    page[NameObject("/Contents")] = writer._add_object(content)
    output = BytesIO()
    writer.write(output)
    return output.getvalue()


def _docx_bytes(
    *, paragraphs: tuple[str, ...] = (), table: bool = True, hyperlink: bool = False
) -> bytes:
    document = Document()
    for paragraph in paragraphs:
        document.add_paragraph(paragraph)
    if hyperlink:
        paragraph = document.add_paragraph()
        relationship_id = paragraph.part.relate_to(
            "https://example.test/candidate",
            RELATIONSHIP_TYPE.HYPERLINK,
            is_external=True,
        )
        link = OxmlElement("w:hyperlink")
        link.set(qn("r:id"), relationship_id)
        run = OxmlElement("w:r")
        text = OxmlElement("w:t")
        text.text = "Portfolio"
        run.append(text)
        link.append(run)
        paragraph._p.append(link)
    if table:
        cells = document.add_table(rows=1, cols=2).rows[0].cells
        cells[0].text = "Skill: Python"
        cells[1].text = "Experience: 5 years"
    output = BytesIO()
    document.save(output)
    return output.getvalue()


def _parser(**options) -> ResumeParsingService:
    return ResumeParsingService(
        StubReader(),
        max_pages=options.get("max_pages", 10),
        max_uncompressed_bytes=options.get("max_uncompressed_bytes", 1_000_000),
        max_package_entries=options.get("max_package_entries", 100),
        max_text_chars=options.get("max_text_chars", 1000),
    )


def test_mult_page_pdf_has_page_level_provenance_and_parser_metadata() -> None:
    verified = VerifiedBytes(_pdf_bytes(["First page", "Second page"]), PDF_MIME)
    parsed = _parser().parse_verified(verified)

    assert parsed.document_id == verified.document_id
    assert parsed.source_file_hash == verified.file_hash
    assert parsed.document_format == "pdf"
    assert parsed.extracted_text == "First page\n\nSecond page"
    assert [segment.location for segment in parsed.source_segments] == [
        SourceLocation(kind="pdf_page", page_number=1),
        SourceLocation(kind="pdf_page", page_number=2),
    ]
    assert parsed.parser_id.startswith("pypdf/")
    assert parsed.warnings == ()


def test_docx_preserves_paragraph_table_order_and_unicode() -> None:
    verified = VerifiedBytes(
        _docx_bytes(paragraphs=("Résumé — 東京", "Email: person@example.test")), DOCX_MIME
    )
    parsed = _parser().parse_verified(verified)

    assert parsed.document_format == "docx"
    assert parsed.extracted_text == (
        "Résumé — 東京\n\nEmail: person@example.test\n\n"
        "Skill: Python\n\nExperience: 5 years"
    )
    assert [segment.location.kind for segment in parsed.source_segments] == [
        "docx_paragraph",
        "docx_paragraph",
        "docx_table_cell",
        "docx_table_cell",
    ]
    assert all(segment.location.page_number is None for segment in parsed.source_segments)
    assert parsed.source_segments[2].location.row_index == 0
    assert parsed.source_segments[2].location.cell_index == 0
    assert parsed.parser_id.startswith("python-docx/")


def test_docx_preserves_external_hyperlink_target_as_text_without_fetching() -> None:
    parsed = _parser().parse_verified(
        VerifiedBytes(_docx_bytes(hyperlink=True, table=False), DOCX_MIME)
    )

    assert "Portfolio\nhttps://example.test/candidate" in parsed.extracted_text


@pytest.mark.parametrize(
    ("content", "mime_type"),
    [
        pytest.param(b"not a PDF", PDF_MIME, id="invalid-pdf"),
        pytest.param(b"not a DOCX", DOCX_MIME, id="invalid-docx"),
    ],
)
def test_malformed_documents_fail_with_safe_parser_error(content, mime_type) -> None:
    with pytest.raises(MalformedDocumentError):
        _parser().parse_verified(VerifiedBytes(content, mime_type))


def test_encrypted_pdf_is_rejected() -> None:
    with pytest.raises(EncryptedDocumentError):
        _parser().parse_verified(VerifiedBytes(_pdf_bytes(["secret"], encrypted=True), PDF_MIME))


@pytest.mark.parametrize(
    ("content", "mime_type"),
    [
        pytest.param(_image_only_pdf_bytes(), PDF_MIME, id="image-only-pdf"),
        pytest.param(_docx_bytes(paragraphs=(), table=False), DOCX_MIME, id="empty-docx"),
    ],
)
def test_empty_or_image_only_style_documents_return_warning(content, mime_type) -> None:
    parsed = _parser().parse_verified(VerifiedBytes(content, mime_type))

    assert parsed.extracted_text == ""
    assert parsed.warnings == ("no_extractable_text",)


def test_pdf_page_and_extracted_text_safeguards_are_enforced() -> None:
    with pytest.raises(DocumentParseLimitExceededError):
        _parser(max_pages=1).parse_verified(
            VerifiedBytes(_pdf_bytes(["one", "two"]), PDF_MIME)
        )
    with pytest.raises(DocumentParseLimitExceededError):
        _parser(max_text_chars=3).parse_verified(
            VerifiedBytes(_pdf_bytes(["four"]), PDF_MIME)
        )
    with pytest.raises(DocumentParseLimitExceededError):
        _parser(max_uncompressed_bytes=100).parse_verified(
            VerifiedBytes(_pdf_bytes(["oversized stream content" * 10]), PDF_MIME)
        )


def test_docx_package_and_text_safeguards_are_enforced() -> None:
    with pytest.raises(DocumentParseLimitExceededError):
        _parser(max_uncompressed_bytes=100).parse_verified(
            VerifiedBytes(_docx_bytes(paragraphs=("text",)), DOCX_MIME)
        )
    with pytest.raises(DocumentParseLimitExceededError):
        _parser(max_text_chars=4).parse_verified(
            VerifiedBytes(_docx_bytes(paragraphs=("longer",), table=False), DOCX_MIME)
        )


def test_unsupported_type_and_unicode_whitespace_normalization() -> None:
    with pytest.raises(UnsupportedDocumentFormatError):
        _parser().parse_verified(VerifiedBytes(b"bytes", "application/octet-stream"))
    assert normalize_extracted_text("  A\u00a0  B\r\n\r\n\r\nC  ") == "A B\n\nC"


def test_parse_document_forwards_candidate_identity_and_propagates_reader_failures() -> None:
    candidate_id, document_id = uuid4(), uuid4()
    reader = StubReader(VerifiedBytes(_pdf_bytes(["verified"]), PDF_MIME))
    service = ResumeParsingService(
        reader,
        max_pages=5,
        max_uncompressed_bytes=1_000_000,
        max_package_entries=20,
        max_text_chars=100,
    )
    parsed = service.parse_document("session", candidate_id=candidate_id, document_id=document_id)
    assert reader.call == ("session", candidate_id, document_id)
    assert parsed.extracted_text == "verified"
    assert reader.verified._stream.closed

    for error in (ReaderIntegrityFailure("integrity"), ReaderOwnershipFailure("ownership")):
        failed = ResumeParsingService(
            StubReader(error=error),
            max_pages=5,
            max_uncompressed_bytes=1_000_000,
            max_package_entries=20,
            max_text_chars=100,
        )
        with pytest.raises(type(error)):
            failed.parse_document("session", candidate_id=candidate_id, document_id=document_id)


def test_parse_document_closes_verified_stream_when_parsing_fails() -> None:
    verified = VerifiedBytes(b"corrupt", PDF_MIME)
    service = ResumeParsingService(
        StubReader(verified),
        max_pages=5,
        max_uncompressed_bytes=1_000_000,
        max_package_entries=20,
        max_text_chars=100,
    )

    with pytest.raises(MalformedDocumentError):
        service.parse_document("session", candidate_id=uuid4(), document_id=uuid4())
    assert verified._stream.closed
