from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker, declarative_base
from app.core.config import settings
from urllib.parse import urlparse, urlencode, parse_qs, urlunparse

def _sanitise_db_url(url: str) -> str:
    """Strip query params unsupported by psycopg2 (e.g. channel_binding from Neon URLs)."""
    # urlparse/urlunparse normalizes sqlite:/// paths to sqlite:/ paths,
    # which SQLAlchemy rejects. SQLite URLs need no PostgreSQL query cleanup.
    if url.startswith("sqlite:"):
        return url
    _UNSUPPORTED = {"channel_binding"}
    parsed = urlparse(url)
    qs = parse_qs(parsed.query, keep_blank_values=True)
    filtered = {k: v for k, v in qs.items() if k not in _UNSUPPORTED}
    clean = parsed._replace(query=urlencode(filtered, doseq=True))
    return urlunparse(clean)

_db_url = _sanitise_db_url(settings.DATABASE_URL)
if _db_url.startswith("sqlite"):
    connect_args = {"check_same_thread": False}
    pool_options = {}
else:
    # Neon transaction poolers reject statement_timeout as a connection startup
    # option. Apply it locally when each transaction begins instead.
    connect_args = {"connect_timeout": 10}
    pool_options = {
        "pool_size": settings.DB_POOL_SIZE,
        "max_overflow": settings.DB_MAX_OVERFLOW,
        "pool_timeout": settings.DB_POOL_TIMEOUT_SECONDS,
    }

engine = create_engine(
    _db_url,
    connect_args=connect_args,
    pool_pre_ping=True,
    pool_recycle=300,
    **pool_options,
)
if not _db_url.startswith("sqlite"):
    @event.listens_for(engine, "begin")
    def _set_transaction_statement_timeout(connection):
        timeout_ms = max(1, settings.DB_STATEMENT_TIMEOUT_MS)
        connection.exec_driver_sql(
            f"SET LOCAL statement_timeout = '{timeout_ms}ms'"
        )

SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
Base = declarative_base()

def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
