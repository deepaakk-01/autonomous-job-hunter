# Autonomous Job Hunter AI

A modular monolith for an AI-assisted job hunting product. This repository starts with separate backend and frontend areas so each can be maintained independently.

## Agreed technology stack

- Backend: Python, FastAPI, Pydantic v2, SQLAlchemy 2.x, Alembic, and PostgreSQL with pgvector
- Frontend: Next.js and TypeScript
- Orchestration and background work: LangGraph, Celery, and Redis
- LLM integration: provider-abstracted architecture
- Documents and browser automation: PyMuPDF, python-docx, and Playwright where legally and technically permitted
- Testing and operations: Pytest, Docker Compose, structured logging, and OpenTelemetry support

The backend foundation currently exposes a versioned health endpoint. Product behavior and data models will be added in later development phases according to the approved requirements.

## Project areas

- `backend/`: Python application, API, persistence, integrations, and tests
- `frontend/`: independently maintainable Next.js application
- `infrastructure/`: deployment and local infrastructure configuration
- `docs/`: project and technical documentation

## Backend setup and local run

The backend is independently configured in `backend/pyproject.toml`. From the repository root, create and activate a virtual environment, install the backend dependencies, and start the API:

```powershell
cd backend
python -m venv .venv
.venv\Scripts\Activate.ps1
python -m pip install -e .
python -m uvicorn app.main:app --reload
```

The health endpoint is available at `http://127.0.0.1:8000/api/v1/health`.

Run the backend tests from the `backend/` directory with:

```powershell
python -m pytest
```
