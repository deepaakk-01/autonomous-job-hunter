from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from app.agents.job_hunt import SearchRole
from app.integrations.hunt_search_providers import INDEED, JSEARCH, TAVILY
from app.integrations.job_boards import BOARDS, Listing
from app.services.hunt_locations import Region, expand_location
from app.services.hunt_memory import choose_tasks, collect_observations, is_fresh, posting_identity, remembered_identities, scope_key
from app.services.stateful_discovery import _remote_region, cached_planning, provider_waves, reviewed_boards, track_budget
from app.integrations.job_verification import discovered_ats_posting
from app.integrations.job_boards import Board
from app.services.hunt_query_builder import PlannedRole, QueryPlan


def test_location_override_preserves_remote_scope_and_freshness():
    initial = Region("Chandigarh", "IN", ("Chandigarh", "Mohali"))
    moved = Region("Bengaluru", "IN", ("Bengaluru",))
    parameters = dict(version=7, master=uuid4(), roles=("Payroll Analyst",), work_mode="", employment="",
                      relocation="", authorized=(True, True))
    assert scope_key("local", region=initial, **parameters) != scope_key("local", region=moved, **parameters)
    assert scope_key("remote", region=initial, **parameters) == scope_key("remote", region=moved, **parameters)
    now = datetime.now(UTC)
    assert is_fresh({"last_searched": now.isoformat()}, now=now, seconds=900)
    assert not is_fresh({"last_searched": now.isoformat()}, now=now + timedelta(seconds=901), seconds=900)


def test_incremental_rotation_uses_unexplored_terms_and_cursor_within_limits():
    place, roles = Region("Chandigarh", "IN", ("Chandigarh", "Mohali")), (
        SearchRole("Payroll Analyst"), SearchRole("Payroll Specialist"),
    )
    now = datetime.now(UTC)
    first = choose_tasks("local", place, roles, {}, now=now, freshness=900, incremental=False, jsearch=1, tavily=1)
    history = {task.key: {"at": now.isoformat(), "cursor": "page-2" if task.provider == JSEARCH else ""} for task in first}
    more = choose_tasks("local", place, roles, history, now=now, freshness=900, incremental=True, jsearch=2, tavily=2)
    assert len(more) == 4 and all(task.key not in history for task in more)
    assert replace(first[0], cursor="page-2") in more and any(task.provider == TAVILY and task.site for task in more)
    later = choose_tasks("local", place, roles, history, now=now + timedelta(minutes=16), freshness=900,
                         incremental=False, jsearch=1, tavily=1)
    assert len(later) == len(first) and all(task.key not in history for task in later)


def test_same_job_url_from_two_providers_keeps_provenance_without_merging_similar_jobs():
    root = "https://boards.greenhouse.io/airbnb/jobs"
    common = dict(company_name="Airbnb", job_title="Engineer", description="Build software.", retrieved_at=datetime.now(UTC))
    items = collect_observations([
        Listing(**common, source_key=JSEARCH, external_job_id="a", source_url=f"{root}/123?utm_source=ref", discovery_only=True),
        Listing(**common, source_key=TAVILY, external_job_id="b", source_url=f"{root}/123", discovery_only=True),
        Listing(**common, source_key="greenhouse:global:airbnb", external_job_id="123", source_url=f"{root}/123"),
        Listing(**common, source_key="greenhouse:global:airbnb", external_job_id="124", source_url=f"{root}/124"),
    ])
    assert len(items) == 2
    merged = next(item for item in items.values() if len(item["sources"]) == 3)
    assert merged["listing"]["source_key"] == "greenhouse:global:airbnb" and not merged["listing"]["discovery_only"]


def test_remembered_provider_id_preserves_identity_when_noncanonical_source_url_changes():
    item = {"listing": {"source_url": "https://employer.com/jobs/new-url"},
            "aliases": ["vendor:32"], "quality": 2, "sources": []}
    assert remembered_identities({"url-v1:new": item}, {"vendor:32": "url-v1:old"}) == {"url-v1:old": item}
    assert remembered_identities({"posting-v1:official": item}, {"vendor:32": "url-v1:old"}) == {"posting-v1:official": item}


