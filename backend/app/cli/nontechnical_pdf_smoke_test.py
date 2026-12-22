"""Synthetic non-technical PDF extraction diagnostics; never reads real resumes."""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from io import BytesIO
from uuid import uuid4

from pypdf import PdfReader, PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from app.core.config import Settings, settings
from app.llm.interface import ModelCallError
from app.llm.openai_compatible import OpenAICompatibleStructuredModel
from app.services.candidate_fact_extraction import CandidateFactExtractionError, CandidateFactExtractionService
from app.services.document_reading import VerifiedDocument
from app.services.resume_parsing import ResumeParsingService


def synthetic_pdf() -> bytes:
    writer = PdfWriter()
    page = writer.add_blank_page(width=612, height=792)
    font = DictionaryObject({
        NameObject("/Type"): NameObject("/Font"), NameObject("/Subtype"): NameObject("/Type1"),
        NameObject("/BaseFont"): NameObject("/Helvetica"),
    })
    page[NameObject("/Resources")] = DictionaryObject({
        NameObject("/Font"): DictionaryObject({NameObject("/F1"): writer._add_object(font)}),
    })
    lines = [
        (45, 745, "Morgan Example | morgan@example.invalid"),
        (45, 710, "Sales Order Coordinator"),
        (45, 690, "Seven years of experience at Example Pharma Ltd."),
        (45, 670, "Processed orders and coordinated customer enquiries."),
        (45, 635, "Career objective: seek customer support or telecalling work."),
        (45, 585, "Education"),
        (45, 565, "Bachelor of Arts - Example University"),
        (45, 545, "Higher Secondary - Example School"),
        (45, 525, "Secondary - Example School"),
        (320, 585, "Computer qualification"),
        (320, 565, "Diploma in Computer Applications"),
        (320, 525, "Languages: English and Hindi"),
    ]
    commands = ["BT /F1 11 Tf"]
    for x, y, line in lines:
        escaped = line.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        commands.append(f"1 0 0 1 {x} {y} Tm ({escaped}) Tj")
    commands.append("ET")
    stream = DecodedStreamObject()
    stream.set_data("\n".join(commands).encode("ascii"))
    page[NameObject("/Contents")] = writer._add_object(stream)
    output = BytesIO()
    writer.write(output)
    return output.getvalue()


class ObservedModel:
    def __init__(self, model):
        self.model = model
        self.requires_external_processing = model.requires_external_processing
        self.outcome = "not_called"
        self.proposed = None

    def invoke_structured(self, **kwargs):
        try:
            result = self.model.invoke_structured(**kwargs)
        except ModelCallError:
            self.outcome = "provider_error"
            raise
        self.outcome = "returned"
        data = result.model_dump(mode="json") if hasattr(result, "model_dump") else result
        if isinstance(data, dict) and isinstance(data.get("facts"), list):
            self.proposed = len(data["facts"])
        return result


def diagnose(model, config: Settings, *, authorized: bool) -> dict[str, object]:
    content = synthetic_pdf()
    stream = BytesIO(content)
    verified = VerifiedDocument(
        document_id=uuid4(), mime_type="application/pdf",
        file_hash=hashlib.sha256(content).hexdigest(), size=len(content), _spool=stream,
    )
    report: dict[str, object] = {
        "parser": None, "pages": len(PdfReader(BytesIO(content)).pages),
        "characters": 0, "segments": 0, "provider_outcome": "not_called",
        "proposed_facts": None, "validated_facts": 0, "stage": "parser",
        "token_usage": None,
    }
    observed = ObservedModel(model)
    try:
        parsed = ResumeParsingService().parse_verified(verified)
        report.update(parser=parsed.parser_id, characters=len(parsed.extracted_text),
                      segments=len(parsed.source_segments), stage="extraction")
        result = CandidateFactExtractionService(observed, config=config).extract(
            parsed, external_processing_authorized=authorized,
        )
        report["validated_facts"] = len(result.facts)
        report["stage"] = "completed" if result.facts else "empty_result"
    except (CandidateFactExtractionError, ModelCallError) as error:
        report["stage"] = type(error).__name__
    finally:
        stream.close()
        report["provider_outcome"] = observed.outcome
        report["proposed_facts"] = observed.proposed
        report["token_usage"] = getattr(model, "last_token_usage", None)
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--authorize-external-processing", action="store_true")
    args = parser.parse_args()
    if not args.authorize_external_processing or not settings.llm_external_processing_enabled:
        print("Explicit authorization and LLM_EXTERNAL_PROCESSING_ENABLED=true are required.", file=sys.stderr)
        return 1
    try:
        model = OpenAICompatibleStructuredModel(settings)
        report = diagnose(model, settings, authorized=True)
    except (ValueError, OSError):
        print("Synthetic diagnostic could not start; verify configuration.", file=sys.stderr)
        return 1
    print(json.dumps(report, indent=2))
    return 0 if report["stage"] == "completed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
