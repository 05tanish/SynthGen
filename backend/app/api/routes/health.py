from fastapi import APIRouter, Depends, BackgroundTasks, Header, HTTPException
from sqlalchemy.orm import Session
from app.db.database import get_db
from app.cache.redis import get_redis_client
from app.core.logging import logger
from app.core.config import settings
from datetime import datetime
import sys

router = APIRouter()

@router.get("/health")
def health_check(deep: bool = False):
    """
    Health check endpoint with Redis-cached DB status so external uptime monitors
    do not keep serverless PostgreSQL (Neon) awake 24/7.
    Pass `?deep=true` to force an immediate live database ping.
    """
    from app.cache.cache_service import CacheService
    from app.db.database import SessionLocal

    health_status = {
        "status": "healthy",
        "timestamp": datetime.utcnow().isoformat(),
        "version": "1.0.0",
        "environment": getattr(settings, 'ENVIRONMENT', 'production'),
        "services": {
            "database": "unknown",
            "redis": "unknown",
            "llm_provider": settings.LLM_PROVIDER
        }
    }

    # Check Redis first (zero DB compute cost)
    try:
        redis_client = get_redis_client()
        redis_client.ping()
        health_status["services"]["redis"] = "connected"
    except Exception as e:
        logger.warning(f"Redis health check failed: {e}")
        health_status["services"]["redis"] = "disconnected"
        health_status["status"] = "degraded"

    # Reuse cached DB status unless `?deep=true` (prevents uptime pings from burning Neon CU-hrs)
    cached_db = None if deep else CacheService.get_health_db_status()
    if cached_db in ("connected", "disconnected"):
        health_status["services"]["database"] = cached_db
        health_status["services"]["database_check_cached"] = True
    else:
        db = SessionLocal()
        try:
            from sqlalchemy import text
            result = db.execute(text("SELECT 1"))
            result.fetchone()
            health_status["services"]["database"] = "connected"
            CacheService.set_health_db_status("connected", ttl_seconds=settings.HEALTH_DB_CACHE_SECONDS)
        except Exception as e:
            logger.error(f"Database health check failed: {e}")
            health_status["services"]["database"] = "disconnected"
            CacheService.set_health_db_status("disconnected", ttl_seconds=60)
        finally:
            db.close()

    if health_status["services"]["database"] == "disconnected":
        health_status["status"] = "unhealthy"

    return health_status


@router.get("/health/simple")
def simple_health_check():
    """
    Simple health check that just returns OK.
    Useful for basic uptime monitoring without dependencies.
    """
    return {"status": "ok"}