def test_default_queries_cover_nearby_and_india_remote_with_independent_allowances():
    now = datetime.now(UTC)
    active = ["local", "remote"]
    local = Region("Chandigarh, India", "IN", ("Chandigarh", "Mohali"))
    remote = _remote_region("India")
    assert remote.label == "India" and remote.country == "IN"
    tasks = [
        item for track, scope in (("local", local), ("remote", remote)) for item in choose_tasks(
            track, scope, (SearchRole("Payroll Analyst"), SearchRole("Payroll Specialist")), {},
            now=now, freshness=900, incremental=False,
            jsearch=track_budget(5, track, active, preferred="local"),
            indeed=track_budget(4, track, active, preferred="remote"), tavily=0)
    ]
    assert len(tasks) == 9 and all(task.window == "week" for task in tasks)
    assert {task.place for task in tasks if task.track == "local"} == {"Chandigarh, India", "Mohali"}
    assert {task.place for task in tasks if task.track == "remote"} == {"India", "worldwide"}
    first, reserve = provider_waves(tasks, jsearch_limit=5, indeed_limit=4, tavily_limit=0)
    assert len(first) + len(reserve) == 9
    assert {task.track for task in first if task.provider == JSEARCH} == set(active)


def test_compatible_successful_role_plan_wins_over_another_tracks_cooldown():
    plan = QueryPlan(roles=[PlannedRole(role_title="Payroll Analyst", priority=1, category="primary",
                                      track="both", evidence=["Payroll"], level="entry-level")])
    now = datetime.now(UTC)
    cached = {"local": {"planning_retry_after": (now+timedelta(minutes=2)).isoformat()},
              "remote": {"plan": plan.model_dump()}}
    assert cached_planning(cached, now=now, authorized=True) == (plan, None, False)


def test_role_families_and_tricity_hubs_survive_small_provider_budgets():
    now = datetime.now(UTC)
    actual = expand_location("Chandigarh, India")
    assert actual.includes("Zerakpur, India") and "Zirakpur" in actual.places
    region = Region(actual.label, actual.country, tuple(
        place for place in actual.places if place in {"Chandigarh", "Mohali", "Panchkula", "Zirakpur"}
    ))
    roles = tuple(PlannedRole(role_title=title, category=category, priority=index, evidence=["Python"],
                              track="both", level="entry-level") for index, (title, category) in enumerate((
        ("Generative AI Engineer", "primary"), ("Machine Learning Engineer", "alternative"),
        ("RAG Developer", "skill"), ("Python Backend Developer", "adjacent"), ("AI/ML Intern", "skill"),
    ), 1))
    options = dict(now=now, freshness=900, jsearch=3, indeed=2, tavily=3, early=True)
    first = choose_tasks("local", region, roles, {}, incremental=False, **options)
    assert {task.place for task in first} == {"Chandigarh, India", "Mohali", "Panchkula", "Zirakpur"}
    assert {task.role for task in first} >= {"AI/ML Intern", "Python Backend Developer", "RAG Developer"}
    history = {task.key: {"at": now.isoformat(), "cursor": "", "role": task.role, "place": task.place,
                          "provider": task.provider} for task in first}
    more = choose_tasks("local", region, roles, history, incremental=True, rotation=1, **options)
    assert len(more) == len(first) and not ({task.key for task in more} & history.keys())


def test_same_vacancy_is_verified_via_a_supported_alternate_application_url():
    board = next(board for board in BOARDS if board.provider == "lever")
    detail = f"https://jobs.lever.co/{board.site}/{uuid4()}"
    job = Listing(source_key=INDEED, external_job_id="presented-by-indeed", job_title="Engineer",
                  company_name=board.company, source_url="https://in.indeed.com/viewjob?jk=e790fe82cc917962",
                  description="Build software.", retrieved_at=datetime.now(UTC),
                  alternate_apply_urls=(detail + "/apply",))
    key, official = posting_identity(job)
    assert key.startswith("posting-v1:") and official.source_url == detail and official.source_key == board.key


def test_indexed_posting_can_resolve_new_supported_ats_identity_but_rejects_conflicting_links():
    identifier = str(uuid4())
    job = Listing(source_key=INDEED, external_job_id="indexed", job_title="Engineer", company_name="New Studio",
                  source_url="https://indeed.com/viewjob?jk=e790fe82cc917962", description="Build software.",
                  alternate_apply_urls=(f"https://jobs.ashbyhq.com/new-studio/{identifier}/application",),
                  retrieved_at=datetime.now(UTC), discovery_only=True)
    board, url, resolved = discovered_ats_posting(job)
    assert board.provider == "ashby" and resolved == identifier and url.endswith(identifier)
    second = "https://jobs.smartrecruiters.com/NewStudio/123456-engineer"
    assert discovered_ats_posting(job.model_copy(update={"alternate_apply_urls": (second,)}))[2] == "123456"
    assert discovered_ats_posting(job.model_copy(update={"alternate_apply_urls": (*job.alternate_apply_urls, second)})) is None


