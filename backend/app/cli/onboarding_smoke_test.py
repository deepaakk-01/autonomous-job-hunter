"""Live local HTTP onboarding smoke test using synthetic candidate data only.

Run with ``--acknowledge-persistent-test-records`` only after accepting that
the synthetic account, resume, facts, and reviews remain in the dev database.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path
from uuid import uuid4

from docx import Document


class SmokeFailure(RuntimeError):
    pass


def _request(base: str, path: str, *, method: str = "GET", token: str | None = None,
             payload: object | None = None, file_path: Path | None = None) -> tuple[int, object]:
    headers: dict[str, str] = {}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    data: bytes
    if file_path is not None:
        boundary = f"ajh-{uuid4().hex}"
        headers["Content-Type"] = f"multipart/form-data; boundary={boundary}"
        content = file_path.read_bytes()
        data = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"synthetic_resume.docx\"\r\n"
                "Content-Type: application/vnd.openxmlformats-officedocument.wordprocessingml.document\r\n\r\n").encode() + content + f"\r\n--{boundary}--\r\n".encode()
    elif payload is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(payload).encode()
    else:
        data = b""
    req = urllib.request.Request(base.rstrip("/") + path, data=data or None,
                                 headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=90) as response:
            body = response.read()
            return response.status, json.loads(body) if body else None
    except urllib.error.HTTPError as exc:
        body = exc.read()
        try:
            parsed = json.loads(body) if body else None
        except json.JSONDecodeError:
            parsed = None
        return exc.code, parsed
    except (urllib.error.URLError, TimeoutError, OSError):
        raise SmokeFailure("Could not reach the local API") from None


def _expect(base: str, path: str, expected: int, *, step: str, **kwargs):
    code, result = _request(base, path, **kwargs)
    if code != expected:
        raise SmokeFailure(f"{step}: expected HTTP {expected}, got HTTP {code}: {result!r}")
    print(f"PASS {step}")
    return result


def _corrected_value(fact: dict) -> object:
    kind = fact["fact_type"]
    value = fact["fact_value"]
    if kind in {"technical_skill", "language", "professional_link"} and isinstance(value, str):
        return value + " (synthetic correction)"
    if kind in {"education", "employment_experience", "project", "certification"} and isinstance(value, dict):
        return {"summary": str(value["summary"]) + " (synthetic correction)",
                "details": value["details"]}
    raise SmokeFailure("No fact had a supported value shape for correction")


def run(base: str) -> None:
    started = time.monotonic()
    steps: list[str] = []
    email = f"onboarding-smoke-{uuid4().hex}@example.com"
    password = f"Synthetic-{uuid4().hex}-Password"
    token: str | None = None
    try:
        registration = _expect(base, "/api/v1/auth/register", 201, step="register synthetic candidate",
                               method="POST", payload={"email": email, "password": password})
        steps.append("registration")
        login = _expect(base, "/api/v1/auth/login", 200, step="login synthetic candidate",
                        method="POST", payload={"email": email, "password": password})
        token = login["access_token"]
        _expect(base, "/api/v1/auth/me", 200, step="verify authenticated identity", token=token)
        with tempfile.TemporaryDirectory(prefix="ajh-onboarding-smoke-") as temp:
            resume = Path(temp) / "synthetic_resume.docx"
            doc = Document()
            doc.add_heading("Synthetic Candidate Resume", 0)
            doc.add_paragraph("Alex Example is a fictional software engineer.")
            doc.add_paragraph("Technical skills: Python, PostgreSQL, Docker, React.")
            doc.add_paragraph("Education: Bachelor of Computer Science, Example University, 2022.")
            doc.add_paragraph("Project: Built a fictional task tracking API using FastAPI.")
            doc.add_paragraph("Languages: English and Hindi.")
            doc.save(resume)
            uploaded = _expect(base, "/api/v1/documents/resume", 201, step="upload synthetic DOCX",
                               method="POST", token=token, file_path=resume)
            if uploaded.get("document_status") != "uploaded":
                raise SmokeFailure("upload returned an unexpected document status")
            print("PASS upload reports uploaded status")
            _expect(base, "/api/v1/onboarding/process", 200, step="explicitly authorize processing",
                    method="POST", token=token,
                    payload={"external_processing_authorized": True})
            status = _expect(base, "/api/v1/onboarding/processing", 200,
                             step="retrieve processing status", token=token)
            if status is None or status.get("status") != "completed":
                raise SmokeFailure("processing status is not completed")
            data = _expect(base, "/api/v1/onboarding/facts", 200,
                           step="retrieve facts and evidence", token=token)
            facts = data.get("facts", [])
            eligible = [f for f in facts if f.get("verification_status") == "pending"]
            if len(eligible) < 3:
                raise SmokeFailure(f"live model returned {len(eligible)} eligible pending facts; 3 are required to test confirm, reject, and correct")
            by_category = {category: next((f for f in eligible if f["fact_type"] == category), None)
                           for category in ("technical_skill", "language", "professional_link", "education", "employment_experience", "project", "certification")}
            selected = [f for f in by_category.values() if f]
            confirm_fact, reject_fact = selected[0], selected[1]
            correct_fact = next((f for f in selected[2:] if _is_correctable(f)), None)
            if not correct_fact:
                raise SmokeFailure("live model returned no third fact with a supported correction value shape")
            if not all(f.get("evidence") for f in (confirm_fact, reject_fact, correct_fact)):
                raise SmokeFailure("one of the selected facts has no supporting evidence")
            for fact, action in ((confirm_fact, {"action": "confirm"}), (reject_fact, {"action": "reject"})):
                _expect(base, f"/api/v1/onboarding/facts/{fact['fact_id']}/review", 201,
                        step=f"{action['action']} one fact", method="POST", token=token, payload=action)
            corrected = _expect(base, f"/api/v1/onboarding/facts/{correct_fact['fact_id']}/review", 201,
                                step="correct another fact", method="POST", token=token,
                                payload={"action": "correct", "new_value": _corrected_value(correct_fact)})
            new_id = corrected.get("resulting_fact_id")
            if not new_id:
                raise SmokeFailure("correction response did not include resulting_fact_id")
            facts_after = _expect(base, "/api/v1/onboarding/facts", 200,
                                  step="verify correction remains pending", token=token)["facts"]
            replacement = next((f for f in facts_after if f["fact_id"] == new_id), None)
            if replacement is None or replacement["verification_status"] != "pending":
                raise SmokeFailure("corrected fact was absent or not pending")
            if replacement.get("evidence"):
                raise SmokeFailure("corrected fact unexpectedly inherited evidence")
            print("PASS corrected fact is pending without inherited evidence")
            _expect(base, f"/api/v1/onboarding/facts/{new_id}/review", 201,
                    step="confirm corrected fact", method="POST", token=token,
                    payload={"action": "confirm"})
            progress = _expect(base, "/api/v1/onboarding/progress", 200,
                               step="retrieve review progress", token=token)
            confirmed = _expect(base, "/api/v1/onboarding/confirmed-facts", 200,
                                step="retrieve eligible confirmed facts", token=token)["facts"]
            values = {f["fact_id"]: f for f in confirmed}
            if confirm_fact["fact_id"] not in values or new_id not in values:
                raise SmokeFailure("confirmed facts omitted a confirmed fact")
            if reject_fact["fact_id"] in values or correct_fact["fact_id"] in values:
                raise SmokeFailure("rejected or superseded fact appeared in confirmed facts")
            if any(f["verification_status"] != "confirmed" for f in confirmed):
                raise SmokeFailure("confirmed facts response contains a non-confirmed fact")
            if progress.get("confirmed", 0) < 2 or progress.get("rejected", 0) < 1:
                raise SmokeFailure("review progress did not reflect completed reviews")
            print("PASS confirmed output excludes rejected, pending, and superseded facts")
            duplicate = _expect(base, "/api/v1/onboarding/process", 200,
                                step="repeat processing and reuse completed result",
                                method="POST", token=token,
                                payload={"external_processing_authorized": True})
            if duplicate.get("reused") is not True:
                raise SmokeFailure("completed result was not marked reused")
            print("PASS duplicate processing reused completed result")
            print("PASS temporary DOCX removed")
        print(f"OVERALL PASS; elapsed {time.monotonic() - started:.1f}s")
        print("Persistent synthetic account, document, parse run, facts, evidence, and review records remain in the development database.")
    except SmokeFailure as exc:
        print(f"FAIL {exc}")
        print(f"OVERALL FAIL; elapsed {time.monotonic() - started:.1f}s")
        print("Synthetic rows created before failure remain in the development database.")
        raise SystemExit(1) from None
    finally:
        # Avoid printing or retaining auth data in diagnostics.
        token = None
        password = ""


def _is_correctable(fact: dict) -> bool:
    kind, value = fact.get("fact_type"), fact.get("fact_value")
    return (kind in {"technical_skill", "language", "professional_link"} and isinstance(value, str)) or (
        kind in {"education", "employment_experience", "project", "certification"}
        and isinstance(value, dict) and isinstance(value.get("summary"), str)
        and isinstance(value.get("details"), list)
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    parser.add_argument("--acknowledge-persistent-test-records", action="store_true",
                        help="confirm synthetic account/document/fact/review data will remain in the local development database")
    parser.add_argument("--authorize-live-llm", action="store_true",
                        help="explicitly authorize sending only the generated synthetic resume to the configured provider")
    args = parser.parse_args()
    if not args.acknowledge_persistent_test_records or not args.authorize_live_llm:
        parser.error("both --acknowledge-persistent-test-records and --authorize-live-llm are required")
    if args.base_url.rstrip("/") not in {"http://127.0.0.1:8000", "http://localhost:8000"}:
        parser.error("only the loopback development API is allowed")
    if not os.getenv("LLM_EXTERNAL_PROCESSING_ENABLED", "").lower() == "true":
        parser.error("start the API with LLM_EXTERNAL_PROCESSING_ENABLED=true")
    if not os.getenv("LLM_API_KEY"):
        parser.error("LLM_API_KEY is missing in this smoke-test process")
    run(args.base_url)


if __name__ == "__main__":
    main()
