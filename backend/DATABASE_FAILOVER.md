# SynthGen Database Failover, Replication & Recovery Guide

## 1. Architecture Summary

- **Engine:** SQLAlchemy ORM (`psycopg2` for PostgreSQL / Neon in production; SQLite for local dev & isolated tests).
- **Application Tables (FK order):** `users`, `templates`, `api_keys`, `datasets`, `jobs`.
- **Redundancy Tables (created independently on both DBs via `app/db/migrations.py`):**
  - `schema_migrations` — independent migration version & SHA-256 checksum ledger.
  - `replication_outbox` — atomic transactional outbox written inside the same DB transaction as every `INSERT`, `UPDATE`, and `DELETE`.
  - `replication_checkpoints` — durable checkpoint + lag tracking per direction (`primary_to_secondary`, `secondary_to_primary`).
  - `replication_conflicts` — explicit conflict audit trail during failback.
- **Why Transactional Outbox instead of Native Logical Replication?**
  Neon serverless PostgreSQL does not support arbitrary cross-provider physical streaming replication, and persistent logical replication slots prevent Neon from scaling to zero (exhausting the 100 CU-hrs/month allowance). The transactional outbox is provider-agnostic, atomic, idempotent, preserves PKs/FKs, and allows both DBs to sleep when idle.
- **Split-Brain Prevention:** Single-writer monotonic fencing `epoch` + `active_db` state stored in Redis (`synthgen:db_ha_state`). Multi-instance production deployments **must** configure `UPSTASH_REDIS_URL`.

## 2. Environment Variables

```env
PRIMARY_DATABASE_URL=<existing Neon/Postgres URL>   # optional fallback to DATABASE_URL
SECONDARY_DATABASE_URL=<independent Postgres URL>   # e.g. Supabase, Railway Postgres, RDS, or separate Neon project
DB_FAILOVER_ENABLED=true
DB_FAILOVER_FAILURE_THRESHOLD=3                     # sustained failures required before promotion
DB_FAILOVER_COOLDOWN_SECONDS=30
DB_REPLICATION_BATCH_SIZE=200
DB_REPLICATION_MAX_RETRIES=5
DB_CONFLICT_POLICY=secondary_wins_during_failback   # secondary_wins_during_failback | latest_timestamp_wins | manual_review
ADMIN_HEALTH_TOKEN=<strong-random-token>            # protects GET /api/health/database
```

Never commit credentials. `DatabaseRouter` masks URLs in all logs and health responses and refuses to start if `SECONDARY_DATABASE_URL` points to the same database fingerprint as primary.

## 3. Setup & Operations Workflow

1. **Create an independent secondary PostgreSQL database** (separate project/provider from primary).
2. **Initialize schemas on both DBs:**
   ```bash
   cd backend
   ./venv/bin/python -m scripts.db_redundancy migrate
   ```
3. **Preview & run initial data copy (FK order, batched, preserves PKs/timestamps, never overwrites newer target rows):**
   ```bash
   ./venv/bin/python -m scripts.db_redundancy initial-sync --dry-run
   ./venv/bin/python -m scripts.db_redundancy initial-sync
   ```
4. **Verify row counts, digests & schema compatibility:**
   ```bash
   ./venv/bin/python -m scripts.db_redundancy verify
   ```
5. **Run continuous outbox replication (cron/scheduled worker or on-demand):**
   ```bash
   ./venv/bin/python -m scripts.db_redundancy replicate --direction primary_to_secondary
   ```
6. **Monitor health (protected):**
   ```bash
   curl -H "X-Admin-Token: $ADMIN_HEALTH_TOKEN" "https://<api>/api/health/database?include_consistency=true"
   ```
7. **Safe Failback (when primary recovers after outage):**
   ```bash
   ./venv/bin/python -m scripts.db_redundancy failback --dry-run
   ./venv/bin/python -m scripts.db_redundancy failback --policy secondary_wins_during_failback
   ```
   If any conflict, schema mismatch, pending event, or consistency failure occurs, secondary stays active.

## 4. Independent Backups (RPO / RTO)

A standby database does not protect against accidental deletions or application bugs replicated to both DBs.
Schedule independent logical backups:

```bash
./venv/bin/python -m scripts.db_redundancy backup --out backups/synthgen_$(date -u +%Y%m%d).json
```

Recommended baseline policy:
- **Schedule:** Daily snapshot to object storage with versioning enabled (e.g., S3/R2/GCS).
- **Retention:** 30 daily, 12 monthly backups.
- **Restore verification:** Quarterly dry-run restore into an isolated scratch DB + `verify`.
- **Target RPO:** ≤ outbox replication interval for failover; ≤ 24h for logical backup recovery (zero data loss is NOT claimed without synchronous commit replication).
- **Target RTO:** < 2 minutes for threshold-gated failover; < 15 minutes for verified failback or backup restore.
