"""Run one explicitly authorized provider call on an in-memory synthetic profile."""
from __future__ import annotations

import argparse
import json
import sys
import time

from app.agents.role_inference import Outcome, RoleInferenceService, synthetic_snapshot
from app.core.config import settings
from app.llm.openai_compatible import OpenAICompatibleStructuredModel


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--authorize-external-processing", action="store_true",
        help="Authorize one synthetic provider request. Verify routing and cost before using this flag.",
    )
    arguments = parser.parse_args(argv)
    if not arguments.authorize_external_processing or not settings.llm_external_processing_enabled:
        print(
            "Set LLM_EXTERNAL_PROCESSING_ENABLED=true and pass --authorize-external-processing.",
            file=sys.stderr,
        )
        return 1
    try:
        model = OpenAICompatibleStructuredModel(settings)
    except ValueError:
        print("Configure LLM_PROVIDER, LLM_PROVIDER_BASE_URL, LLM_MODEL_ID and LLM_API_KEY.", file=sys.stderr)
        return 1

    started = time.perf_counter()
    result = RoleInferenceService(model, lambda _: None).infer_synthetic(
        authorize_external_processing=True,
    )
    print(f"Outcome: {result.outcome}; attempts: {result.attempts}; elapsed: {time.perf_counter() - started:.2f}s")
    print(f"Reported tokens: {model.last_token_usage or 'unavailable'}")
    if result.outcome != Outcome.COMPLETED:
        return 1

    refs = {fact.fact_id: f"F{index}" for index, fact in enumerate(synthetic_snapshot().facts, 1)}
    roles = [
        {
            "role_title": role.role_title,
            "search_terms": role.suggested_search_terms,
            "reasoning": role.reasoning,
            "confidence": float(role.confidence),
            "evidence": [
                {"fact_ref": refs[item.fact_id], "explanation": item.evidence_reason}
                for item in role.evidence
            ],
        }
        for role in result.roles
    ]
    secret = settings.llm_api_key
    report = json.dumps(roles, ensure_ascii=False, indent=2)
    if secret is not None:
        report = report.replace(secret.get_secret_value(), "[redacted]")
    # Escape control sequences and support terminals with a legacy code page.
    print(report.encode("ascii", "backslashreplace").decode("ascii"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
