from fastapi import APIRouter, Depends, BackgroundTasks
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
