from fastapi import APIRouter
from app.api.v1.endpoints.ai_settings import router as ai_settings_router

from app.api.v1.endpoints.auth import router as auth_router
from app.api.v1.endpoints.documents import router as documents_router
from app.api.v1.endpoints.health import router as health_router
from app.api.v1.endpoints.job_hunt import router as job_hunt_router
from app.api.v1.endpoints.discovered_jobs import router as discovered_jobs_router
from app.api.v1.endpoints.jobs import router as jobs_router
from app.api.v1.endpoints.onboarding import router as onboarding_router
from app.api.v1.endpoints.roles import router as roles_router

api_router = APIRouter()
api_router.include_router(health_router)
api_router.include_router(auth_router)
api_router.include_router(documents_router)
api_router.include_router(onboarding_router)
api_router.include_router(roles_router)
api_router.include_router(ai_settings_router)
api_router.include_router(jobs_router)
api_router.include_router(job_hunt_router)
api_router.include_router(discovered_jobs_router)
