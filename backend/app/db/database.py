from sqlalchemy import create_engine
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
    # Apply statement_timeout on every PostgreSQL connection so a single slow
    # query cannot hold a pooled connection indefinitely.
    connect_args = {
        "connect_timeout": 10,
        "options": f"-c statement_timeout={settings.DB_STATEMENT_TIMEOUT_MS}",
    }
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
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
Base = declarative_base()

def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
