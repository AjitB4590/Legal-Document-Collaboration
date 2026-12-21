from __future__ import annotations

from contextlib import contextmanager
from typing import Generator

from sqlalchemy import create_engine, event, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.config import get_settings


class Base(DeclarativeBase):
    """Shared SQLAlchemy 2.0 declarative base for all workspace models."""


def _configure_sqlite(dbapi_connection, _connection_record) -> None:
    """Enforce foreign keys, WAL durability, and write timeouts on every SQLite connection."""
    cursor = dbapi_connection.cursor()
    cursor.execute("PRAGMA foreign_keys = ON;")
    cursor.execute("PRAGMA journal_mode = WAL;")
    cursor.execute("PRAGMA synchronous = FULL;")
    cursor.execute("PRAGMA busy_timeout = 5000;")
    cursor.close()


def build_engine(database_url: str | None = None) -> Engine:
    settings = get_settings()
    settings.ensure_storage_dirs()
    url = database_url or settings.resolved_database_url
    is_sqlite = url.startswith("sqlite:")

    connect_args = {"check_same_thread": False} if is_sqlite else {}
    eng = create_engine(
        url,
        connect_args=connect_args,
        future=True,
        pool_pre_ping=True,
    )

    if is_sqlite:
        event.listen(eng, "connect", _configure_sqlite)

    return eng


engine = build_engine()
SessionLocal = sessionmaker(
    bind=engine,
    autoflush=False,
    autocommit=False,
    expire_on_commit=False,
    future=True,
)


def init_db(target_engine: Engine | None = None) -> None:
    """Create all tables defined on Base metadata if they do not exist."""
    import app.models  # noqa: F401  (ensures all 26 models are registered)

    get_settings().ensure_storage_dirs()
    Base.metadata.create_all(bind=target_engine or engine)


def get_db() -> Generator[Session, None, None]:
    """FastAPI dependency yielding a scoped SQLAlchemy session."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


@contextmanager
def atomic_write_transaction(db: Session) -> Generator[Session, None, None]:
    """
    Execute an all-or-nothing write transaction.

    On SQLite, issues BEGIN IMMEDIATE so competing writes wait cleanly instead
    of failing mid-merge, and commits or rolls back all records together.
    On PostgreSQL / other SQL engines, uses a standard ACID transaction block.
    """
    dialect_name = db.bind.dialect.name if db.bind is not None else ""
    if db.in_transaction():
        db.rollback()
    try:
        if dialect_name == "sqlite":
            db.execute(text("BEGIN IMMEDIATE"))
        yield db
        db.commit()
    except Exception:
        db.rollback()
        raise


def get_sqlite_pragmas(db: Session) -> dict[str, object]:
    """Return active SQLite durability/integrity PRAGMAs for health verification."""
    dialect_name = db.bind.dialect.name if db.bind is not None else ""
    if dialect_name != "sqlite":
        return {"dialect": dialect_name}
    return {
        "dialect": "sqlite",
        "foreign_keys": db.execute(text("PRAGMA foreign_keys;")).scalar(),
        "journal_mode": db.execute(text("PRAGMA journal_mode;")).scalar(),
        "synchronous": db.execute(text("PRAGMA synchronous;")).scalar(),
        "busy_timeout": db.execute(text("PRAGMA busy_timeout;")).scalar(),
    }
