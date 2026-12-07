"""SQLite database engine, session management, and startup initialization."""

from __future__ import annotations

import os
from collections.abc import Generator
from pathlib import Path

from dotenv import load_dotenv
from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

load_dotenv()

DEFAULT_DATABASE_URL = "sqlite:///./data/c2c_leads.db"


class Base(DeclarativeBase):
    """Base class for all SQLAlchemy ORM models."""


def get_database_url() -> str:
    """Return configured DATABASE_URL or the local SQLite default."""
    return os.getenv("DATABASE_URL") or DEFAULT_DATABASE_URL


def _ensure_sqlite_directory(database_url: str) -> None:
    """Create parent directory for file-based SQLite URLs if it does not exist."""
    if not database_url.startswith("sqlite:///"):
        return
    raw_path = database_url.removeprefix("sqlite:///")
    if not raw_path or raw_path == ":memory:":
        return
    Path(raw_path).expanduser().resolve().parent.mkdir(parents=True, exist_ok=True)


def create_db_engine(database_url: str | None = None) -> Engine:
    """Create a SQLAlchemy engine configured for SQLite."""
    url = database_url or get_database_url()
    _ensure_sqlite_directory(url)
    connect_args = {"check_same_thread": False} if url.startswith("sqlite") else {}
    return create_engine(url, connect_args=connect_args)


engine = create_db_engine()
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)


def init_db(target_engine: Engine | None = None) -> None:
    """Create all database tables if they do not already exist and run migrations."""
    # Import models so Base.metadata is populated before create_all.
    import database.models  # noqa: F401
    from database.migrations import run_migrations

    active_engine = target_engine or engine
    Base.metadata.create_all(bind=active_engine)
    run_migrations(active_engine)


def get_db() -> Generator[Session, None, None]:
    """Yield a database session and ensure it is closed after the request."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
