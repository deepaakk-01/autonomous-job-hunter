from collections.abc import Generator

from sqlalchemy import create_engine
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import settings

try:
    runtime_url = make_url(settings.database_url)
except (TypeError, ValueError):
    raise RuntimeError("DATABASE_URL must be a valid runtime database URL") from None
if runtime_url.username != "ajh_runtime":
    raise RuntimeError(
        "FastAPI DATABASE_URL must use ajh_runtime; bootstrap and migration "
        "credentials are not accepted"
    )

engine: Engine = create_engine(runtime_url, pool_pre_ping=True)
SessionLocal = sessionmaker(
    autocommit=False,
    autoflush=False,
    bind=engine,
)


def get_db() -> Generator[Session, None, None]:
    session = SessionLocal()
    try:
        yield session
    finally:
        session.close()