def test_low_yield_catalogs_are_not_repeated_on_incremental_search(monkeypatch):
    poor = Board("greenhouse", "poor", "Poor Yield", india_advertised=True)
    good = Board("lever", "good", "Relevant Employer", india_advertised=True)
    explore = Board("ashby", "new", "Untried Employer", india_advertised=True)
    monkeypatch.setattr("app.services.stateful_discovery.BOARDS", (poor, good, explore))
    local = Region("Chandigarh", "IN", ("Chandigarh", "Mohali"))
    history = {poor.key: {"normalized": 1200, "unrelated": 1180, "outside_scope": 20},
               good.key: {"normalized": 10, "unrelated": 3, "outside_scope": 4}}
    assert reviewed_boards({"local": {"runs": 1, "board_performance": history}}, ["local"],
                           local, _remote_region("India"), 0) == (good,)
    assert reviewed_boards({"local": {"runs": 3, "board_performance": history}}, ["local"],
                           local, _remote_region("India"), 0) == (good, explore)


def test_selected_role_gets_one_slot_per_provider_on_both_tracks():
    now = datetime.now(UTC)
    roles = (
        PlannedRole(role_title="RAG Developer", category="skill", priority=1,
                    track="both", evidence=["Python"], level="entry-level"),
        SearchRole("Machine Learning Engineer"),
    )
    for track, region in (
        ("local", Region("Chandigarh, India", "IN", ("Chandigarh", "Mohali", "Panchkula"))),
        ("remote", _remote_region("India")),
    ):
        tasks = choose_tasks(track, region, roles, {}, now=now, freshness=900, incremental=False,
                             jsearch=1, indeed=1, tavily=1, early=True, preferred_role="Machine Learning Engineer")
        assert {task.provider for task in tasks} == {JSEARCH, INDEED, TAVILY}
        assert all(task.track == track and task.role == "Machine Learning Engineer" for task in tasks)


def test_local_first_wave_covers_resolved_neighbors_without_using_a_fixed_metro():
    resolved = expand_location("Chandigarh, India")
    from app.services.hunt_memory import local_search_hubs
    hubs = local_search_hubs(resolved)
    assert hubs[0] == "Chandigarh, India"
    assert len(hubs) == 3 and set(hubs[1:]) <= set(resolved.places)
    roles = (SearchRole("Generative AI Engineer"), SearchRole("Python Developer"))
    kwargs = dict(now=datetime.now(UTC), freshness=900, incremental=False, early=True)
    tasks = choose_tasks("local", resolved, roles, {}, jsearch=1, indeed=1, tavily=1, **kwargs)
    first, reserve = provider_waves(tasks, jsearch_limit=1, indeed_limit=1, tavily_limit=1, local_hubs=hubs)
    assert {task.place for task in first} == set(hubs)
    assert any(task.place == "Chandigarh, India" and task.role == "Generative AI Engineer" for task in first)
    assert any("Intern" in task.role or "Junior" in task.role for task in first)
    assert not reserve

    tasks = choose_tasks("local", resolved, roles, {}, jsearch=3, indeed=0, tavily=0, **kwargs)
    first, reserve = provider_waves(tasks, jsearch_limit=3, indeed_limit=0, tavily_limit=0, local_hubs=hubs)
    assert {task.place for task in first} == set(hubs)
    assert not reserve

    override = expand_location("Bengaluru, India")
    other_hubs = local_search_hubs(override)
    assert other_hubs[0] == "Bengaluru, India"
    assert len(other_hubs) == 3 and set(other_hubs[1:]) <= set(override.places)
    assert not set(other_hubs) & set(hubs)
    other_tasks = choose_tasks("local", override, roles, {}, jsearch=1, indeed=1, tavily=1, **kwargs)
    assert {item.place for item in other_tasks} == set(other_hubs)
    remote = choose_tasks("remote", _remote_region("India"), roles, {}, jsearch=1, indeed=1, tavily=1, **kwargs)
    assert all(task.place in {"India", "worldwide"} for task in remote)


