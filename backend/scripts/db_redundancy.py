"""Operator CLI for SynthGen primary/secondary database redundancy.

Safe by design: NEVER prints credentials, NEVER drops tables, and supports
--dry-run on initial-sync and failback.

Usage:
    cd backend
    ./venv/bin/python -m scripts.db_redundancy status
    ./venv/bin/python -m scripts.db_redundancy migrate
    ./venv/bin/python -m scripts.db_redundancy initial-sync --dry-run
    ./venv/bin/python -m scripts.db_redundancy replicate
    ./venv/bin/python -m scripts.db_redundancy verify
    ./venv/bin/python -m scripts.db_redundancy failback --dry-run
    ./venv/bin/python -m scripts.db_redundancy backup --out backups/synthgen_backup.json
"""

import argparse
import json
from pathlib import Path

from app.db.database import db_router
from app.db.migrations import apply_migrations
from app.db.replication import (
    export_backup_snapshot,
    failback_to_primary,
    initial_data_sync,
    replicate_pending_events,
    verify_consistency,
)


def main():
    parser = argparse.ArgumentParser(description="SynthGen DB Redundancy & Recovery CLI")
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("status")
    sub.add_parser("migrate")

    p_sync = sub.add_parser("initial-sync")
    p_sync.add_argument("--batch-size", type=int, default=200)
    p_sync.add_argument("--dry-run", action="store_true")

    p_repl = sub.add_parser("replicate")
    p_repl.add_argument("--direction", choices=["primary_to_secondary", "secondary_to_primary"], default="primary_to_secondary")
    p_repl.add_argument("--batch-size", type=int, default=200)

    sub.add_parser("verify")

    p_fb = sub.add_parser("failback")
    p_fb.add_argument("--policy", choices=["secondary_wins_during_failback", "latest_timestamp_wins", "manual_review"], default=None)
    p_fb.add_argument("--dry-run", action="store_true")

    p_bk = sub.add_parser("backup")
    p_bk.add_argument("--role", choices=["primary", "secondary"], default=None)
    p_bk.add_argument("--out", default="backups/synthgen_logical_backup.json")

    args = parser.parse_args()

    if args.cmd == "status":
        result = {
            "active_db": db_router.get_active_db(),
            "epoch": db_router.get_epoch(),
            "redundancy_configured": db_router.has_secondary,
            "primary": db_router.check_health("primary"),
            "secondary": db_router.check_health("secondary"),
            "ha_state": db_router.get_ha_state(),
        }
    elif args.cmd == "migrate":
        result = {"primary": apply_migrations(db_router.primary_engine, db_role="primary")}
        if db_router.has_secondary:
            result["secondary"] = apply_migrations(db_router.secondary_engine, db_role="secondary")
    elif args.cmd == "initial-sync":
        if not db_router.has_secondary:
            raise SystemExit("SECONDARY_DATABASE_URL is not configured.")
        result = initial_data_sync(
            db_router.primary_engine, db_router.secondary_engine,
            batch_size=args.batch_size, dry_run=args.dry_run,
        )
    elif args.cmd == "replicate":
        result = replicate_pending_events(
            db_router, direction=args.direction, batch_size=args.batch_size,
        )
    elif args.cmd == "verify":
        if not db_router.has_secondary:
            raise SystemExit("SECONDARY_DATABASE_URL is not configured.")
        result = verify_consistency(db_router.primary_engine, db_router.secondary_engine)
    elif args.cmd == "failback":
        result = failback_to_primary(db_router, conflict_policy=args.policy, dry_run=args.dry_run)
    elif args.cmd == "backup":
        eng = db_router.get_engine(args.role)
        result = export_backup_snapshot(eng, Path(args.out))
    else:
        raise SystemExit(f"Unknown command: {args.cmd}")

    print(json.dumps(result, indent=2, default=str))


if __name__ == "__main__":
    main()
