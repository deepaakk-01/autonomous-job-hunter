"""Read-time context derived from confirmed employment records."""

import calendar
import re
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, date, datetime

_MONTHS = {name.casefold(): number for number in range(1, 13)
           for name in (calendar.month_name[number], calendar.month_abbr[number])}
_MONTHS["sept"] = 9
_DATE = r"(?:\d{4}-\d{2}(?:-\d{2})?|(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|Aug(?:ust)?|Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)\.?\s+\d{4})"
_PERIOD = re.compile(rf"(?<![\w-])({_DATE})(?:\s*(?:–|—)\s*|\s+(?:to|-)\s+|\s*-\s*(?=present\b))"
                     rf"({_DATE}|present|current|now)(?![\w-])", re.I)
_START = re.compile(rf"(?:employment )?start(?: date)?\s*:\s*({_DATE})", re.I)
_END = re.compile(rf"(?:employment )?end(?: date)?\s*:\s*({_DATE}|present|current|now)", re.I)
_TOTAL = re.compile(r"(?:(?:total professional (?:employment |work )?experience\s*:\s*)"
                    r"(?P<prefix>\d{1,2}\s+years?(?:\s+(?:and\s+)?\d{1,2}\s+months?)?|\d{1,3}\s+months?)"
                    r"|(?P<suffix>\d{1,2}\s+years?(?:\s+(?:and\s+)?\d{1,2}\s+months?)?|\d{1,3}\s+months?)"
                    r"\s+of total professional (?:employment |work )?experience)[.!]?", re.I)
_ZERO = re.compile(r"no professional (?:employment|(?:work )?experience)[.!]?", re.I)
_DURATION = re.compile(r"(?:duration\s*:\s*)?(\d{1,2}\s+years?(?:\s+(?:and\s+)?\d{1,2}\s+months?)?|\d{1,3}\s+months?)[.!]?", re.I)
_INTERNSHIP = re.compile(r"\b(?:intern|internship)\b", re.I)
_FREELANCE = re.compile(r"\b(?:freelance|freelancer|self[- ]employed)\b", re.I)
_PROJECT = re.compile(r"^(?:academic|personal|coursework|university) project\b", re.I)


@dataclass(frozen=True)
class EmploymentPeriod:
    fact_id: str
    kind: str
    source_range: str | None
    full_months: int | None
    stated_months: int | None
    current: bool


@dataclass(frozen=True)
class ExperienceSummary:
    as_of: date
    professional_months: int | None
    internship_months: int | None
    explicitly_reported_total_months: int | None
    undated_professional_records: int
    periods: tuple[EmploymentPeriod, ...]


def _date(value: str) -> tuple[date, bool]:
    if value[0].isdigit():
        has_day = len(value) == 10
        return date.fromisoformat(value if has_day else value + "-01"), has_day
    month, year = value.casefold().replace(".", "").split()
    return date(int(year), _MONTHS[month], 1), False


def _month(day: date) -> int:
    return day.year * 12 + day.month - 1


def _bounds(match: re.Match[str], as_of: date) -> tuple[int, int] | None:
    try:
        start, explicit_start_day = _date(match[1])
        if match[2].casefold() in {"present", "current", "now"}:
            end, explicit_end_day = as_of, True
        else:
            end, explicit_end_day = _date(match[2])
        if end < start or end > as_of:
            return None
    except ValueError:
        return None
    first = _month(start) + int(explicit_start_day and start.day != 1)
    # Count only closed calendar months, including a month-precision end.
    stop = _month(end) + int(not explicit_end_day or end.day == calendar.monthrange(end.year, end.month)[1])
    return first, max(first, min(stop, _month(as_of)))


def _total_months(intervals: list[tuple[int, int]]) -> int | None:
    if not intervals:
        return None
    stop = total = 0
    for start, end in sorted(intervals):
        total += max(0, end - max(start, stop))
        stop = max(stop, end)
    return total


def _duration_months(amount: str) -> int:
    years = re.search(r"(\d+)\s+year", amount, re.I)
    months = re.search(r"(\d+)\s+month", amount, re.I)
    return 12 * (int(years[1]) if years else 0) + (int(months[1]) if months else 0)


def summarize_experience(records: Iterable[tuple[str, object]], *, as_of: date | None = None) -> ExperienceSummary:
    today = as_of or datetime.now(UTC).date()
    professional, internships, periods = [], [], []
    totals: set[int] = set()
    undated = 0
    for fact_id, value in records:
        if not isinstance(value, dict) or not isinstance(summary := value.get("summary"), str):
            continue
        if _PROJECT.search(summary.strip()):
            continue
        details = value.get("details", [])
        lines = [summary, *(line for line in details if isinstance(line, str))] if isinstance(details, list) else [summary]
        total_only = False
        for index, line in enumerate(lines):
            total = _TOTAL.fullmatch(line.strip())
            if total:
                totals.add(_duration_months(total["prefix"] or total["suffix"]))
            elif _ZERO.fullmatch(line.strip()):
                totals.add(0)
            else:
                continue
            total_only |= index == 0
        if total_only:
            continue
        kind = "internship" if _INTERNSHIP.search(summary) else "freelance" if _FREELANCE.search(summary) else "employment"
        ranges = {tuple(part.casefold() for part in match.groups()): match for line in lines for match in _PERIOD.finditer(line)}
        starts = {match[1] for line in lines if (match := _START.fullmatch(line.strip()))}
        ends = {match[1] for line in lines if (match := _END.fullmatch(line.strip()))}
        if len(starts) == len(ends) == 1:
            paired = _PERIOD.fullmatch(f"{next(iter(starts))} – {next(iter(ends))}")
            if paired is not None:
                ranges.setdefault(tuple(part.casefold() for part in paired.groups()), paired)
        match = next(iter(ranges.values())) if len(ranges) == 1 and len(starts) <= 1 and len(ends) <= 1 else None
        bounds = _bounds(match, today) if match else None
        if bounds is not None:
            (internships if kind == "internship" else professional).append(bounds)
        elif kind != "internship":
            undated += 1
        stated = {_duration_months(duration[1]) for line in lines if (duration := _DURATION.fullmatch(line.strip()))}
        periods.append(EmploymentPeriod(fact_id, kind, match[0] if match else None,
                                        bounds[1] - bounds[0] if bounds else None,
                                        next(iter(stated)) if len(stated) == 1 else None,
                                        bool(bounds and match[2].casefold() in {"present", "current", "now"})))

    reported = next(iter(totals)) if len(totals) == 1 else None
    if reported == 0 and (professional or undated):
        reported = None
    return ExperienceSummary(today, _total_months(professional), _total_months(internships), reported, undated, tuple(periods))
