"""Deterministic role phrases for initial discovery relevance."""

from collections.abc import Iterable
import re
import unicodedata

_STOP = frozenset("a an and for in of or the to with senior junior sr jr lead entry level i ii iii iv".split())
_HEADS = frozenset(
    "analyst assistant associate consultant coordinator designer developer director engineer executive intern "
    "lead manager officer operator partner representative scientist specialist technician".split()
)
_SINGLE = frozenset(
    "accountant actuary auditor bookkeeper caregiver cashier copywriter electrician illustrator librarian "
    "mechanic nurse pharmacist plumber recruiter receptionist teacher translator veterinarian ceo cfo coo cto".split()
)
_LOW_SIGNAL = _HEADS | frozenset("general professional support services operations business team staff python".split())
_ALIASES = {
    "machine learning": "ml", "artificial intelligence": "ai",
    "software development engineer": "software engineer", "software developer": "software engineer",
    "swe": "software engineer", "sde": "software engineer",
    "front end": "frontend", "back end": "backend", "full stack": "fullstack",
    "human resources": "hr", "people operations": "hr", "people ops": "hr",
    "talent acquisition": "recruiting", "recruitment": "recruiting",
    "quality assurance": "qa", "user experience": "ux", "customer service": "customer care",
    "chief executive officer": "ceo", "chief financial officer": "cfo",
    "chief operating officer": "coo", "chief technology officer": "cto",
}
_ALIAS_PATTERN = re.compile(r"\b(?:" + "|".join(map(re.escape, sorted(_ALIASES, key=len, reverse=True))) + r")\b")
_PARENS = re.compile(r"\([^()]*\)")
_WORDS = re.compile(r"[^\W_]+(?:\+\+|#)?")
_SPLIT = re.compile(r"\s*(?:/|;|&|\band\b)\s*", re.IGNORECASE)
_CUSTOMER_ENGINEERING = re.compile(r"\b(sales|solutions|support|community) engineer\b")

_AI_DOMAIN = frozenset("ai ml genai rag llm llms".split())
_RELATED_AI_TITLE = re.compile(r"\b(?:data|applied) scien(?:ce|tist)\b")
_NONTECHNICAL_TITLE = frozenset("sales marketing recruiter recruiting recruitment writer copywriter trainer".split())
_AI_WORK = re.compile(
    r"\b(?:build|develop|design|implement|train|fine tune|evaluate|deploy|integrate|"
    r"building|developing|designing|implementing|training|evaluating|deploying|integrating)"
    r"(?: [\w+#]+){0,7} (?:llms?|llm driven workflows?|autonomous agents?|ai agents?|"
    r"agentic ai(?: systems?| workflows?)?|ml models?|deep learning models?|"
    r"rag(?: pipelines?| systems?| applications?)?)\b"
)

Tokens = tuple[str, ...]


def tokens(text: str) -> Tokens:
    words = " ".join(_WORDS.findall(unicodedata.normalize("NFKC", text).casefold()))
    canonical = _ALIAS_PATTERN.sub(lambda match: _ALIASES[match[0]], words)
    return tuple(word for word in canonical.split() if word not in _STOP)


def compact_internship_titles(title: str) -> tuple[str, ...]:
    """Keep the specialty and replace the generic job head with Intern."""
    phrase = tokens(title)
    if len(phrase) < 2 or phrase[-1] not in _HEADS or phrase[-1] in {"intern", "lead", "director", "manager"}:
        return ()
    base = phrase[:-1]
    if not set(base) - ((_LOW_SIGNAL - {"python"}) | {"data", "office", "admin"}):
        return ()
    primary = " ".join(word.upper() if word in _ALIASES.values() and len(word) <= 3 else word.title()
                       for word in base) + " Intern"
    if base == ("generative", "ai"):
        return primary, "AI Intern", "GenAI Intern"
    if len(base) > 1 and len(base[-1]) <= 3 and base[-1] in _ALIASES.values():
        return primary, base[-1].upper() + " Intern"
    return (primary,)


def short_occupation_aliases(title: str) -> tuple[str, ...]:
    """Use the general occupation vocabulary, not candidate-specific labels."""
    words = set(tokens(title))
    if len(words) < 2:
        return ()
    return tuple(candidate for candidate in sorted(_SINGLE)
                 if any(word == candidate or (min(len(word), len(candidate)) >= 6
                        and word[:6] == candidate[:6]) for word in words - _LOW_SIGNAL))


def _useful(phrase: Tokens) -> bool:
    if len(phrase) == 1:
        return phrase[0] in _SINGLE
    words = set(phrase)
    return len(words) >= 2 and (bool(words - _LOW_SIGNAL)
                               or "python" in words and bool(words & {"developer", "engineer"}))


def variants(text: str) -> Iterable[Tokens]:
    """Keep specialized phrases and expand only recognizable compound roles."""
    base = _PARENS.sub(" ", text)
    for phrase in (tokens(text), tokens(base)):
        if _useful(phrase):
            yield phrase
    parts = [tokens(part) for part in _SPLIT.split(base, maxsplit=3)]
    if len(parts) < 2:
        return
    anchors = _HEADS | _SINGLE
    shared_head = parts[-1][-1:] if parts[-1] and parts[-1][-1] in _HEADS else ()
    for part in parts:
        if set(part) & anchors:
            phrase = part
        elif part and shared_head and "/" in base:
            phrase = (*part, *shared_head)
        else:
            continue
        if _useful(phrase):
            yield phrase


def search_variants(text: str) -> Iterable[Tokens]:
    # Skill-only search terms should not turn into standalone job matches.
    return (phrase for phrase in variants(text) if set(phrase) & (_HEADS | _SINGLE))


def match_reason(title: str, description: str, phrases: Iterable[Tokens]) -> str | None:
    title_tokens = tokens(title)
    title_words = set(title_tokens)
    # In "Sales Engineer – AI Accounts", AI describes the customer segment.
    # Keep those occupations discoverable when the requested phrase names them.
    explicit_functions = set(_CUSTOMER_ENGINEERING.findall(" ".join(title_tokens)))
    phrases = tuple(
        phrase for phrase in phrases
        if not explicit_functions or (set(phrase) & explicit_functions and "engineer" in phrase)
    )
    for phrase in phrases:
        required = set(phrase)
        if required <= title_words:
            return "The title matches a normalized Career Roles phrase."

    # The description may supply a missing specialization only when the
    # posting title already shares both an occupation and a distinctive term.
    candidates = []
    for phrase in phrases:
        required = set(phrase)
        common = required & title_words
        if common & (_HEADS | _SINGLE) and common - _LOW_SIGNAL - _SINGLE:
            candidates.append(" " + " ".join(phrase) + " ")
    if candidates:
        body = " " + " ".join(tokens(description)) + " "
        if any(candidate in body for candidate in candidates):
            return "The title shares the occupation and a specialty term, and the description supports the full phrase."

    # Only related technical occupations can enter through this path. A bare
    # tooling mention, an AI customer segment, or a missing description cannot.
    if (description and not explicit_functions and not title_words & _NONTECHNICAL_TITLE
            and _RELATED_AI_TITLE.search(" ".join(title_tokens))
            and any(set(phrase) & _AI_DOMAIN and set(phrase) & _HEADS for phrase in phrases)
            and any(_AI_WORK.search(" ".join(tokens(clause)))
                    for clause in re.split(r"[.!?;\n]+", description))):
        return "The title is a related technical role and the description specifies hands-on AI or ML work."
    return None
