# Resume Parsing Foundation

The parser deterministically extracts text from a candidate-owned PDF or DOCX after `DocumentReadingService` verifies the stored bytes. It never opens a filesystem path. `ResumeParsingService.parse_document(session, candidate_id=..., document_id=...)` performs the candidate-scoped read and closes the verified content spool whether parsing succeeds or raises. Internal consumers may instead call `parse_verified()` while holding the verified-document context manager.

## Output and provenance

`ParsedResume` contains the source `document_id`, verified SHA-256, format, normalized extracted text, parser identifier/version, warnings, and ordered `SourceSegment` values. PDF segment locations use one-based page numbers. DOCX locations use document block indexes and, for table cells, row and cell indexes. DOCX pagination is not reported because reliable pagination is unavailable from the source package. Warnings are non-sensitive codes; image-only or otherwise text-empty documents return `no_extractable_text` and an empty string. No OCR is performed.

Text uses Unicode NFC normalization, normalized line endings, normalized nonbreaking spaces, and collapsed horizontal whitespace while preserving meaningful line and paragraph breaks. DOCX body paragraphs and table cells are emitted in document order where available; visible text and external hyperlink targets are retained as text, and external references are never fetched.

## Parser dependencies and resource safeguards

The implementation uses `pypdf` for PDF text extraction and `python-docx` for Office Open XML paragraph/table extraction. Both support the project's declared Python baseline (`>=3.11`); `pypdf` is pure Python. `python-docx` depends on `lxml` for XML parsing. The current project virtual environment is Python 3.15.2. Package metadata supports Python 3.15, but the environment could not reach PyPI during this task, so the dependencies were not installed into that virtual environment and the parser's ordinary pytest run remains pending a successful installation.

The following values are configurable local-development safeguards, not approved product-level document policies:

| Environment variable | Default | Purpose |
| --- | ---: | --- |
| `RESUME_PARSE_MAX_PAGES` | 250 | Maximum PDF page count |
| `RESUME_PARSE_MAX_UNCOMPRESSED_BYTES` | 52,428,800 | Maximum total DOCX ZIP uncompressed size and pypdf decoded stream/work limit |
| `RESUME_PARSE_MAX_PACKAGE_ENTRIES` | 4,096 | Maximum DOCX ZIP entry count |
| `RESUME_PARSE_MAX_TEXT_CHARS` | 2,000,000 | Maximum extracted text length |

The existing verified reader also applies `RESUME_UPLOAD_MAX_BYTES` while reading stored bytes. The parser rejects encrypted PDFs and encrypted DOCX ZIP entries; it does not attempt password recovery. Corrupt or unsupported content raises safe internal exceptions without including resume text or storage paths. Parsing does not execute macros or scripts and does not access external relationships. Parsing remains an in-process operation; deployments must impose worker-level CPU, memory, and execution-time limits appropriate to their environment.

## Parse-run persistence decision

`resume_parse_run` now persists one parsing-and-extraction attempt. The approved lifecycle is `started` followed by `completed`, `failed`, or `interrupted`. Terminal attempts remain historical. A completed source is reused; failed and interrupted retries create new IDs. Admission and final persistence use short transactions, while parsing and extraction run outside the admission transaction. The parser itself remains deterministic and does not write to the database.

The approved persistence path stores validated fact excerpts and PDF page numbers, not complete parsed text or request-local segment IDs. Errors store safe codes without resume or provider content. Runtime writes are limited to starting a run and transitioning it to a terminal state. The D-22 retention and data-erasure policy remains unresolved for production.

## Next fact-extraction stage

The fact-extraction stage receives `ParsedResume.extracted_text` together with `source_segments` and their locations, using only the verified result returned by this service. Proposed facts retain validated quotations and source references before persistence. This parser does not infer facts, persist extracted output, or send documents to an external provider.
