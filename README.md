# Autonomous Job Hunter AI

An AI-assisted job-search workspace that helps candidates discover relevant opportunities, assess job fit, prepare tailored application materials, and review them before applying. The project is under active development; it does not automatically submit applications.

## Implemented features

- **Authentication and candidate workspace:** registration, login, JWT-protected routes, candidate profiles, and protected React pages.
- **Resume onboarding:** PDF/DOCX upload, local text extraction, versioned master documents, candidate fact extraction with evidence, fact review, and candidate intelligence.
- **Role intelligence:** resume-driven role suggestions, target-role selection, and profile-based search planning rather than a fixed profession or location.
- **Job discovery:** local and India-eligible remote search tracks, multi-source discovery, optional AI-assisted query planning, duplicate detection, search history, freshness indicators, and saved results.
- **Job validation and matching:** eligibility, skills and experience matching, role and location preferences, shortlist ranking, requirement review, and availability evidence. Early-career signals influence relevant ranking without forcing experienced candidates into junior roles.
- **Application preparation:** application tracker, tailored resume and cover letter drafts, answer worksheets, bulk draft review, downloadable PDF review copies, document history, and an explicit approval/manual handoff flow.
- **AI and privacy settings:** provider-abstracted LLM integration, user-controlled processing permissions, bounded execution, and local document storage.
- **Frontend:** React dashboard, onboarding, profile, role selection, job hunt, discovered jobs, applications and AI settings.

## Current limitations

The project is a local-development MVP, not a production-ready autonomous application service. Source coverage and job availability depend on external providers, their access restrictions and available evidence. A listing with an Apply link is not necessarily verified open; unconfirmed does not mean closed. Some job boards do not expose reliable current application status to the integration. Application submission remains a manual action on the employer or job-board website. Confirm all tailored materials before using them. No job matching, acceptance, or hiring outcome is guaranteed.

## Technology stack

| Layer | Technology |
| --- | --- |
| Frontend | React, Vite, Tailwind CSS, React Router, TanStack Query |
| Backend | Python, FastAPI, Pydantic, SQLAlchemy, Alembic |
| Database | PostgreSQL 16 with pgvector, Docker Compose |
| AI | LangGraph, LangChain OpenAI-compatible integrations, configurable providers |
| Documents | pypdf, python-docx, ReportLab, local filesystem storage |
| Security | JWT, Argon2id, scoped PostgreSQL runtime and migration roles |
| Tests | pytest, Node test runner, ESLint |

## Project structure

```text
autonomous-job-hunter/
├── backend/          # FastAPI, agents, integrations, services, migrations, tests
├── frontend/         # React application and frontend tests
├── infrastructure/   # PostgreSQL initialization and role verification
├── docs/             # Product requirements and technical design
├── docker-compose.yml
├── .env.example
└── README.md
```

## Local setup

Requirements: Python 3.11+ (3.12 recommended), Node.js compatible with Vite 7, npm, Docker with Compose, and optionally provider API credentials for external search/AI features.

Clone the repository and configure a local environment:

```powershell
git clone https://github.com/deepaakk-01/autonomous-job-hunter.git
cd autonomous-job-hunter
Copy-Item .env.example .env
```

Edit the root `.env`. Set unique bootstrap, migration and runtime database passwords; keep the corresponding `DATABASE_URL` and `MIGRATION_DATABASE_URL` consistent with those passwords and port. Set a fresh `JWT_SECRET_KEY` (at least 32 UTF-8 bytes). Generate a key locally:

```powershell
python -c "import secrets; print(secrets.token_hex(32))"
```

Leave real credentials in the ignored `.env` file. Configure optional provider settings only for features you intend to enable. See [database permissions](docs/PostgreSQL_Roles_and_Permissions.md) before changing an existing installation.

### 1. Start PostgreSQL

From the repository root:

```powershell
docker compose up -d db
docker compose ps
```

The database defaults to host port 5433. Initialization scripts are applied only to a new PostgreSQL data directory. Do not remove an existing database volume when upgrading.

### 2. Start the backend

From the repository root, in a dedicated terminal:

```powershell
cd backend
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -e .
python -m alembic upgrade head
python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

The API uses the restricted runtime role, while Alembic uses the migration role. The health endpoint is [http://127.0.0.1:8000/api/v1/health](http://127.0.0.1:8000/api/v1/health); OpenAPI docs are available at [http://127.0.0.1:8000/docs](http://127.0.0.1:8000/docs).

### 3. Start the frontend

From the repository root, in another terminal:

```powershell
cd frontend
npm ci
npm run dev
```

Open [http://localhost:5173](http://localhost:5173).

## Candidate workflow

1. Register or sign in and upload a text-readable PDF or DOCX resume.
2. Review extracted facts, suggested roles and candidate preferences.
3. Open **Job Hunt** and select the target roles, location and local/remote scope.
4. Inspect discovered jobs, eligibility, matching and available application paths.
5. Add relevant jobs to **Applications** and prepare application drafts for review.
6. Open or download review PDFs and confirm the details. Make any final edits and use the employer's application link to submit manually.

Documents are stored locally under `.local-storage/documents/` by default, with opaque storage keys and metadata in the database. The development upload cap is 10 MiB. Resume-derived facts must not be invented from job requirements; unknown answers can remain blank.

## Verification

From an activated backend environment in `backend/`:

```powershell
python -m pytest tests/unit
```

The integration suite requires a correctly configured test database for PostgreSQL-dependent cases. See backend tests and the database permissions document before running against a database.

From `frontend/`:

```powershell
npm run lint
npm test
npm run build
```

## Documentation

- [Product requirements](docs/Autonomous_Job_Hunter_PRD_v1.2.0_Approved.pdf)
- [Database design](docs/Database_Design_v1.2.md)
- [Candidate intelligence](docs/Candidate_Intelligence.md)
- [Resume parsing](docs/Resume_Parsing.md)
- [Role inference](docs/Role_Inference.md)
- [Job discovery](docs/Job_Discovery.md)
- [Job validation](docs/Job_Validation.md)
- [Job matching](docs/Job_Matching.md)
- [AI execution](docs/AI_Execution.md)
- [PostgreSQL permissions](docs/PostgreSQL_Roles_and_Permissions.md)

## Privacy and safety

Never commit `.env`, API keys, access tokens, candidate resumes, local storage, database files, or personal application data. The repository contains application source, configuration templates, documentation and test fixtures only. Keep external AI processing opt-in and review generated materials before manual submission.

## License

Original project code and documentation are licensed under the [MIT License](LICENSE). Third-party dependencies and bundled data remain subject to their respective licenses. In particular, the bundled GeoNames city extract is licensed under CC BY 4.0; see [attribution and data source](docs/Job_Discovery.md).