def test_remote_volume_does_not_prevent_local_backfill():
    from app.integrations.hunt_search_providers import SearchTask
    from app.services.stateful_discovery import backfill_tasks

    local = SearchTask(JSEARCH, "local", "Python Developer Intern", "Mohali", "IN")
    remote = SearchTask(JSEARCH, "remote", "Python Developer Intern", "India", "IN")
    assert not backfill_tasks([local, remote], {}, active_count=50, local_open_count=5, batches=[], expand=True)
    result = backfill_tasks([local, remote], {}, active_count=50, local_open_count=1, batches=[], expand=True)
    assert len(result) == 1 and result[0].track == "local" and result[0].place == "Mohali"


def test_local_search_works_across_professions_and_career_levels():
    from datetime import date
    from app.agents.discovery_terms import match_reason
    from app.agents.job_discovery import plan_terms
    from app.services.candidate_intelligence import ExperienceSummary
    from app.services.candidate_resume import CandidateResume, ResumeEntry
    from app.services.hunt_query_builder import early_career_evidence

    today = date.today()
    unknown = ExperienceSummary(today, None, None, None, 0, ())
    five_years = replace(unknown, professional_months=60)
    student = CandidateResume("Synthetic", internships=[ResumeEntry("Training internship", 1)])
    experienced = CandidateResume("Synthetic", experience=[ResumeEntry("Software Developer", 1)])
    blank = CandidateResume("Synthetic")
    assert early_career_evidence(student, unknown)
    assert not early_career_evidence(experienced, five_years)
    assert not early_career_evidence(blank, unknown)
    assert early_career_evidence(blank, unknown, employment="internship")

    region = expand_location("Bengaluru, India")
    options = dict(now=datetime.now(UTC), freshness=900, incremental=False, jsearch=1, indeed=1, tavily=1)
    for title, early in (
        ("Generative AI Engineer", True), ("Software Developer", False),
        ("Chartered Accountant", False), ("Pharmacist", False), ("Chief Executive Officer", False),
    ):
        roles = (SearchRole(title),)
        tasks = choose_tasks("local", region, roles, {}, early=early, **options)
        if early:
            assert all(title in item.role for item in tasks)
            assert any(item.role == title for item in tasks)
            assert any("Junior" in item.role or "Intern" in item.role for item in tasks)
        else:
            from app.agents.discovery_terms import short_occupation_aliases
            assert all(item.role in {title, *(alias.title() for alias in short_occupation_aliases(title))}
                       for item in tasks)
        assert match_reason(title, "", plan_terms(roles))
    executive = (SearchRole("CEO"),)
    assert match_reason("Chief Executive Officer", "", plan_terms(executive))
    assert not match_reason("Executive Assistant", "", plan_terms(executive))


def test_local_does_not_require_manual_occupation_alias():
    from app.agents.discovery_terms import match_reason
    from app.agents.job_discovery import plan_terms
    from app.services.hunt_memory import local_search_hubs

    roles = (SearchRole("Pharmacy Assistant (entry level)"),)
    region = expand_location("Pune, India")
    tasks = choose_tasks("local", region, roles, {}, now=datetime.now(UTC), freshness=900,
                         incremental=False, early=True, jsearch=4, tavily=0)
    first, _ = provider_waves(tasks, jsearch_limit=4, tavily_limit=0, local_hubs=local_search_hubs(region))
    assert any(task.role == "Pharmacy Assistant" and task.place == "Pune, India" for task in first)
    assert any(task.role == "Pharmacist" and task.place == "Pune, India" for task in first)
    terms = plan_terms(roles)
    assert match_reason("Pharmacist for Hospital Pharmacy", "", terms)
    assert not match_reason("Data Entry Clerk", "", terms)


