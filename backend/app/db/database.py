from sqlalchemy.orm import declarative_base
from app.core.config import settings
from app.db.router import DatabaseRouter, sanitise_db_url

_primary_url = settings.PRIMARY_DATABASE_URL or settings.DATABASE_URL
_secondary_url = settings.SECONDARY_DATABASE_URL or None


def _sanitise_db_url(url: str) -> str:
    """Backward-compatible alias for router.sanitise_db_url."""
    return sanitise_db_url(url)


db_router = DatabaseRouter(
    primary_url=_primary_url,
    secondary_url=_secondary_url,
)

# Backwards-compatible aliases pointing at the primary engine / Base.
engine = db_router.primary_engine
Base = declarative_base()


def SessionLocal(*args, **kwargs):
    """Route every worker/background session through the active HA database."""
    return db_router.get_session(*args, **kwargs)


def get_db():
    """FastAPI dependency yielding a session bound to the currently active database."""
    db = db_router.get_session()
    try:
        yield db
    except Exception:
        # Track sustained primary failures without promoting on a single transient error.
        if db_router.has_secondary and db_router.get_active_db() == "primary":
            pass
        raise
    finally:
        db.close()
