"""Select source-backed material for a particular posting."""

from dataclasses import dataclass
import re

from app.services.application_layout import Row, Span, row
from app.services.candidate_resume import CandidateResume, ResumeEntry, qualifications
from app.services.resume_skills import categorized_skills, named_skills

# Phrases have a recruiting meaning on their own. Generic verbs are never
# evidence, and aliases are confined to the same concept.
CONCEPTS = {
    "Python": r"python", "SQL": r"sql|postgresql|sqlite|mysql",
    "APIs": r"rest(?:ful)? api(?:s)?|fastapi|django rest|flask api",
    "Django": r"django", "React": r"react(?:\.js|js)?", "JavaScript": r"javascript", "TypeScript": r"typescript",
    "LLMs": r"llms?|large language models?|generative ai",
    "Retrieval": r"rag|retrieval.augmented generation|semantic search|faiss|vector search",
    "Agent orchestration": r"langgraph|agent orchestration|agentic workflows?|tool calling",
    "Machine learning": r"machine learning|scikit.learn|pytorch|tensorflow|keras|resnet\d*|model (?:training|evaluation|development)|image classification|transfer learning|fine[ -]tuning",
    "Testing": r"pytest|unit tests?|integration tests?|test automation",
    "Cloud deployment": r"kubernetes|docker|aws|azure|google cloud",
    "Java": r"java|spring boot", "Data pipelines": r"data pipelines?|etl|airflow|spark",
    "Data preparation": r"data pre[ -]?processing|data cleaning|cleaned and categorized|image (?:pre[ -]?processing|augmentation)",
    "Excel": r"excel|spreadsheets?", "Payroll": r"payroll", "Reconciliation": r"reconcil(?:e[ds]?|iation)",
    "Accounting": r"accounting|bookkeeping|general ledger", "Customer support": r"customer support|help desk",
    "Content marketing": r"content marketing|seo|search engine optimization",
    "Project management": r"project management|program management|project planning",
    "UI design": r"ui design|figma|user experience design",
}
_CONCEPTS = {name: re.compile(rf"(?<![\w])(?:{pattern})(?![\w])", re.I) for name, pattern in CONCEPTS.items()}


def concepts(text: str) -> set[str]:
    return {name for name, pattern in _CONCEPTS.items() if pattern.search(text)}


def entry_text(entry: ResumeEntry) -> str:
    return " ".join([entry.title, entry.stack, *(value for _, value in entry.details)])


def candidate_concepts(candidate: CandidateResume) -> set[str]:
    return concepts(" ".join([*(entry_text(item) for item in (*candidate.experience, *candidate.internships, *candidate.projects)),
                              *(value for _, value in (*candidate.skills, *candidate.background))]))


_ACTION_REPHRASES = {"built": "Developed", "made": "Created", "used": "Applied", "wrote": "Authored"}


def _sentence(text: str) -> str:
    return text.rstrip(".!?") + "."


def bullet_options(text: str) -> tuple[str, ...]:
    first, _, rest = text.partition(" ")
    if first.casefold() in _ACTION_REPHRASES and rest:
        return (_sentence(f"{_ACTION_REPHRASES[first.casefold()]} {rest}"), _sentence(text))
    return (_sentence(text),)


def _contacts(candidate: CandidateResume) -> Row | None:
    items = [Span(candidate.phone)] if candidate.phone else []
    if candidate.email:
        items.append(Span(candidate.email, "mailto:" + candidate.email))
    items.extend(Span(label, candidate.profiles[label]) for label in ("GitHub", "LinkedIn", "Portfolio")
                 if label in candidate.profiles)
    if not items:
        return None
    spans = []
    for item in items:
        if spans:
            spans.append(Span("  |  "))
        spans.append(item)
    return Row("contact", tuple(spans))


@dataclass(frozen=True)
class TailoringChoices:
    """Optional evidence selections from the structured tailoring operation."""

    project_lines: tuple[int, ...] = ()
    experience_lines: tuple[int, ...] = ()
    emphasis: tuple[str, ...] = ()
    responsibility_lines: tuple[int, ...] = ()
    bullet_wording: tuple[tuple[int, int], ...] = ()
    fit: str = "supported"
    summary: str = ""
    bullets: tuple[tuple[int, str], ...] = ()
    letter_paragraphs: tuple[str, ...] = ()
    skill_priority: tuple[str, ...] = ()

    @property
    def authored_prose(self) -> bool:
        return bool(self.summary or self.bullets or self.letter_paragraphs)


_DUTY = re.compile(r"^(?:build|design|develop|deliver|deploy|maintain|implement|improve|manage|"
                   r"test|write|support|review|reconcile|automate|integrate|collaborate)\b", re.I)


def job_responsibilities(description: str, relevance: set[str]) -> dict[int, str]:
    responsibilities = {}
    for index, line in enumerate(description.splitlines()):
        line = line.strip(" •-*\t")
        if 24 <= len(line) <= 180 and _DUTY.match(line) and concepts(line) & relevance:
            responsibilities[index] = line
    return dict(list(responsibilities.items())[:12])


