from pydantic_settings import BaseSettings, SettingsConfigDict
from typing import Optional

class Settings(BaseSettings):
    PROJECT_NAME: str = "Agentic AI Synthetic Data Generator"
    
    # DB (Primary + Optional Secondary Standby for Failover & Recovery)
    DATABASE_URL: str = "sqlite:///./app.db"
    PRIMARY_DATABASE_URL: Optional[str] = None
    SECONDARY_DATABASE_URL: Optional[str] = None
    DB_POOL_SIZE: int = 5
    DB_MAX_OVERFLOW: int = 5
    DB_POOL_TIMEOUT_SECONDS: int = 30
    DB_STATEMENT_TIMEOUT_MS: int = 30000
    DB_FAILOVER_ENABLED: bool = True
    DB_FAILOVER_FAILURE_THRESHOLD: int = 3
    DB_FAILOVER_COOLDOWN_SECONDS: int = 30
    DB_REPLICATION_BATCH_SIZE: int = 200
    DB_REPLICATION_MAX_RETRIES: int = 5
    DB_CONFLICT_POLICY: str = "secondary_wins_during_failback"  # secondary_wins_during_failback | latest_timestamp_wins | manual_review
    ADMIN_HEALTH_TOKEN: Optional[str] = None

    # API rate limits (Redis is shared across app replicas when configured).
    RATE_LIMIT_WINDOW_SECONDS: int = 60
    RATE_LIMIT_PER_IP: int = 120
    RATE_LIMIT_PER_USER: int = 240
    RATE_LIMIT_PER_GUEST_SESSION: int = 60
    TRUST_PROXY_HEADERS: bool = False
    CLOUDFLARE_ORIGIN_VERIFY_SECRET: Optional[str] = None
    
    # Redis & Zero-Idle DB Safeguards (keeps serverless Postgres like Neon suspended when idle)
    UPSTASH_REDIS_URL: str = ""
    UPSTASH_REDIS_TOKEN: Optional[str] = None  # Not needed for local Redis
    WORKER_REDIS_POLL_SECONDS: int = 15  # Check Redis (not DB) every 15s when idle
    DB_RECONCILE_INTERVAL_SECONDS: int = 0  # 0 = only check DB on startup & Redis enqueue (lets Neon scale to zero!)
    USER_CACHE_TTL_SECONDS: int = 300  # Cache authenticated user lookups in Redis for 5 min
    HEALTH_DB_CACHE_SECONDS: int = 300  # Avoid waking Neon every 30s from uptime monitors
    
    # LLM
    LLM_PROVIDER: str = "groq"
    LLM_API_KEY: str = ""
    LLM_MODEL: str = "openai/gpt-oss-20b"
    
    # Langfuse Observability (optional)
    LANGFUSE_SECRET_KEY: Optional[str] = None
    LANGFUSE_PUBLIC_KEY: Optional[str] = None
    LANGFUSE_HOST: str = "https://cloud.langfuse.com"  # or self-hosted URL
    LANGFUSE_ENABLED: bool = True  # Set to False to disable
    
    # Generator Settings
    MAX_ITERATIONS: int = 1   # Keep at 1 in production — GaussianCopula doesn't benefit from retries, and each retry adds LLM calls that can hang
    QUALITY_THRESHOLD: float = 0.55  # Slightly lower threshold — GaussianCopula won't always hit 0.65
    MAX_CONCURRENT_JOBS: int = 2  # Limit simultaneous SDV model training

    # Prompt-Based Seed Generation & Task-Aware ML Utility Eligibility
    PROMPT_SEED_DEFAULT_ROWS: int = 1000
    PROMPT_SEED_MIN_ROWS: int = 20
    PROMPT_SEED_MAX_ROWS: int = 5000
    ML_UTILITY_MIN_USABLE_ROWS_CLASSIFICATION: int = 20
    ML_UTILITY_MIN_USABLE_ROWS_REGRESSION: int = 20
    ML_UTILITY_MIN_SAMPLES_PER_CLASS: int = 3
    ML_UTILITY_MIN_HOLDOUT_ROWS: int = 4
    
    # Other settings
    FILE_STORAGE_PATH: str = "./storage"
    MAX_UPLOAD_SIZE_MB: int = 50
    RESEND_API_KEY: Optional[str] = None
    
    # Cloudinary (file storage)
    CLOUDINARY_CLOUD_NAME: str = ""
    CLOUDINARY_API_KEY: str = ""
    CLOUDINARY_API_SECRET: str = ""
    
    # Auth
    SECRET_KEY: str = "changeme-insecure-default-please-set-in-env"
    ALGORITHM: str = "HS256"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 60 * 24 * 7 # 7 days
    GOOGLE_CLIENT_ID: str = ""  # No default - must be set in .env
    
    # Frontend URL for CORS
    FRONTEND_URL: Optional[str] = None

    model_config = SettingsConfigDict(env_file=(".env", "../.env"), env_file_encoding="utf-8", extra="ignore")

settings = Settings()
