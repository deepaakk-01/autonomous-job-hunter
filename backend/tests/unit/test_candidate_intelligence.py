from datetime import date

from app.services.candidate_intelligence import summarize_experience


AS_OF = date(2025, 8, 15)


def record(title, *details):
    return {"summary": title, "details": list(details)}


def test_overlapping_software_and_freelance_periods_and_internship_are_not_double_counted():
    summary = summarize_experience([
        ("first", record("Software Engineer", "Jan 2022 – Dec 2023")),
        ("second", record("Freelance Software Engineer", "2023-07 to Present")),
        ("intern", record("Engineering Intern", "Jan 2022 - Mar 2022", "Duration: 3 months")),
        ("project", record("Academic Project", "Jan 2019 - May 2021")),
    ], as_of=AS_OF)
    assert summary.professional_months == 43 and summary.internship_months == 3
    assert [period.kind for period in summary.periods] == ["employment", "freelance", "internship"]
    assert summary.periods[1].current and summary.periods[2].stated_months == 3


def test_missing_partial_and_conflicting_dates_are_unknown_and_explicit_zero_is_distinct():
    absent = summarize_experience([], as_of=AS_OF)
    assert absent.professional_months is None and absent.explicitly_reported_total_months is None
    zero = summarize_experience([("zero", record("No professional employment"))], as_of=AS_OF)
    assert zero.professional_months is None and zero.explicitly_reported_total_months == 0
    positive = summarize_experience([
        ("sales", record("Order Management Specialist", "2020 to 2024", "Duration: 4 years")),
        ("other", record("Coordinator", "Jan 2022 – May 2022", "Jun 2022 – Sep 2022")),
    ], as_of=AS_OF)
    assert positive.professional_months is None and positive.undated_professional_records == 2
    assert positive.periods[0].stated_months == 48


def test_exact_day_boundaries_and_stated_total_are_kept_separate():
    summary = summarize_experience([
        ("dated", record("Sales Coordinator", "Start date: 2024-01-15", "End date: 2024-04-15")),
        ("total", record("Total professional experience: 2 years and 3 months")),
    ], as_of=AS_OF)
    assert summary.professional_months == 2 and summary.explicitly_reported_total_months == 27
