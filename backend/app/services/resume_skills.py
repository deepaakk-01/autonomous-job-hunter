"""Extract exact named skills, and group them for the resume."""

import re

from app.services.candidate_resume import CandidateResume

_GROUPS = {
    "Programming": ("Python", "SQL", "Java", "JavaScript", "TypeScript", "C++", "C#", "Go", "Ruby", "Kotlin", "PHP", "R"),
    "LLM & Generative AI": ("LangChain", "LangGraph", "LangSmith", "RAG", "Ollama", "LLM APIs", "LLMs", "Prompt Engineering", "Tool Calling"),
    "Retrieval & Vector Search": ("FAISS", "ChromaDB", "Pinecone", "pgvector", "Embeddings", "Semantic Search", "Qdrant"),
    "Machine Learning": ("scikit-learn", "TensorFlow", "Keras", "PyTorch", "OpenCV", "Pillow", "ResNet50", "Transfer Learning", "Image Classification", "XGBoost"),
    "Data Analysis": ("NumPy", "Pandas", "Matplotlib", "Seaborn", "Jupyter", "Power BI", "Tableau", "Excel", "Data Preprocessing", "Data Visualization"),
    "Backend & APIs": ("FastAPI", "Django", "Flask", "REST APIs", "GraphQL", "Node.js", "Spring Boot", "Celery", "Pydantic"),
    "Data Storage": ("PostgreSQL", "MySQL", "SQLite", "MongoDB", "Redis", "SQLAlchemy", "Alembic"),
    "Web & Interface": ("React", "Next.js", "HTML", "CSS", "Tailwind CSS", "Streamlit", "Gradio", "Figma"),
    "Testing & Tools": ("pytest", "Docker", "Git", "GitHub Actions", "Postman", "Linux", "Playwright", "FFmpeg", "AWS", "Azure", "Kubernetes"),
    "Finance & Operations": ("Payroll", "Reconciliation", "Bookkeeping", "General Ledger", "Accounts Payable", "Customer Support"),
}
_ALIASES = {
    "scikit-learn": r"scikit[ -]learn|sklearn",
    "PostgreSQL": r"postgresql|postgres",
    "REST APIs": r"rest(?:ful)? api(?:s)?",
    "RAG": r"rag|retrieval[ -]augmented generation",
    "SQLite": r"sqlite(?:3)?",
    "Node.js": r"node\.js",
    "React": r"react(?:\.js)?",
    "Data Preprocessing": r"data pre[ -]?processing",
    "LLMs": r"llms?(?!\s+apis?\b)|large language models?",
}
_PATTERNS = {
    label: re.compile(rf"(?<![\w+#.-])(?:{_ALIASES.get(label, re.escape(label))})(?![\w+#-]|\.[a-z])", re.I)
    for labels in _GROUPS.values() for label in labels
}
_FAMILIAR = re.compile(r"\b(?:familiar(?:ity)?(?: with)?|conceptual knowledge|basic(?: knowledge)?|learning)\b", re.I)
_LABEL = re.compile(r"^([\w &/+-]{2,35}):\s*(.+)$")


def named_skills(text: str) -> set[str]:
    return {label for label, pattern in _PATTERNS.items() if pattern.search(text)}


def categorized_skills(candidate: CandidateResume, description: str) -> list[tuple[str, list[str]]]:
    available, familiar = set(), set()
    custom: dict[str, list[str]] = {}
    for _, text in candidate.skills:
        names = named_skills(text)
        if _FAMILIAR.search(text):
            familiar.update(names)
        else:
            available.update(names)
        if (labeled := _LABEL.fullmatch(text)) and not names and not _FAMILIAR.search(text):
            values = [value.strip().rstrip(".") for value in re.split(r"[,|]", labeled[2])]
            clean = [value for value in values if 2 <= len(value) <= 40 and len(value.split()) <= 5
                     and re.fullmatch(r"[\w +.#&/-]+", value) and any(c.isalpha() for c in value)]
            if clean:
                custom.setdefault(labeled[1], []).extend(clean)
    practical = set()
    for entry in (*candidate.projects, *candidate.experience, *candidate.internships):
        practical.update(named_skills(entry.stack))
        for _, value in entry.details:
            if not _FAMILIAR.search(value) and not re.search(r"\b(?:without|never used|did not use)\b", value, re.I):
                practical.update(named_skills(value))
    available.update(practical)
    requested = named_skills(description)
    categories = []
    for label, known in _GROUPS.items():
        skills = sorted((skill for skill in known if skill in available or skill in familiar),
                        key=lambda skill: (skill not in requested, known.index(skill)))
        if skills:
            categories.append((label, [f"{skill} (familiarity)" if skill in familiar - practical else skill for skill in skills]))
    categories.extend((label, list(dict.fromkeys(values))) for label, values in custom.items())
    return sorted(categories, key=lambda pair: -len(named_skills(" ".join(pair[1])) & requested))
