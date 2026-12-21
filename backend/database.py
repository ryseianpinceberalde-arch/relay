from __future__ import annotations

from pathlib import Path

from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, sessionmaker

from backend.config import get_settings


class Base(DeclarativeBase):
    pass


def _prepare_sqlite() -> None:
    url = get_settings().database_url
    prefix = "sqlite:///"
    if url.startswith(prefix) and not url.startswith("sqlite:////"):
        target = Path(url[len(prefix):])
        if target.parent != Path(""):
            target.parent.mkdir(parents=True, exist_ok=True)


_prepare_sqlite()
engine = create_engine(
    get_settings().database_url,
    connect_args={"check_same_thread": False} if get_settings().database_url.startswith("sqlite") else {},
    pool_pre_ping=True,
)
SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def initialize_database() -> None:
    from backend.models.device import AuditEvent, AuthSession, Device, PairCode  # noqa: F401

    Base.metadata.create_all(bind=engine)
