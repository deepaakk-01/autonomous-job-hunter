"""Interpret a master resume conservatively, retaining the original text and its provenance."""

from dataclasses import dataclass, field
import re
from urllib.parse import urlsplit

_EMAIL = re.compile(r"(?<![\w.])[A-Z0-9._%+\-]+@[A-Z0-9.\-]+\.[A-Z]{2,}\b", re.I)
_PHONE = re.compile(r"(?<![\w\d])(?:\+\d{1,3}[ .-]?)?(?:\(\d{2,5}\)[ .-]?|\d{2,5}[ .-]?)?\d[\d .-]{6,13}\d\b")
_URL = re.compile(r"(?:https?://|(?:www\.)?(?:github\.com|linkedin\.com)/)[^\s<>]+", re.I)
_BULLET = re.compile(r"^\s*(?:[•●◦▪–—*-]|\d{1,2}\.)\s+")
_ACTION = re.compile(
    r"^(?:built|created|developed|implemented|designed|integrated|led|managed|worked|"
    r"used|reconciled|delivered|automated|deployed|configured|tested|trained|improved|wrote|"
    r"collaborated|supported|prepared|responsible|maintained|enabled|performed|analyzed)\b", re.I,
)
_HEADING_GROUPS = {
    "summary": ("summary", "professional summary", "profile", "about me", "professional profile"),
    "goal": ("objective", "career objective", "career goals"),
    "skills": ("skills", "technical skills", "core competencies", "tools and technologies"),
    "experience": ("experience", "work experience", "professional experience", "employment", "employment history", "work history"),
    "internship": ("internship", "internships", "internship experience"),
    "projects": ("projects", "personal projects", "academic projects", "selected projects", "project experience",
                 "technical projects", "key projects", "projects and achievements", "projects and experience"),
    "education": ("education", "academic background", "educational qualifications"),
    "certifications": ("certifications", "certificates", "certifications and training"),
    "other": ("languages", "awards", "volunteering", "references", "interests", "achievements", "publications"),
}
_HEADINGS = {name: key for key, names in _HEADING_GROUPS.items() for name in names}
_STACK_LABEL = re.compile(r"^(?:technologies|tech stack|tools|stack)\s*:", re.I)
_DEGREE = re.compile(r"^(?:master(?:'?s)?|bachelor(?:'?s)?|associate(?:'?s)?|doctor(?:ate)?|ph\.?d\.?|"
                     r"b\.?c\.?a\.?|m\.?c\.?a\.?|b\.?sc\.?|m\.?sc\.?|b\.?tech\.?|m\.?tech\.?|"
                     r"b\.?e\.?|m\.?e\.?|mba|diploma)\b", re.I)
_EDUCATION_RESULT = re.compile(r"\b(?:19|20)\d{2}\b|\b(?:present|ongoing|expected|cgpa|gpa|percentage)\b|%", re.I)


@dataclass(frozen=True)
class SourceLink:
    url: str
    label: str = ""


@dataclass
class ResumeEntry:
    title: str
    line: int
    details: list[tuple[int, str]] = field(default_factory=list)
    stack: str = ""
    repo: str = ""
    demo: str = ""


@dataclass
class Qualification:
    title: str
    line: int
    metadata: list[str] = field(default_factory=list)


@dataclass
class CandidateResume:
    name: str
    email: str = ""
    phone: str = ""
    location: str = ""
    profiles: dict[str, str] = field(default_factory=dict)
    background: list[tuple[int, str]] = field(default_factory=list)
    goals: list[tuple[int, str]] = field(default_factory=list)
    experience: list[ResumeEntry] = field(default_factory=list)
    internships: list[ResumeEntry] = field(default_factory=list)
    projects: list[ResumeEntry] = field(default_factory=list)
    skills: list[tuple[int, str]] = field(default_factory=list)
    education: list[tuple[int, str]] = field(default_factory=list)
    certifications: list[tuple[int, str]] = field(default_factory=list)

    def documented_projects(self) -> tuple[str, ...]:
        return tuple(" ".join((item.title, item.stack, *(text for _, text in item.details))) for item in self.projects)


