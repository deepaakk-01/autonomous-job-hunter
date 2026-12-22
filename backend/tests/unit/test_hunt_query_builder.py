import json
from contextlib import contextmanager

from app.services.candidate_resume import CandidateResume, ResumeEntry
from app.services.hunt_locations import expand_location
from app.services.hunt_query_builder import build_query_plan
from app.llm.interface import StructuredOutputLimitError


def test_model_plan_uses_bounded_structured_evidence_and_drops_unsupported_roles():
    class Model:
        approved = False

        def invoke_structured(self, **request):
            data = json.loads(request["user_prompt"])
            assert data["roles"] == ["Payroll Analyst"]
            assert not data["professional_history_present"]
            assert "payroll" in request["user_prompt"].lower()
            assert "Ada" not in request["user_prompt"]
            assert "person@example.test" not in request["user_prompt"]
            assert request["max_output_tokens"] == 1800
            return {"roles": [
                {"title": "Payroll Analyst", "category": "primary", "skill_ids": [], "level": "unspecified"},
                {"title": "Senior Surgeon", "category": "adjacent", "skill_ids": [200], "level": "senior"},
            ]}

        def authorize(self):
            self.approved = True

    model = Model()

    class Admission:
        @contextmanager
        def admit(self, scope, *, authorized):
            assert scope == "scope" and authorized
            yield model

    candidate = CandidateResume("Ada Test", email="person@example.test", projects=[ResumeEntry("Payroll", 0)])
    plan, reason = build_query_plan(Admission(), "scope", candidate, ("Payroll Analyst",), authorized=True)
    assert model.approved and reason is None
    assert [role.role_title for role in plan.roles] == ["Payroll Analyst"]
    assert build_query_plan(None, None, candidate, ("Payroll Analyst",), authorized=False)[1] == "authorization_required"


def test_corrective_generation_is_single_and_requires_remaining_admission():
    class Admission:
        calls = 0
        can_correct_output = True

        @contextmanager
        def admit(self, scope, *, authorized):
            yield self

        def invoke_structured(self, **request):
            self.calls += 1
            if self.calls == 2:
                assert "only four" in request["system_prompt"]
            raise StructuredOutputLimitError("private response excluded from diagnostics")

    candidate = CandidateResume("Synthetic")
    admitted = Admission()
    assert build_query_plan(admitted, None, candidate, ("Payroll Analyst",), authorized=True)[1] == "output_limit"
    assert admitted.calls == 2
    blocked = Admission()
    blocked.can_correct_output = False
    assert build_query_plan(blocked, None, candidate, ("Payroll Analyst",), authorized=True)[1] == "output_limit"
    assert blocked.calls == 1


def test_geographic_expansion_uses_real_nearby_places_and_preserves_country():
    chandigarh = expand_location("Chandigarh, India")
    bengaluru = expand_location("Bengaluru", "Chandigarh, India")
    assert chandigarh.resolved and chandigarh.country == "IN"
    assert chandigarh.includes("SAS Nagar") and chandigarh.includes("Panchkula")
    assert bengaluru.resolved and bengaluru.includes("Bangalore")
    assert not bengaluru.includes("Chandigarh")
    toronto = expand_location("Toronto, Canada")
    assert toronto.country == "CA" and toronto.includes("Mississauga")
    assert not expand_location("Made Up Geographic Place").resolved

def test_focused_role_keeps_occupation_and_rejects_transferable_skill_drift():
    from app.services.hunt_query_builder import focused_role_matches

    assert focused_role_matches("Pharmacy Assistant", "Pharmacist Trainee")
    assert focused_role_matches("Pharmacy Assistant", "Pharmacist for Hospital Pharmacy")
    assert not focused_role_matches("Pharmacy Assistant", "Data Entry Clerk")
    assert not focused_role_matches("Pharmacy Inventory Clerk", "Inventory Control Associate")
    assert focused_role_matches("Payroll Analyst", "Junior Payroll Specialist")
    assert not focused_role_matches("Payroll Analyst", "Financial Reconciliation Analyst")
    assert focused_role_matches("Chief Executive Officer", "CEO")


def test_public_ad_titles_keep_occupation_qualifiers_without_seniority_noise():
    from app.services.hunt_query_builder import search_label, _ground_proposals, RoleProposals
    assert search_label("Pharmacy Assistant (entry level)") == "Pharmacy Assistant"
    assert search_label("Medical Records Clerk (Pharmacy)") == "Medical Records Clerk Pharmacy"
    assert search_label("Pharmacy Assistant (a@example.com)") == ""
    proposals = RoleProposals(roles=[
        {"title": "Pharmacist Trainee", "category": "alternative", "level": "entry-level", "skill_ids": []},
        {"title": "Data Entry Clerk", "category": "skill", "level": "entry-level", "skill_ids": [0]},
    ])
    plan = _ground_proposals(proposals, {"roles": ["Pharmacy Assistant"], "skills": ["Excel"],
                                        "professional_history_present": False}, "")
    assert [item.role_title for item in plan.roles] == ["Pharmacist Trainee"]
