from datetime import UTC, datetime, timedelta
from uuid import uuid4

from app.agents.role_context import CandidateSnapshot
from app.integrations.job_boards import Listing
from app.services.candidate_resume import CandidateResume
from app.services.hunt_shortlist import visible


def test_soft_shortlist_keeps_unverified_leads_and_excludes_confirmed_mismatches():
    now = datetime.now(UTC)

    def row(key, title, location, *, publisher="Indeed", expiry=None):
        listing = Listing(source_key="jsearch", external_job_id=key, job_title=title, company_name="",
                          description="Reconcile payroll for a distributed team.", publisher=publisher,
                          source_url=f"https://indeed.com/viewjob?jk={key}", expires_at=expiry,
                          location_text=location, discovery_only=True, source_work_mode="remote", retrieved_at=now,
                          posted_at=now)
        return {"listing": listing.model_dump(mode="json"), "sources": []}

    snapshot = CandidateSnapshot(uuid4(), uuid4(), 1, ())
    profile = CandidateResume("Candidate", location="Toronto, Canada", skills=[(1, "Payroll")])
    state = {"summary": {"new_keys": ["lead"]}, "states": {"remote": {"jobs": ["lead", "outside", "expired"]}},
             "rows": {"lead": row("lead", "Payroll Analyst", None),
                      "outside": row("outside", "Payroll Lead", "Remote within the US"),
                      "expired": row("expired", "Payroll Assistant", "Remote within Canada", expiry=now-timedelta(seconds=1))}}
    response = visible(state, snapshot, profile, profile.location)
    assert not response["local"] and not response["remote"]
    assert [job["key"] for job in response["unverified_remote"]] == ["lead"]
    assert response["unverified_remote"][0]["new"] and response["unverified_remote"][0]["status"] == "unverified"
    assert response["unverified_remote"][0]["limitations"]


def test_one_to_three_year_roles_stay_discoverable_and_unknown_remote_eligibility_stays_a_lead():
    now = datetime.now(UTC)
    profile = CandidateResume("Candidate", location="India", skills=[(1, "Payroll")])
    snapshot = CandidateSnapshot(uuid4(), uuid4(), 1, ())
    rows = {}
    for key, location, experience, note in (
        ("one", "Remote", "1–2", "Candidates based in India are welcome."),
        ("two", "Remote within India", "2–3", ""),
        ("senior", "Worldwide remote", "6", ""),
        ("unknown", "Remote", "2–3", ""),
        ("outside", "Remote within Canada", "1–2", ""),
    ):
        job = Listing(source_key="greenhouse:test", external_job_id=key, job_title="Payroll Analyst",
                      company_name=key, source_url=f"https://employer.com/jobs/{key}", posted_at=now,
                      location_text=location, source_work_mode="remote", retrieved_at=now,
                      description=f"Required qualifications\n{experience} years of payroll experience. {note}")
        rows[key] = {"listing": job.model_dump(mode="json"), "sources": [],
                     "check": {"application_status": "open", "at": now.isoformat()}}
    state = {"summary": {"early_career": True}, "states": {"remote": {"jobs": list(rows)}}, "rows": rows}
    response = visible(state, snapshot, profile, profile.location)
    assert [card["key"] for card in response["remote"]] == ["one", "two"]
    assert all(card["match_status"] == "stretch" for card in response["remote"])
    assert [card["key"] for card in response["unverified_remote"]] == ["unknown"]
    assert "2–3 years" in response["remote"][1]["requirements"][0]

    # Unknown experience is not proof of a fresher profile or a senior match.
    neutral = visible({**state, "summary": {}}, snapshot, profile, profile.location)
    senior = next(card for card in neutral["remote"] if card["key"] == "senior")
    assert senior["match_status"] != "strong"


def test_local_entry_role_keeps_priority_over_fresher_generic_lead_without_changing_remote_order():
    now = datetime.now(UTC)
    profile = CandidateResume("Candidate", location="Mohali, India", skills=[(1, "Payroll")])
    snapshot = CandidateSnapshot(uuid4(), uuid4(), 1, ())
    rows = {}
    tracks = {"local": [], "remote": []}
    for track in tracks:
        for junior in (False, True):
            key = f"{track}-{'junior' if junior else 'general'}"
            tracks[track].append(key)
            job = Listing(
                source_key="jsearch", external_job_id=key,
                job_title="Junior Payroll Analyst" if junior else "Payroll Analyst",
                company_name=f"Employer {key}",
                source_url=f"https://www.indeed.com/viewjob?jk={key}",
                description="Work on payroll reconciliation.",
                location_text="Mohali, India" if track == "local" else "Remote within India",
                source_work_mode="on-site" if track == "local" else "remote",
                retrieved_at=now, posted_at=now - timedelta(days=5 if junior else 0),
                discovery_only=True,
            )
            rows[key] = {"listing": job.model_dump(mode="json"), "sources": []}
    result = visible(
        {"summary": {"early_career": True, "nearby": ["Mohali"]},
         "states": {track: {"jobs": keys} for track, keys in tracks.items()}, "rows": rows},
        snapshot, profile, "India",
    )
    assert not result["local"] and not result["remote"]
    assert [card["key"] for card in result["unverified_local"]] == ["local-junior", "local-general"]
    assert [card["key"] for card in result["unverified_remote"]] == ["remote-general", "remote-junior"]

    from app.services.candidate_resume import ResumeEntry

    profile.experience.append(ResumeEntry("Payroll Analyst, 2020 to present", 2))
    experienced = visible(
        {"summary": {"nearby": ["Mohali"]},
         "states": {track: {"jobs": keys} for track, keys in tracks.items()}, "rows": rows},
        snapshot, profile, "India",
    )
    assert [card["key"] for card in experienced["unverified_local"]] == ["local-general", "local-junior"]