@router.get("/health/database")
def database_redundancy_health(
    x_admin_token: str = Header(default=None, alias="X-Admin-Token"),
    include_consistency: bool = False,
):
    """Protected database redundancy & replication health endpoint.

    Never exposes connection URLs, host credentials, or secrets.
    Requires `X-Admin-Token` matching `ADMIN_HEALTH_TOKEN` when configured.
    """
    from sqlalchemy import text
    from app.db.database import db_router
    from app.db.migrations import get_applied_migrations
    from app.db.replication import verify_consistency

    if settings.ADMIN_HEALTH_TOKEN:
        if not x_admin_token or x_admin_token != settings.ADMIN_HEALTH_TOKEN:
            raise HTTPException(status_code=403, detail="Admin health token required.")

    ha_state = db_router.get_ha_state()
    primary_health = db_router.check_health("primary")
    secondary_health = db_router.check_health("secondary")

    def _read_repl_stats(role: str):
        if role == "secondary" and not db_router.has_secondary:
            return None
        eng = db_router.get_engine(role)
        try:
            with eng.connect() as conn:
                pending = conn.execute(
                    text("SELECT COUNT(*) FROM replication_outbox WHERE source_db=:s AND status='PENDING'"),
                    {"s": role},
                ).scalar()
                failed = conn.execute(
                    text("SELECT COUNT(*) FROM replication_outbox WHERE source_db=:s AND status='FAILED'"),
                    {"s": role},
                ).scalar()
                conflicts = conn.execute(
                    text("SELECT COUNT(*) FROM replication_outbox WHERE source_db=:s AND status='CONFLICT'"),
                    {"s": role},
                ).scalar()
                cp_rows = conn.execute(
                    text(
                        "SELECT peer_name, last_applied_outbox_id, last_applied_at, last_lag_ms, last_error "
                        "FROM replication_checkpoints"
                    )
                ).mappings().all()
            return {
                "migrations": sorted(get_applied_migrations(eng).keys()),
                "pending_events": int(pending or 0),
                "failed_events": int(failed or 0),
                "conflict_events": int(conflicts or 0),
                "checkpoints": [
                    {
                        "peer_name": r["peer_name"],
                        "last_applied_outbox_id": r["last_applied_outbox_id"],
                        "last_applied_at": str(r["last_applied_at"]) if r["last_applied_at"] else None,
                        "last_lag_ms": r["last_lag_ms"],
                        "last_error": r["last_error"],
                    }
                    for r in cp_rows
                ],
            }
        except Exception as exc:
            return {"error": type(exc).__name__}

    payload = {
        "active_db": db_router.get_active_db(),
        "epoch": db_router.get_epoch(),
        "redundancy_configured": db_router.has_secondary,
        "failover_enabled": db_router.failover_enabled,
        "failure_threshold": db_router.failure_threshold,
        "consecutive_primary_failures": ha_state.get("consecutive_primary_failures", 0),
        "last_failover": ha_state.get("last_failover"),
        "last_failover_reason": ha_state.get("last_failover_reason"),
        "last_failback": ha_state.get("last_failback"),
        "last_failback_reason": ha_state.get("last_failback_reason"),
        "primary": primary_health,
        "secondary": secondary_health,
        "primary_replication": _read_repl_stats("primary") if primary_health["status"] == "healthy" else None,
        "secondary_replication": _read_repl_stats("secondary") if secondary_health["status"] == "healthy" else None,
        "schema_drift": (
            db_router.schema_drift_report()
            if (primary_health["status"] == "healthy" and secondary_health["status"] == "healthy")
            else None
        ),
        "consistency": (
            verify_consistency(db_router.primary_engine, db_router.secondary_engine)
            if (include_consistency and primary_health["status"] == "healthy" and secondary_health["status"] == "healthy")
            else None
        ),
        "backup_note": "A standby database does not replace independent backups; schedule logical snapshots via scripts/db_redundancy.py backup.",
    }
    return payload


@router.get("/health/llm")
def llm_health_check():
    """Check if LLM service is properly configured"""
    
    try:
        # Check if API key is set
        if not settings.LLM_API_KEY or settings.LLM_API_KEY == "":
            return {
                "status": "error",
                "provider": settings.LLM_PROVIDER,
                "model": settings.LLM_MODEL,
                "error": "LLM_API_KEY environment variable is not set"
            }
        
        # Check if API key looks valid (not a placeholder)
        if "placeholder" in settings.LLM_API_KEY.lower() or "your_" in settings.LLM_API_KEY.lower():
            return {
                "status": "error",
                "provider": settings.LLM_PROVIDER,
                "model": settings.LLM_MODEL,
                "error": "LLM_API_KEY appears to be a placeholder value"
            }
        
        # Try to initialize the LLM
        try:
            from app.core.llm_provider import LLMProvider
            llm = LLMProvider.get_llm(temperature=0.0)
            return {
                "status": "ok",
                "provider": settings.LLM_PROVIDER,
                "model": settings.LLM_MODEL,
                "api_key_length": len(settings.LLM_API_KEY),
                "api_key_prefix": settings.LLM_API_KEY[:10] + "..." if len(settings.LLM_API_KEY) > 10 else "too_short"
            }
        except Exception as e:
            logger.error(f"LLM initialization failed: {e}", exc_info=True)
            return {
                "status": "error",
                "provider": settings.LLM_PROVIDER,
                "model": settings.LLM_MODEL,
                "error": f"Failed to initialize LLM: {str(e)}"
            }
            
    except Exception as e:
        logger.error(f"LLM health check failed: {e}", exc_info=True)
        return {
            "status": "error",
            "error": str(e)
        }


@router.get("/test-background")
async def test_background_task(background_tasks: BackgroundTasks):
    """Test if background tasks are working"""
    import time
    from app.core.logging import logger
    
    def test_task():
        logger.info("=" * 80)
        logger.info("🧪 TEST BACKGROUND TASK STARTED")
        logger.info("=" * 80)
        time.sleep(2)
        logger.info("=" * 80)
        logger.info("✓ TEST BACKGROUND TASK COMPLETED")
        logger.info("=" * 80)
    
    logger.info("Adding test background task to queue...")
    background_tasks.add_task(test_task)
    logger.info("Test background task added to queue")
    
    return {"message": "Test background task queued - check logs in 2 seconds"}
