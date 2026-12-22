import io
import zipfile

import pytest

from app.services.resume_upload import (
    EmptyResumeError,
    ResumeTooLargeError,
    UnsupportedResumeTypeError,
    inspect_resume_file,
)


def _docx_bytes() -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr(
            "[Content_Types].xml",
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="xml" ContentType="application/vnd.openxmlformats-'
            'officedocument.wordprocessingml.document.main+xml"/></Types>',
        )
        archive.writestr("word/document.xml", "<document/>")
    return buffer.getvalue()


def test_inspect_accepts_pdf_by_signature() -> None:
    info = inspect_resume_file(io.BytesIO(b"%PDF-1.7 sample"), "resume.pdf", 100)

    assert info.mime_type == "application/pdf"
    assert info.size == len(b"%PDF-1.7 sample")


def test_inspect_accepts_docx_package() -> None:
    contents = _docx_bytes()
    info = inspect_resume_file(io.BytesIO(contents), "resume.docx", len(contents))

    assert info.mime_type == "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    assert info.size == len(contents)


@pytest.mark.parametrize(
    ("contents", "filename"),
    [(b"", "resume.pdf"), (b"not a pdf", "resume.pdf"), (b"%PDF-1.7", "resume.exe")],
)
def test_inspect_rejects_empty_unsupported_or_mismatched_files(
    contents: bytes, filename: str
) -> None:
    expected = EmptyResumeError if not contents else UnsupportedResumeTypeError
    with pytest.raises(expected):
        inspect_resume_file(io.BytesIO(contents), filename, 100)


def test_inspect_enforces_size_limit_and_accepts_exact_limit() -> None:
    contents = b"%PDF-1.7"
    assert inspect_resume_file(io.BytesIO(contents), "resume.pdf", len(contents)).size == len(contents)
    with pytest.raises(ResumeTooLargeError):
        inspect_resume_file(io.BytesIO(contents), "resume.pdf", len(contents) - 1)