def meaningful_bullet(value: str) -> bool:
    words = re.findall(r"[\w+#]+", value)
    return len(words) >= 5 and bool(re.search(r"\s", value)) and len(value) <= 390


def _join(values: list[str]) -> str:
    if len(values) < 2:
        return "".join(values)
    return ", ".join(values[:-1]) + " and " + values[-1]


def _standalone(value: str) -> str:
    value = value.rstrip(".!?")
    return value[:1].lower() + value[1:]


def tailored_rows(candidate: CandidateResume, *, title: str, company: str, relevance: set[str],
                  compact: int, choices: TailoringChoices | None = None, description: str = "",
                  evidence_only: bool = False,
                  ) -> tuple[list[Row], list[Row]]:
    requested = named_skills(description + " " + title)
    lead_skills = named_skills(description.partition("\n")[0]) - {"Python", "SQL"}
    education = qualifications(candidate.education)
    def alignment(text: str) -> int:
        tools = named_skills(text)
        return 5 * len(tools & lead_skills) + 3 * len(tools & requested) + len(concepts(text) & relevance)

    def entries(items, selected=()):
        priority = {line: len(selected) - pos for pos, line in enumerate(selected)}
        return sorted(items, key=lambda item: (-priority.get(item.line, 0), -alignment(entry_text(item)), item.line))

    projects = [item for item in entries(candidate.projects, choices.project_lines if choices else ())
                if alignment(entry_text(item))][:2 if compact == 2 else 3]
    work = entries(candidate.experience, choices.experience_lines if choices else ())[:1 if compact == 2 else 2]
    internships = entries(candidate.internships)[:1 if compact else 2]
    supporting = entries(work + internships) + projects
    contact = _contacts(candidate)
    rewritten = dict(choices.bullets) if choices else {}
    wording = dict(choices.bullet_wording) if choices else {}

    def bullet(index: int, value: str, *, authored: bool = True) -> str:
        options = bullet_options(value)
        return (rewritten.get(index) if authored else None) or options[wording.get(index, 0)]

    def details(entry):
        return sorted(((index, value) for index, value in entry.details if meaningful_bullet(value)),
                      key=lambda item: (-alignment(item[1]), item[0]))

    categories = categorized_skills(candidate, description)
    if choices and choices.skill_priority:
        priorities = {skill: index for index, skill in enumerate(choices.skill_priority)}
        categories.sort(key=lambda category: min((priorities[skill] for skill in category[1] if skill in priorities),
                                                 default=len(priorities)))
    supported = named_skills(" ".join(name for _, skills in categories for name in skills))
    headline_skills = sorted(supported & requested,
                              key=lambda value: (-sum(value in named_skills(entry_text(item))
                                                      for item in supporting[:2]), value.casefold()))[:4]
    skill_phrase = _join(headline_skills)
    if work:
        introduction = f"Professional experience as {work[0].title}"
    elif internships:
        introduction = f"Internship experience as {internships[0].title}"
    elif education and any(re.search(r"\b(?:present|ongoing|expected)\b", value, re.I)
                            for value in education[0].metadata):
        introduction = f"{education[0].title.rstrip('.')} candidate"
    elif projects:
        introduction = f"Early-career candidate focused on {title.lower()} work"
    else:
        introduction = ""
    summary_parts = []
    if introduction:
        if skill_phrase:
            introduction += (f" with hands-on work involving {skill_phrase}" if supporting and not evidence_only
                             else f" with documented skills in {skill_phrase}")
        summary_parts.append(_sentence(introduction))
    primary = supporting[0] if supporting else None
    relevant_detail = next((item for item in details(primary) if alignment(item[1])), None) if primary else None
    if not relevant_detail and primary:
        relevant_detail = next(iter(details(primary)), None)
    if relevant_detail:
        example = bullet(*relevant_detail)
        if re.match(r"^[a-z]+(?:ed|t|d)\b", example, re.I) and len(example.split()) <= (22 if compact else 34):
            summary_parts.append(example)
    elif projects:
        summary_parts.append(_sentence(f"Practical experience comes from work on {projects[0].title}"))
    if len(summary_parts) < 3 and len(" ".join(summary_parts).split()) < (42 if compact else 50):
        duty = "" if evidence_only else next(iter(job_responsibilities(description, relevance).values()), "")
        if duty and len(duty.split()) <= 17:
            summary_parts.append(_sentence(f"Looking to contribute to teams that {_standalone(duty)}"))
    summary = choices.summary if choices and choices.summary and not compact else " ".join(summary_parts)

    resume = [row("name", candidate.name)]
    if candidate.location:
        resume.append(row("location", candidate.location))
    if contact:
        resume.append(contact)
    if summary:
        resume.extend((row("section", "Profile Summary"), row("text", summary)))

    def add_entries(items: list[ResumeEntry], *, is_project: bool) -> None:
        for position, entry in enumerate(items):
            links = []
            for label, url in (("Repository", entry.repo), ("Demo", entry.demo)):
                if url and is_project:
                    links.extend((Span("  |  "), Span(label, url)))
            resume.append(Row("entry", (Span(entry.title), *links)))
            if entry.stack:
                resume.append(row("text", entry.stack))
            dates = next((item for item in entry.details if not is_project and re.fullmatch(
                r"(?:[A-Za-z]{3,9}\s+)?(?:19|20)\d{2}\s*(?:[-–—]|to)\s*(?:(?:[A-Za-z]{3,9}\s+)?(?:19|20)\d{2}|present|ongoing)",
                item[1], re.I)), None)
            if dates:
                resume.append(row("text", dates[1]))
            limit = max(1, (4 if position == 0 and is_project else 3) - compact)
            resume.extend(row("bullet", bullet(index, value)) for index, value in
                          [item for item in details(entry) if item != dates][:limit])

    if work or internships:
        resume.append(row("section", "Experience"))
        add_entries(work + internships, is_project=False)
    if projects:
        resume.append(row("section", "Projects"))
        add_entries(projects, is_project=True)
    if categories:
        resume.append(row("section", "Technical Skills"))
        limit = (8, 7, 5)[compact]
        for label, skills in categories[:limit]:
            resume.append(Row("bullet", (Span(label + ": ", bold=True), Span(", ".join(skills[:max(4, 10 - compact * 2)])))))
    if education:
        resume.append(row("section", "Education"))
        for degree in education:
            resume.append(row("entry", degree.title))
            if degree.metadata:
                # PDF line wrapping can split the institution across two source lines.
                institution, facts = [], []
                for item in degree.metadata:
                    (facts if re.search(r"\b(?:19|20)\d{2}\b|\b(?:ongoing|present|cgpa|gpa|percentage)\b|%", item, re.I)
                     else institution).append(item)
                resume.append(row("text", " | ".join([*filter(None, [" ".join(institution)]), *facts])))
    if candidate.certifications and not compact:
        resume.append(row("section", "Certifications"))
        resume.extend(row("text", value) for _, value in candidate.certifications[:2])

    letter = [row("name", candidate.name)]
    if candidate.location:
        letter.append(row("location", candidate.location))
    if contact:
        letter.append(contact)
    letter.append(row("letter", "Dear Hiring Team,"))
    if choices and choices.letter_paragraphs and not compact:
        letter.append(row("letter", f"I’m applying for the {title} position at {company}."))
        letter.extend(row("letter", paragraph) for paragraph in choices.letter_paragraphs)
    else:
        opening = f"I’m applying for the {title} position at {company}."
        if evidence_only and skill_phrase:
            opening += f" My resume documents skills in {skill_phrase}."
        elif work and skill_phrase:
            opening += f" I bring experience as {work[0].title}, including hands-on work with {skill_phrase}."
        elif skill_phrase:
            opening += f" My project work with {skill_phrase} is the experience I would bring to this role."
        letter.append(row("letter", opening))
        duties = {} if evidence_only else job_responsibilities(description, relevance)
        if choices and choices.responsibility_lines:
            duties = {key: duties[key] for key in choices.responsibility_lines if key in duties}
        for pos, entry in enumerate(supporting[:2]):
            ranked = details(entry)
            examples = [item for item in ranked if alignment(item[1])]
            examples.extend(item for item in ranked if item not in examples)
            examples = examples[:(3 if not compact and pos == 0 else 2)]
            if not examples:
                continue
            first = bullet(*examples[0])
            if re.match(r"^[a-z]+(?:ed|t|d)\b", first, re.I):
                paragraph = ("My work on " if entry in projects else "My experience as ") + entry.title
                paragraph += f" is relevant to this role. I {_standalone(first)}."
            else:
                paragraph = f"{entry.title} gives a concrete example. {first}"
            for index, item in enumerate(examples[1:]):
                second = bullet(*item)
                if re.match(r"^[a-z]+(?:ed|t|d)\b", second, re.I):
                    paragraph += f" {'I also' if index == 0 else 'I'} {_standalone(second)}."
                else:
                    paragraph += " " + second
            duty = next((value for value in duties.values() if alignment(value)
                         and (named_skills(first) & named_skills(value) or concepts(first) & concepts(value))), None)
            if duty and pos == 0:
                paragraph += f" That experience would help me {_standalone(duty)}."
            letter.append(row("letter", paragraph))
        if len(supporting) == 1 and not compact:
            remainder = details(supporting[0])[3:5]
            if remainder:
                letter.append(row("letter", " ".join(bullet(index, value) for index, value in remainder)))
        if candidate.goals and len(candidate.goals[0][1]) <= 190 and not compact:
            letter.append(row("letter", _sentence(candidate.goals[0][1])))
        letter.append(row("letter", f"Thank you for considering my application. I’d welcome a conversation about how I could contribute as a {title} at {company}."))
    letter.extend((row("letter", "Sincerely,"), row("text", candidate.name)))
    return resume, letter


