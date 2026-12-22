"""Deterministic text extraction from verified PDF and DOCX document bytes."""
from __future__ import annotations

import re
import unicodedata
import zipfile
from contextlib import AbstractContextManager
from dataclasses import dataclass
from io import BytesIO
from typing import TYPE_CHECKING, Literal, Protocol
from uuid import UUID

from docx import Document as open_docx, __version__ as docx_version
from docx.opc.exceptions import OpcError, PackageNotFoundError
from docx.oxml.ns import qn
from lxml.etree import XMLSyntaxError
from pypdf import PdfReader, __version__ as pypdf_version, apply_configuration
from pypdf.errors import LimitReachedError, PyPdfError

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from app.services.document_reading import VerifiedDocument


class VerifiedDocumentReader(Protocol):
    def read_verified(
        self, session: Session, *, candidate_id: UUID, document_id: UUID
    ) -> AbstractContextManager[VerifiedDocument]: ...

_PDF_MIME = "application/pdf"
_DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
_HORIZONTAL_SPACE = re.compile(r"[\t\f\v ]+")
_EXCESS_NEWLINES = re.compile(r"\n{3,}")
_MAX_XML_PACKAGE_BYTES_DEFAULT = 52_428_800
_MAX_PACKAGE_ENTRIES_DEFAULT = 4096
_MAX_PAGES_DEFAULT = 250
_MAX_TEXT_CHARS_DEFAULT = 2_000_000


class ResumeParsingError(RuntimeError):
    """Base class for safe, expected resume parsing failures."""


class UnsupportedDocumentFormatError(ResumeParsingError):
    pass


class MalformedDocumentError(ResumeParsingError):
    pass


class EncryptedDocumentError(ResumeParsingError):
    pass


class DocumentParseLimitExceededError(ResumeParsingError):
    pass


@dataclass(frozen=True)
class SourceLocation:
    kind: Literal["pdf_page", "docx_paragraph", "docx_table_cell"]
    page_number: int | None = None
    block_index: int | None = None
    row_index: int | None = None
    cell_index: int | None = None


@dataclass(frozen=True)
class SourceSegment:
    text: str
    location: SourceLocation


@dataclass(frozen=True)
class ParsedResume:
    document_id: UUID
    source_file_hash: str
    document_format: Literal["pdf", "docx"]
    extracted_text: str
    source_segments: tuple[SourceSegment, ...]
    parser_id: str
    warnings: tuple[str, ...] = ()
    source_links: tuple[tuple[str, str], ...] = ()


def _page_links(page, positioned: list[tuple[float, float, str]]) -> list[tuple[str, str]]:
    links = []
    annotations = page.get("/Annots")
    if not annotations:
        return links
    for item in annotations.get_object()[:100]:
        try:
            link = item.get_object()
            action = link.get("/A")
            if link.get("/Subtype") != "/Link" or not action:
                continue
            action = action.get_object()
            uri = action.get("/URI")
            if action.get("/S") != "/URI" or not isinstance(uri, str) or len(uri) > 600:
                continue
            _, bottom, right, top = (float(value) for value in link["/Rect"])
            label = " ".join(text for x, y, text in positioned if
                             min(bottom, top) - 2 <= y <= max(bottom, top) + 2 and x <= right + 4)
            links.append((uri, label[:400]))
        except (ValueError, TypeError, KeyError, PyPdfError):
            continue
    return links


def normalize_extracted_text(value: str) -> str:
    """Normalize Unicode and horizontal whitespace while retaining line breaks."""
    value = unicodedata.normalize("NFC", value)
    value = value.replace("\r\n", "\n").replace("\r", "\n")
    value = value.replace("\u00a0", " ").replace("\u202f", " ")
    lines = [_HORIZONTAL_SPACE.sub(" ", line).strip() for line in value.split("\n")]
    return _EXCESS_NEWLINES.sub("\n\n", "\n".join(lines)).strip()