def test_local_focus_uses_short_titles_and_bounded_source_requests_for_any_metro():
    from app.agents.discovery_terms import compact_internship_titles

    assert compact_internship_titles("Generative AI Engineer") == ("Generative AI Intern", "AI Intern", "GenAI Intern")
    assert compact_internship_titles("Payroll Analyst") == ("Payroll Intern",)
    assert not compact_internship_titles("Team Manager")
    assert not compact_internship_titles("Data Engineer")  # Do not match Data Entry Intern.
    opts = dict(now=datetime.now(UTC), freshness=900, incremental=True, jsearch=6, indeed=4, tavily=8,
                early=False, local_focus=True)
    for city, title in [("Chandigarh, India", "Generative AI Engineer"), ("Bengaluru, India", "Payroll Analyst")]:
        region = expand_location(city)
        tasks = choose_tasks("local", region, (SearchRole(title),), {}, **opts)
        assert len(tasks) <= 18
        assert all(t.track == "local" and t.country == "IN" for t in tasks)
        assert set(compact_internship_titles(title)) & {t.role for t in tasks}
        assert any(t.site in {"linkedin.com", "indeed.com"} for t in tasks)
        if title == "Generative AI Engineer":
            assert len({t.role for t in tasks if t.provider == INDEED}) >= 2


def test_local_index_rotates_distinct_portal_pairs_and_adds_employer_search():
    region = Region("Chandigarh", "IN", ("Chandigarh", "Mohali", "Panchkula"), resolved=True)
    roles = tuple(SearchRole(role) for role in ("Generative AI Engineer", "Machine Learning Engineer", "Python Developer"))
    now = datetime.now(UTC)
    history, pairs = {}, set()
    for rotation in range(4):
        tasks = choose_tasks("local", region, roles, history, now=now, freshness=900,
                             incremental=True, jsearch=0, tavily=8, early=True, local_focus=True,
                             rotation=rotation)
        assert len(tasks) == len({task.key for task in tasks}) == 8
        assert all(task.track == "local" for task in tasks)
        assert any(task.intent == "employer_careers" and "careers hiring in" in task.query for task in tasks)
        assert all(task.key not in history for task in tasks)
        for domain in ("naukri.com", "wellfound.com"):
            chosen = [task for task in tasks if task.site == domain]
            assert len(chosen) == len({task.role for task in chosen}) == len({task.place for task in chosen}) == 2
        pairs.update((task.role, task.place) for task in tasks if task.site in {"wellfound.com", "naukri.com"})
        history.update({task.key: {"at": now.isoformat(), "provider": task.provider} for task in tasks})
    assert {city for _, city in pairs} == set(region.places)
    assert {"GenAI Intern", "AI Intern", "ML Intern", "Python Intern"} <= {role for role, _ in pairs}


def test_local_index_keeps_specialized_non_tech_titles_for_explicit_full_time():
    tasks = choose_tasks("local", expand_location("Pune, India"), (SearchRole("Payroll Analyst"),), {},
                         now=datetime.now(UTC), freshness=900, incremental=True, jsearch=0, tavily=8,
                         local_focus=True, employment="full-time")
    assert any(task.intent == "employer_careers" and "Payroll Analyst" in task.query for task in tasks)
    assert all("Intern" not in task.role for task in tasks)


def test_career_queries_follow_profile_location_and_experience_across_domains():
    now = datetime.now(UTC)
    cases = (
        ("Kolkata", "Generative AI Engineer", "entry-level", "Generative AI Intern"),
        ("Pune", "Payroll Analyst", "mid-level", "Payroll Analyst"),
        ("Bengaluru", "Pharmacist", "entry-level", "Pharmacist"),
        ("Jaipur", "Financial Controller", "senior", "Financial Controller"),
        ("Delhi", "Machine Learning Engineer", "senior", "Machine Learning Engineer"),
    )
    for city, title, level, expected in cases:
        roles = (PlannedRole(role_title=title, level=level, category="primary", priority=1, evidence=[], track="both"),)
        tasks = choose_tasks("local", expand_location(city + ", India"), roles, {}, now=now, freshness=900,
                             incremental=True, early=level == "entry-level", jsearch=0, tavily=8, local_focus=True)
        employer = [task for task in tasks if task.intent]
        assert {task.intent for task in employer} == {"employer_careers", "employer_ats"}
        assert any(task.role == expected and city in task.place for task in employer), (city, expected, employer)
        assert all(task.track == "local" for task in employer)
        if level in {"mid-level", "senior"}:
            assert all("Intern" not in task.role for task in employer)

    remote = choose_tasks("remote", _remote_region("India"), (SearchRole("Payroll Analyst"),), {},
                          now=now, freshness=900, incremental=True, jsearch=0, tavily=8, local_focus=True)
    assert remote and not any(task.intent for task in remote)
