from sqlalchemy import create_engine, event, text
from sqlalchemy.orm import declarative_base, sessionmaker

from backend.config import settings

# SQLite requires check_same_thread: False for multi-threaded FastAPI workers
connect_args = {"check_same_thread": False} if settings.DATABASE_URL.startswith("sqlite") else {}


def attach_sqlite_pragmas(target_engine) -> None:
    """Enforces WAL journaling, 5s busy timeout, and FK constraints on SQLite connections."""
    if not str(target_engine.url).startswith("sqlite"):
        return

    @event.listens_for(target_engine, "connect")
    def _set_sqlite_pragmas(dbapi_connection, _connection_record):
        cursor = dbapi_connection.cursor()
        try:
            cursor.execute("PRAGMA journal_mode=WAL;")
            cursor.execute("PRAGMA busy_timeout=5000;")
            cursor.execute("PRAGMA foreign_keys=ON;")
        finally:
            cursor.close()


engine = create_engine(
    settings.DATABASE_URL,
    connect_args=connect_args,
    echo=False,
)
attach_sqlite_pragmas(engine)

SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)

Base = declarative_base()

_RESEARCH_DRAFT_MIGRATIONS = [
    ("edited_markdown", "TEXT"),
    ("edited_title", "VARCHAR(255)"),
    ("category", "VARCHAR(50) NOT NULL DEFAULT 'research'"),
    ("target_document_id", "VARCHAR(36)"),
    ("pending_snapshot_markdown", "TEXT"),
    ("pending_snapshot_hash", "VARCHAR(64)"),
    ("pending_filename", "VARCHAR(255)"),
    ("pending_category", "VARCHAR(50)"),
    ("saved_document_id", "VARCHAR(36)"),
    ("saved_version", "INTEGER"),
    ("ingestion_error", "TEXT"),
    ("ingestion_started_at", "DATETIME"),
    ("approved_at", "DATETIME"),
    ("saved_at", "DATETIME"),
    ("discarded_at", "DATETIME"),
]


def ensure_schema_migrations(target_engine=None) -> None:
    """Safely adds Phase 4 and multi-tenant user_id columns to existing SQLite tables without data loss."""
    eng = target_engine or engine
    if not str(eng.url).startswith("sqlite"):
        return

    with eng.begin() as conn:
        for tbl in ("sessions", "messages", "research_drafts"):
            tbl_exists = conn.execute(
                text(f"SELECT name FROM sqlite_master WHERE type='table' AND name='{tbl}'")
            ).fetchone()
            if not tbl_exists:
                continue
            cols = {row[1] for row in conn.execute(text(f"PRAGMA table_info({tbl})")).fetchall()}
            if "user_id" not in cols:
                conn.execute(text(f"ALTER TABLE {tbl} ADD COLUMN user_id VARCHAR(36)"))

        table_exists = conn.execute(
            text("SELECT name FROM sqlite_master WHERE type='table' AND name='research_drafts'")
        ).fetchone()
        if not table_exists:
            return

        existing_cols = {
            row[1]
            for row in conn.execute(text("PRAGMA table_info(research_drafts)")).fetchall()
        }
        for col_name, col_ddl in _RESEARCH_DRAFT_MIGRATIONS:
            if col_name not in existing_cols:
                conn.execute(text(f"ALTER TABLE research_drafts ADD COLUMN {col_name} {col_ddl}"))


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