def web_url(value: str) -> str:
    value = value.strip().rstrip(".,;)]}")
    if len(value) > 600 or re.search(r"[\x00-\x20\x7f\\\"<>]", value):
        return ""
    if re.match(r"^(?:www\.)?(?:github\.com|linkedin\.com)/", value, re.I):
        value = "https://" + value
    try:
        url = urlsplit(value)
        if (url.scheme not in {"https", "http"} or not url.hostname or "." not in url.hostname
                or url.username is not None or url.password is not None):
            return ""
        return value
    except ValueError:
        return ""


def _github(url: str) -> list[str]:
    parsed = urlsplit(url)
    if parsed.hostname not in {"github.com", "www.github.com"} or parsed.query or parsed.fragment:
        return []
    parts = [piece for piece in parsed.path.split("/") if piece]
    if parts and parts[0].casefold() not in {"orgs", "settings", "topics", "features", "marketplace", "about"}:
        if all(re.fullmatch(r"[a-z0-9_.-]+", part, re.I) for part in parts):
            return parts
    return []


def repository_url(value: str) -> str:
    url = web_url(value)
    return url if url and len(_github(url)) == 2 else ""


def _slug(value: str) -> str:
    return re.sub(r"[^a-z0-9]", "", value.casefold())


def _entries(lines: list[tuple[int, str]], *, projects: bool = False) -> list[ResumeEntry]:
    result: list[ResumeEntry] = []
    title_lines = {
        number for (number, title), (_, next_line) in zip(lines, lines[1:])
        if projects and 1 <= len(title.split()) <= 12 and not _BULLET.match(title)
        and not _ACTION.match(title) and title[-1] not in ".,;|"
        and not re.match(r"(?:technologies|tech stack|tools|stack)\s*:", title, re.I)
        and (" | " in next_line or re.match(r"(?:technologies|tech stack|tools|stack)\s*:", next_line, re.I))
    }
    stack_continues = False
    for number, raw in lines:
        line = _BULLET.sub("", raw).strip()
        urls = [web_url(item) for item in _URL.findall(line)]
        clean = _URL.sub("", line).strip(" |-")
        repo = next((url for url in urls if url and len(_github(url)) == 2), "")
        demo = next((url for url in urls if url and not _github(url)), "") if re.search(
            r"\b(?:live demo|demo|live site)\b", clean, re.I) else ""
        if not clean or clean.casefold().rstrip(":").strip() in {
            "github", "github repository", "source code", "repo", "repository", "demo", "live demo", "live site",
        }:
            if result and repo:
                result[-1].repo = repo if not result[-1].repo or result[-1].repo == repo else ""
            if projects and result and demo and not result[-1].demo:
                result[-1].demo = demo
            continue
        title_and_stack = re.split(r"\s+\|\s+", clean, maxsplit=1)
        if (not result or number in title_lines or (not title_lines and not _BULLET.match(raw) and len(clean) <= 135
                           and not _ACTION.match(clean) and clean[-1] not in ".;"
                           and not re.search(r"\b(?:19|20)\d{2}\b", clean)
                           and not re.match(r"(?:technologies|tech stack|tools|stack)\s*:", clean, re.I))):
            result.append(ResumeEntry(title_and_stack[0], number, stack=title_and_stack[1] if len(title_and_stack) > 1 else "",
                                      repo=repo, demo=demo if projects else ""))
            stack_continues = bool(result[-1].stack) and raw.rstrip().endswith(("|", ","))
        elif _STACK_LABEL.match(clean):
            result[-1].stack = clean.split(":", 1)[1].strip()
            stack_continues = raw.rstrip().endswith(("|", ","))
        elif projects and not result[-1].details and " | " in raw:
            result[-1].stack = clean
            stack_continues = raw.rstrip().endswith(("|", ","))
        elif projects and stack_continues and not _BULLET.match(raw) and not _ACTION.match(clean) and len(clean) <= 90:
            result[-1].stack += " | " + clean
            stack_continues = raw.rstrip().endswith(("|", ","))
        elif (projects and result[-1].details and not _BULLET.match(raw) and not _ACTION.match(clean)
              and not result[-1].details[-1][1].endswith((".", "!", "?"))):
            origin, previous = result[-1].details[-1]
            result[-1].details[-1] = (origin, f"{previous} {clean}")
        else:
            stack_continues = False
            result[-1].details.append((number, clean))
            if repo and not result[-1].repo:
                result[-1].repo = repo
    return result


