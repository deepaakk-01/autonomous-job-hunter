"""Local, read-only draft previews. Never creates an application or sends data."""
from app.services.application_tailoring import candidate_concepts, concepts, tailored_rows
from app.services.bulk_review_pdf import preview_hash

LIMIT = 5


def preview_batch(profile, cards, keys):
    drafts, skipped = [], []
    for key in dict.fromkeys(keys):
        card = cards.get(key)
        if not card:
            skipped.append({"key": key, "reason": "This listing is no longer in your current results."})
            continue
        if card.get("selected") not in {None, "", "removed"}:
            skipped.append({"key": key, "reason": "Already in Applications. Review its existing package instead."})
            continue
        if card.get("status") not in {"verified_open", "unverified"}:
            skipped.append({"key": key, "reason": "This listing is no longer available for drafting."})
            continue
        title, employer, description = card.get("title"), card.get("employer"), (card.get("description") or "")
        if not title or not employer or not description.strip():
            skipped.append({"key": key, "reason": "The listing did not provide enough role or employer details."})
            continue
        if not profile.name:
            skipped.append({"key": key, "reason": "Your current resume needs a readable name before drafting."})
            continue
        relevance = candidate_concepts(profile) & concepts(description)
        resume, letter = tailored_rows(profile, title=title, company=employer, relevance=relevance,
                                      compact=1, description=description, evidence_only=True)
        # These are a worksheet, not the actual employer form. Unknown answers stay blank.
        answers = [
            {"label": "Full name", "value": profile.name},
            {"label": "Email", "value": profile.email},
            {"label": "Phone", "value": profile.phone},
            {"label": "Current city", "value": profile.location},
            {"label": "Available start date", "value": ""},
            {"label": "Salary or stipend expectation (only if asked)", "value": ""},
            {"label": "Employer screening questions and answers (if any)", "value": ""},
        ]
        drafts.append({"key": key, "title": title, "employer": employer, "location": card.get("location"),
                       "needs_manual_check": card["status"] != "verified_open",
                       "resume_text": "\n".join(row.text for row in resume),
                       "cover_letter_text": "\n\n".join(row.text for row in letter), "answers": answers})
    return {"drafts": [{**draft, "preview_hash": preview_hash(draft)} for draft in drafts], "skipped": skipped}