class ResumeParsingService:
    """Parse only a DocumentReadingService-verified stream.

    Limits default to explicitly configurable development safeguards. They do
    not define a candidate-facing product policy. Production should additionally
    isolate parsing workers with deployment-specific CPU and memory limits.
    """

    def __init__(
        self,
        document_reader: VerifiedDocumentReader | None = None,
        *,
        max_pages: int | None = None,
        max_uncompressed_bytes: int | None = None,
        max_package_entries: int | None = None,
        max_text_chars: int | None = None,
        include_links: bool = False,
    ) -> None:
        defaults = None
        if (
            document_reader is None
            or max_pages is None
            or max_uncompressed_bytes is None
            or max_package_entries is None
            or max_text_chars is None
        ):
            from app.core.config import settings

            defaults = settings
        if document_reader is None:
            from app.services.document_reading import DocumentReadingService

            document_reader = DocumentReadingService()
        self._document_reader = document_reader
        self._include_links = include_links
        self._max_pages = (
            max_pages if max_pages is not None else
            defaults.resume_parse_max_pages if defaults else _MAX_PAGES_DEFAULT
        )
        self._max_uncompressed_bytes = (
            max_uncompressed_bytes if max_uncompressed_bytes is not None else
            defaults.resume_parse_max_uncompressed_bytes
            if defaults else _MAX_XML_PACKAGE_BYTES_DEFAULT
        )
        self._max_package_entries = (
            max_package_entries if max_package_entries is not None else
            defaults.resume_parse_max_package_entries
            if defaults else _MAX_PACKAGE_ENTRIES_DEFAULT
        )
        self._max_text_chars = (
            max_text_chars if max_text_chars is not None else
            defaults.resume_parse_max_text_chars if defaults else _MAX_TEXT_CHARS_DEFAULT
        )
        if min(
            self._max_pages,
            self._max_uncompressed_bytes,
            self._max_package_entries,
            self._max_text_chars,
        ) <= 0:
            raise ValueError("Resume parser limits must be positive")

    def parse_document(
        self, session: Session, *, candidate_id: UUID, document_id: UUID
    ) -> ParsedResume:
        """Resolve ownership, parse verified bytes, and close them on all paths."""
        with self._document_reader.read_verified(
            session, candidate_id=candidate_id, document_id=document_id
        ) as verified:
            return self.parse_verified(verified)

    def parse_verified(self, verified: VerifiedDocument) -> ParsedResume:
        """Extract from the exact verified spool; this method never opens storage."""
        if verified.mime_type == _PDF_MIME:
            return self._parse_pdf(verified)
        if verified.mime_type == _DOCX_MIME:
            return self._parse_docx(verified)
        raise UnsupportedDocumentFormatError("Document format is not supported")

    def _parse_pdf(self, verified: VerifiedDocument) -> ParsedResume:
        with apply_configuration(
            maximum_declared_stream_length=self._max_uncompressed_bytes,
            array_based_stream_maximum_output_length=self._max_uncompressed_bytes,
            jbig2_maximum_output_length=self._max_uncompressed_bytes,
            lzw_maximum_output_length=self._max_uncompressed_bytes,
            run_length_maximum_output_length=self._max_uncompressed_bytes,
            zlib_maximum_output_length=self._max_uncompressed_bytes,
            brotli_maximum_output_length=self._max_uncompressed_bytes,
            image_maximum_buffer_size=self._max_uncompressed_bytes,
            stream_decoding_work_maximum_length=self._max_uncompressed_bytes,
            page_tree_maximum_entries=self._max_pages,
            page_tree_maximum_page_entries=self._max_pages,
        ):
            return self._parse_configured_pdf(verified)

    def _parse_configured_pdf(self, verified: VerifiedDocument) -> ParsedResume:
        stream = verified.stream
        try:
            reader = PdfReader(stream, strict=True)
            if reader.is_encrypted:
                raise EncryptedDocumentError("Password-protected PDFs cannot be parsed")
            page_count = len(reader.pages)
            if page_count > self._max_pages:
                raise DocumentParseLimitExceededError("PDF exceeds the configured page limit")
            segments: list[SourceSegment] = []
            links = []
            total_chars = 0
            for index, page in enumerate(reader.pages, start=1):
                positioned = []

                def visit(value, cm, tm, _font, _size):
                    if value.strip() and len(positioned) < 1500:
                        positioned.append((tm[4] * cm[0] + tm[5] * cm[2] + cm[4],
                                           tm[4] * cm[1] + tm[5] * cm[3] + cm[5], value.strip()))

                collect = self._include_links and len(links) < 100
                page_text = normalize_extracted_text(page.extract_text(visitor_text=visit if collect else None) or "")
                if collect:
                    links.extend(_page_links(page, positioned))
                total_chars += len(page_text)
                if total_chars > self._max_text_chars:
                    raise DocumentParseLimitExceededError(
                        "PDF exceeds the configured extracted-text limit"
                    )
                segments.append(
                    SourceSegment(
                        text=page_text,
                        location=SourceLocation(kind="pdf_page", page_number=index),
                    )
                )
        except LimitReachedError:
            raise DocumentParseLimitExceededError(
                "PDF exceeds a configured parsing resource limit"
            ) from None
        except (PyPdfError, ValueError, OSError, EOFError, KeyError):
            raise MalformedDocumentError("PDF document could not be parsed") from None

        text = "\n\n".join(segment.text for segment in segments if segment.text)
        warnings = () if text else ("no_extractable_text",)
        return ParsedResume(
            document_id=verified.document_id,
            source_file_hash=verified.file_hash,
            document_format="pdf",
            extracted_text=text,
            source_segments=tuple(segments),
            parser_id=f"pypdf/{pypdf_version}",
            warnings=warnings,
            source_links=tuple(links[:100]),
        )

    def _parse_docx(self, verified: VerifiedDocument) -> ParsedResume:
        stream = verified.stream
        try:
            with zipfile.ZipFile(stream) as package:
                entries = package.infolist()
                if len(entries) > self._max_package_entries:
                    raise DocumentParseLimitExceededError(
                        "DOCX exceeds the configured package-entry limit"
                    )
                if any(entry.flag_bits & 0x1 for entry in entries):
                    raise EncryptedDocumentError("Encrypted DOCX packages cannot be parsed")
                uncompressed_bytes = sum(entry.file_size for entry in entries)
                if uncompressed_bytes > self._max_uncompressed_bytes:
                    raise DocumentParseLimitExceededError(
                        "DOCX exceeds the configured uncompressed-content limit"
                    )
                if "word/document.xml" not in package.namelist():
                    raise MalformedDocumentError("DOCX document body is missing")

            stream.seek(0)
            document = open_docx(stream)
            segments: list[SourceSegment] = []
            links = []

            def collect_links(paragraph):
                if self._include_links and len(links) < 100:
                    links.extend((link.url, paragraph.text[:400]) for link in paragraph.hyperlinks[:100]
                                 if link.url and len(link.url) <= 600)

            total_chars = 0
            for block_index, block in enumerate(document.iter_inner_content()):
                if block.__class__.__name__ == "Paragraph":
                    collect_links(block)
                    text = self._paragraph_text(block)
                    if text:
                        total_chars += len(text)
                        if total_chars > self._max_text_chars:
                            raise DocumentParseLimitExceededError(
                                "DOCX exceeds the configured extracted-text limit"
                            )
                        segments.append(
                            SourceSegment(
                                text=text,
                                location=SourceLocation(
                                    kind="docx_paragraph", block_index=block_index
                                ),
                            )
                        )
                else:
                    for row_index, row in enumerate(block.rows):
                        seen_cells: set[int] = set()
                        for cell_index, cell in enumerate(row.cells):
                            identity = id(cell._tc)
                            if identity in seen_cells:
                                continue
                            seen_cells.add(identity)
                            for paragraph in cell.paragraphs:
                                collect_links(paragraph)
                            text = normalize_extracted_text(
                                "\n".join(self._paragraph_text(p) for p in cell.paragraphs)
                            )
                            if not text:
                                continue
                            total_chars += len(text)
                            if total_chars > self._max_text_chars:
                                raise DocumentParseLimitExceededError(
                                    "DOCX exceeds the configured extracted-text limit"
                                )
                            segments.append(
                                SourceSegment(
                                    text=text,
                                    location=SourceLocation(
                                        kind="docx_table_cell",
                                        block_index=block_index,
                                        row_index=row_index,
                                        cell_index=cell_index,
                                    ),
                                )
                            )
        except (
            zipfile.BadZipFile,
            PackageNotFoundError,
            OpcError,
            XMLSyntaxError,
            ValueError,
            OSError,
            KeyError,
        ):
            raise MalformedDocumentError("DOCX document could not be parsed") from None

        text = "\n\n".join(segment.text for segment in segments)
        warnings = () if text else ("no_extractable_text",)
        return ParsedResume(
            document_id=verified.document_id,
            source_file_hash=verified.file_hash,
            document_format="docx",
            source_links=tuple(links[:100]),
            extracted_text=text,
            source_segments=tuple(segments),
            parser_id=f"python-docx/{docx_version}",
            warnings=warnings,
        )

    @staticmethod
    def _paragraph_text(paragraph: object) -> str:
        chunks: list[str] = []
        paragraph_xml = paragraph._p
        for element in paragraph_xml.iter():
            if element.tag == qn("w:t") and element.text:
                chunks.append(element.text)
            elif element.tag in {qn("w:tab"), qn("w:br"), qn("w:cr")}:
                chunks.append("\t" if element.tag == qn("w:tab") else "\n")
        visible_text = normalize_extracted_text("".join(chunks))

        # Preserve external hyperlink targets as text only; never fetch them.
        links: list[str] = []
        for hyperlink in paragraph_xml.iter(qn("w:hyperlink")):
            relationship_id = hyperlink.get(qn("r:id"))
            relationship = paragraph.part.rels.get(relationship_id) if relationship_id else None
            if relationship is not None and relationship.is_external:
                target = relationship.target_ref
                if target and target not in visible_text and target not in links:
                    links.append(target)
        if links:
            visible_text = "\n".join(part for part in (visible_text, *links) if part)
        return visible_text