def qualifications(lines: list[tuple[int, str]]) -> list[Qualification]:
    """Keep complete degree records, including degrees after wrapped metadata."""
    records: list[Qualification] = []
    for number, value in lines:
        if _DEGREE.match(value):
            records.append(Qualification(value, number))
        elif records and (len(records[-1].metadata) < 5 and
                          (not any(_EDUCATION_RESULT.search(part) for part in records[-1].metadata)
                           or _EDUCATION_RESULT.search(value))):
            records[-1].metadata.append(value)
    return records or [Qualification(value, number) for number, value in lines]


def candidate_resume(text: str, source_links: tuple[SourceLink, ...] = ()) -> CandidateResume:
    groups: dict[str, list[tuple[int, str]]] = {"header": []}
    current = "header"
    for line_number, raw in enumerate(text.replace("\x7f", "").splitlines(), start=1):
        line = raw.strip()
        if not line:
            continue
        label = line.casefold().rstrip(":").strip()
        heading = _HEADINGS.get(label)
        if (heading is None and "projects" not in groups and len(label) <= 45
                and re.search(r"\bprojects\b", label) and len(label.split()) <= 6
                and (line.isupper() or re.fullmatch(r"projects\s*[(&/|+].*", label))):
            heading = "projects"
        if heading:
            current = heading
        else:
            groups.setdefault(current, []).append((line_number, line))
    header = [line for _, line in groups["header"]]
    contact = " ".join(header[:8])
    email, phone = _EMAIL.search(contact), _PHONE.search(contact)
    name = next((line for line in header[:3] if len(line.split()) in range(2, 7)
                 and len(line) <= 76 and all(char.isalpha() or char in " .'-’" for char in line)), "")
    location = next((line.split(":", 1)[1].strip() for line in header if line.casefold().startswith(
        ("location:", "based in:")
    )), "")
    if not location:
        location = next((line for line in header[:6] if re.fullmatch(
            r"[^\W\d_][\w .'-]{1,36},\s*[^\W\d_][\w .'-]{1,50}", line)), "")
    profile = CandidateResume(name=name, email=email[0] if email else "", phone=phone[0].strip() if phone else "",
                              location=location)
    for group, attr in (("summary", "background"), ("goal", "goals"), ("skills", "skills"),
                        ("education", "education"), ("certifications", "certifications")):
        setattr(profile, attr, groups.get(group, []))
    work = _entries(groups.get("experience", []))
    profile.experience = [item for item in work if not re.search(r"\bintern(?:ship)?\b", item.title, re.I)]
    profile.internships = [item for item in work if re.search(r"\bintern(?:ship)?\b", item.title, re.I)]
    profile.internships.extend(_entries(groups.get("internship", [])))
    profile.projects = _entries(groups.get("projects", []), projects=True)
    annotated = [*source_links, *(SourceLink(item) for item in _URL.findall(contact))]
    for link in annotated:
        url = web_url(link.url)
        if not url:
            continue
        parsed = urlsplit(url)
        parts = _github(url)
        if len(parts) == 1:
            profile.profiles.setdefault("GitHub", url)
        elif len(parts) == 2:
            label = _slug(link.label)
            slug = _slug(parts[1].removesuffix(".git"))
            matches = [project for project in profile.projects if len(_slug(project.title)) >= 5 and
                       (_slug(project.title) in label or _slug(project.title) == slug)]
            if len(matches) == 1 and not matches[0].repo:
                matches[0].repo = url
        elif parsed.hostname in {"linkedin.com", "www.linkedin.com"} and parsed.path.startswith("/in/"):
            profile.profiles.setdefault("LinkedIn", url)
        elif re.search(r"\b(?:demo|live site|live project)\b", link.label, re.I):
            matches = [project for project in profile.projects if len(_slug(project.title)) >= 5
                       and _slug(project.title) in _slug(link.label)]
            if len(matches) == 1 and not matches[0].demo:
                matches[0].demo = url
        elif re.search(r"\b(?:portfolio|personal website)\b", link.label, re.I) or any(
            url in line and re.search(r"\b(?:portfolio|website)\b", line, re.I) for line in header
        ):
            profile.profiles.setdefault("Portfolio", url)
    return profile
