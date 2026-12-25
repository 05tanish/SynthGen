"""Initial data synchronization, continuous transactional-outbox replication,
conflict detection/resolution, consistency verification, backup export, and
safe secondary-to-primary failback.
"""

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy import Boolean, DateTime, Enum as SQLEnum, JSON, select, text
from sqlalchemy.engine import Engine

from app.core.config import settings
from app.core.logging import logger
from app.db.migrations import APP_TABLE_ORDER, compare_schemas, sync_postgres_sequences


def _parse_iso_dt(value: Any) -> Optional[datetime]:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    if isinstance(value, str):
        try:
            dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
            return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
        except ValueError:
            return None
    return None


def _coerce_row_for_table(table, row_dict: Dict[str, Any]) -> Dict[str, Any]:
    """Convert JSON-serialized or legacy column values into SQLAlchemy-bindable types."""
    coerced: Dict[str, Any] = {}
    for col in table.columns:
        if col.name not in row_dict:
            continue
        val = row_dict[col.name]
        if val is None:
            coerced[col.name] = None
        elif isinstance(col.type, DateTime):
            coerced[col.name] = _parse_iso_dt(val)
        elif isinstance(col.type, Boolean):
            coerced[col.name] = bool(val) if not isinstance(val, str) else val.lower() in {"1", "true", "t", "yes"}
        elif isinstance(col.type, JSON) and isinstance(val, str):
            try:
                coerced[col.name] = json.loads(val)
            except (ValueError, TypeError):
                coerced[col.name] = val
        elif isinstance(col.type, SQLEnum) and col.type.enum_class is not None:
            if isinstance(val, col.type.enum_class):
                coerced[col.name] = val
            else:
                try:
                    coerced[col.name] = col.type.enum_class(val)
                except ValueError:
                    coerced[col.name] = col.type.enum_class(str(val).upper())
        else:
            coerced[col.name] = val
    return coerced


def _row_to_canonical_dict(table, mapping: Dict[str, Any]) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    for col in table.columns:
        v = mapping.get(col.name)
        if isinstance(v, datetime):
            dt = v if v.tzinfo else v.replace(tzinfo=timezone.utc)
            out[col.name] = dt.astimezone(timezone.utc).isoformat()
        elif isinstance(col.type, DateTime) and isinstance(v, str):
            dt = _parse_iso_dt(v)
            out[col.name] = dt.astimezone(timezone.utc).isoformat() if dt else v
        elif isinstance(col.type, Boolean) and v is not None:
            out[col.name] = bool(v) if not isinstance(v, str) else v.lower() in {"1", "true", "t", "yes"}
        elif isinstance(col.type, JSON) and isinstance(v, str):
            try:
                out[col.name] = json.loads(v)
            except (ValueError, TypeError):
                out[col.name] = v
        elif hasattr(v, "value"):
            out[col.name] = str(v.value).upper()
        elif isinstance(col.type, SQLEnum) and isinstance(v, str):
            out[col.name] = v.upper()
        else:
            out[col.name] = v
    return out


def _select_raw_rows(conn, table, *, pk_col, limit: Optional[int] = None, offset: int = 0) -> List[Dict[str, Any]]:
    """Read rows using raw SQL text so legacy enum casing (e.g. 'failed') never crashes."""
    cols_sql = ", ".join(f'"{c.name}"' for c in table.columns)
    sql = f'SELECT {cols_sql} FROM "{table.name}" ORDER BY "{pk_col.name}" ASC'
    params: Dict[str, Any] = {}
    if limit is not None:
        sql += " LIMIT :lim OFFSET :off"
        params = {"lim": int(limit), "off": int(offset)}
    return [dict(r) for r in conn.execute(text(sql), params).mappings().all()]


def _select_raw_by_pk(conn, table, pk_col, pk_val) -> Optional[Dict[str, Any]]:
    cols_sql = ", ".join(f'"{c.name}"' for c in table.columns)
    row = conn.execute(
        text(f'SELECT {cols_sql} FROM "{table.name}" WHERE "{pk_col.name}" = :pk'),
        {"pk": pk_val},
    ).mappings().first()
    return dict(row) if row is not None else None


def _canonical_row_digest(row_dict: Dict[str, Any]) -> str:
    payload = json.dumps(row_dict, sort_keys=True, default=str, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _upsert_row(conn, table, row_dict: Dict[str, Any], *, overwrite_newer: bool = False) -> str:
    """Idempotently INSERT or UPDATE one row preserving PKs/timestamps/nulls.

    Returns 'inserted', 'updated', 'skipped_unchanged', or 'skipped_target_newer'.
    """
    coerced = _coerce_row_for_table(table, row_dict)
    pk_col = list(table.primary_key.columns)[0]
    pk_val = coerced[pk_col.name]

    existing = _select_raw_by_pk(conn, table, pk_col, pk_val)
    if existing is None:
        conn.execute(table.insert().values(**coerced))
        return "inserted"

    existing_canon = _row_to_canonical_dict(table, existing)
    incoming_canon = _row_to_canonical_dict(table, coerced)
    if _canonical_row_digest(existing_canon) == _canonical_row_digest(incoming_canon):
        return "skipped_unchanged"

    if not overwrite_newer:
        ts_col = "updated_at" if "updated_at" in table.c else ("created_at" if "created_at" in table.c else None)
        if ts_col:
            ex_dt = _parse_iso_dt(existing_canon.get(ts_col))
            in_dt = _parse_iso_dt(incoming_canon.get(ts_col))
            if ex_dt and in_dt and ex_dt > in_dt:
                return "skipped_target_newer"

    update_vals = {k: v for k, v in coerced.items() if k != pk_col.name}
    conn.execute(table.update().where(pk_col == pk_val).values(**update_vals))
    return "updated"


def initial_data_sync(
    source_engine: Engine,
    target_engine: Engine,
    *,
    batch_size: Optional[int] = None,
    dry_run: bool = False,
    skip_schema_check: bool = False,
) -> Dict[str, Any]:
    """Copy all application tables from source -> target in FK topological order.

    Batched, idempotent, preserves PKs/timestamps/nulls, and never overwrites
    newer existing target records.
    """
    from app.db.database import Base
    from app.models import api_key, dataset, job, replication, template, user  # noqa: F401

    bs = max(1, int(batch_size or settings.DB_REPLICATION_BATCH_SIZE))
    if not skip_schema_check:
        schema_diff = compare_schemas(source_engine, target_engine)
        if not schema_diff["compatible"]:
            return {
                "status": "FAILED_SCHEMA_MISMATCH",
                "schema_diff": schema_diff,
                "tables": {},
            }

    table_reports: Dict[str, Any] = {}
    for table_name in APP_TABLE_ORDER:
        table = Base.metadata.tables[table_name]
        pk_col = list(table.primary_key.columns)[0]
        counts = {"source_rows": 0, "inserted": 0, "updated": 0, "skipped_unchanged": 0, "skipped_target_newer": 0}
        offset = 0

        while True:
            with source_engine.connect() as src_conn:
                rows = _select_raw_rows(src_conn, table, pk_col=pk_col, limit=bs, offset=offset)
            if not rows:
                break
            counts["source_rows"] += len(rows)

            if not dry_run:
                with target_engine.begin() as tgt_conn:
                    for row in rows:
                        outcome = _upsert_row(tgt_conn, table, row, overwrite_newer=False)
                        counts[outcome] += 1
            offset += len(rows)

        table_reports[table_name] = counts

    seq_report = {"skipped": True}
    if not dry_run:
        seq_report = sync_postgres_sequences(target_engine, APP_TABLE_ORDER)

    verification = verify_consistency(source_engine, target_engine, skip_schema_check=skip_schema_check) if not dry_run else None
    return {
        "status": "DRY_RUN_COMPLETE" if dry_run else ("COMPLETED" if (verification or {}).get("consistent") else "COMPLETED_WITH_DRIFT"),
        "dry_run": dry_run,
        "batch_size": bs,
        "tables": table_reports,
        "sequences": seq_report,
        "verification": verification,
        "timestamp_utc": datetime.now(timezone.utc).isoformat(),
    }


def verify_consistency(
    primary_engine: Engine,
    secondary_engine: Engine,
    *,
    skip_schema_check: bool = False,
) -> Dict[str, Any]:
    """Compare schema, per-table row counts, and canonical row digests across both DBs."""
    from app.db.database import Base
    from app.models import api_key, dataset, job, replication, template, user  # noqa: F401

    if skip_schema_check:
        schema_diff = {"compatible": True, "skipped": True}
        all_consistent = True
    else:
        schema_diff = compare_schemas(primary_engine, secondary_engine)
        all_consistent = bool(schema_diff["compatible"])
    per_table: Dict[str, Any] = {}

    for table_name in APP_TABLE_ORDER:
        table = Base.metadata.tables[table_name]
        pk_col = list(table.primary_key.columns)[0]
        with primary_engine.connect() as p_conn:
            p_rows = [
                _row_to_canonical_dict(table, r)
                for r in _select_raw_rows(p_conn, table, pk_col=pk_col)
            ]
        with secondary_engine.connect() as s_conn:
            s_rows = [
                _row_to_canonical_dict(table, r)
                for r in _select_raw_rows(s_conn, table, pk_col=pk_col)
            ]
        p_hash = hashlib.sha256(json.dumps(p_rows, sort_keys=True, default=str).encode("utf-8")).hexdigest()
        s_hash = hashlib.sha256(json.dumps(s_rows, sort_keys=True, default=str).encode("utf-8")).hexdigest()
        match = (len(p_rows) == len(s_rows)) and (p_hash == s_hash)
        if not match:
            all_consistent = False
        per_table[table_name] = {
            "primary_rows": len(p_rows),
            "secondary_rows": len(s_rows),
            "primary_digest": p_hash[:16],
            "secondary_digest": s_hash[:16],
            "consistent": match,
        }

    return {
        "consistent": all_consistent,
        "schema_compatible": schema_diff["compatible"],
        "schema_diff": schema_diff,
        "tables": per_table,
        "checked_at_utc": datetime.now(timezone.utc).isoformat(),
    }


def _update_checkpoint(
    engine: Engine,
    peer_name: str,
    *,
    last_outbox_id: int,
    last_event_id: Optional[str],
    lag_ms: Optional[int],
    last_error: Optional[str],
) -> None:
    now = datetime.now(timezone.utc)
    with engine.begin() as conn:
        existing = conn.execute(
            text("SELECT peer_name FROM replication_checkpoints WHERE peer_name = :p"),
            {"p": peer_name},
        ).fetchone()
        if existing:
            conn.execute(
                text(
                    "UPDATE replication_checkpoints "
                    "SET last_applied_outbox_id = :oid, last_applied_event_id = :eid, "
                    "last_applied_at = :at, last_lag_ms = :lag, last_error = :err, updated_at = :at "
                    "WHERE peer_name = :p"
                ),
                {"p": peer_name, "oid": last_outbox_id, "eid": last_event_id, "at": now, "lag": lag_ms, "err": last_error},
            )
        else:
            conn.execute(
                text(
                    "INSERT INTO replication_checkpoints "
                    "(peer_name, last_applied_outbox_id, last_applied_event_id, last_applied_at, last_lag_ms, last_error, updated_at) "
                    "VALUES (:p, :oid, :eid, :at, :lag, :err, :at)"
                ),
                {"p": peer_name, "oid": last_outbox_id, "eid": last_event_id, "at": now, "lag": lag_ms, "err": last_error},
            )


def _record_conflict(
    audit_engine: Engine,
    *,
    event_id: str,
    table_name: str,
    row_pk: str,
    operation: str,
    source_payload: Optional[Dict[str, Any]],
    target_payload: Optional[Dict[str, Any]],
    resolution: str,
    reason: str,
) -> None:
    now = datetime.now(timezone.utc)
    with audit_engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO replication_conflicts "
                "(event_id, table_name, row_pk, operation, source_payload, target_payload, resolution, reason, resolved_at, created_at) "
                "VALUES (:eid, :tbl, :pk, :op, :src, :tgt, :res, :rsn, :res_at, :at)"
            ),
            {
                "eid": event_id,
                "tbl": table_name,
                "pk": str(row_pk),
                "op": operation,
                "src": json.dumps(source_payload) if source_payload is not None else None,
                "tgt": json.dumps(target_payload) if target_payload is not None else None,
                "res": resolution,
                "rsn": reason,
                "res_at": None if resolution == "UNRESOLVED" else now,
                "at": now,
            },
        )


def replicate_pending_events(
    router,
    *,
    direction: str = "primary_to_secondary",
    batch_size: Optional[int] = None,
    max_retries: Optional[int] = None,
    conflict_policy: Optional[str] = None,
    detect_conflicts: bool = False,
) -> Dict[str, Any]:
    """Replay durable outbox events in strict order with idempotency & checkpoints.

    Events are marked APPLIED ONLY after the target DB durably commits them.
    """
    from app.db.database import Base
    from app.models import api_key, dataset, job, replication, template, user  # noqa: F401

    if not router.has_secondary:
        return {"status": "SKIPPED_NO_SECONDARY", "applied": 0, "failed": 0, "conflicts": 0}

    src_role, tgt_role = (
        ("primary", "secondary") if direction == "primary_to_secondary" else ("secondary", "primary")
    )
    src_engine = router.get_engine(src_role)
    tgt_engine = router.get_engine(tgt_role)
    bs = max(1, int(batch_size or settings.DB_REPLICATION_BATCH_SIZE))
    retries_cap = int(max_retries if max_retries is not None else settings.DB_REPLICATION_MAX_RETRIES)
    policy = conflict_policy or settings.DB_CONFLICT_POLICY

    schema_diff = compare_schemas(src_engine, tgt_engine)
    if not schema_diff["compatible"]:
        return {"status": "FAILED_SCHEMA_MISMATCH", "schema_diff": schema_diff, "applied": 0, "failed": 0, "conflicts": 0}

    with src_engine.connect() as conn:
        events = conn.execute(
            text(
                "SELECT id, event_id, table_name, operation, row_pk, payload_json, row_updated_at, attempts, created_at "
                "FROM replication_outbox "
                "WHERE source_db = :src AND status IN ('PENDING', 'FAILED') AND attempts < :max_r "
                "ORDER BY id ASC LIMIT :lim"
            ),
            {"src": src_role, "max_r": retries_cap, "lim": bs},
        ).mappings().all()

    applied_count = 0
    failed_count = 0
    conflict_count = 0
    last_outbox_id = 0
    last_event_id = None
    last_error = None
    last_lag_ms = None

    for ev in events:
        outbox_id = int(ev["id"])
        event_id = str(ev["event_id"])
        table_name = str(ev["table_name"])
        operation = str(ev["operation"]).upper()
        row_pk = str(ev["row_pk"])
        raw_payload = ev["payload_json"]
        payload = json.loads(raw_payload) if isinstance(raw_payload, str) else raw_payload
        attempts = int(ev["attempts"] or 0) + 1

        try:
            table = Base.metadata.tables[table_name]
            pk_col = list(table.primary_key.columns)[0]
            pk_typed = int(row_pk) if str(pk_col.type).upper().find("INT") >= 0 else row_pk

            with tgt_engine.begin() as tgt_conn:
                existing = _select_raw_by_pk(tgt_conn, table, pk_col, pk_typed)
                existing_canon = _row_to_canonical_dict(table, existing) if existing is not None else None

                # Conflict detection during secondary -> primary failback
                if detect_conflicts and existing is not None and operation in {"INSERT", "UPDATE"} and payload is not None:
                    incoming_canon = _row_to_canonical_dict(table, _coerce_row_for_table(table, payload))
                    if _canonical_row_digest(existing_canon) != _canonical_row_digest(incoming_canon):
                        ts_col = "updated_at" if "updated_at" in table.c else ("created_at" if "created_at" in table.c else None)
                        tgt_dt = _parse_iso_dt(existing_canon.get(ts_col)) if ts_col else None
                        src_dt = _parse_iso_dt(ev["row_updated_at"] or incoming_canon.get(ts_col)) if ts_col else None

                        if policy == "manual_review":
                            _record_conflict(
                                src_engine,
                                event_id=event_id,
                                table_name=table_name,
                                row_pk=row_pk,
                                operation=operation,
                                source_payload=incoming_canon,
                                target_payload=existing_canon,
                                resolution="UNRESOLVED",
                                reason="Target row differs from secondary change; policy=manual_review holds failback.",
                            )
                            with src_engine.begin() as s_conn:
                                s_conn.execute(
                                    text("UPDATE replication_outbox SET status='CONFLICT', attempts=:a, last_error=:e WHERE id=:id"),
                                    {"a": attempts, "e": "Conflict requires manual review", "id": outbox_id},
                                )
                            conflict_count += 1
                            continue
                        elif policy == "latest_timestamp_wins" and tgt_dt and src_dt and tgt_dt > src_dt:
                            _record_conflict(
                                src_engine,
                                event_id=event_id,
                                table_name=table_name,
                                row_pk=row_pk,
                                operation=operation,
                                source_payload=incoming_canon,
                                target_payload=existing_canon,
                                resolution="PRIMARY_WINS",
                                reason="Primary row timestamp is newer than secondary event.",
                            )
                            # Keep primary row untouched and mark event resolved.
                        else:
                            _record_conflict(
                                src_engine,
                                event_id=event_id,
                                table_name=table_name,
                                row_pk=row_pk,
                                operation=operation,
                                source_payload=incoming_canon,
                                target_payload=existing_canon,
                                resolution="SECONDARY_WINS",
                                reason=f"Applied secondary change per policy={policy}.",
                            )
                            _upsert_row(tgt_conn, table, payload, overwrite_newer=True)
                    else:
                        pass  # Identical row; idempotent no-op
                elif operation in {"INSERT", "UPDATE"} and payload is not None:
                    _upsert_row(tgt_conn, table, payload, overwrite_newer=True)
                elif operation == "DELETE":
                    tgt_conn.execute(table.delete().where(pk_col == pk_typed))
                else:
                    raise ValueError(f"Unsupported outbox operation or missing payload: {operation}")

            now = datetime.now(timezone.utc)
            ev_dt = _parse_iso_dt(ev["created_at"])
            last_lag_ms = int(max(0, (now - ev_dt).total_seconds() * 1000)) if ev_dt else 0
            with src_engine.begin() as s_conn:
                s_conn.execute(
                    text("UPDATE replication_outbox SET status='APPLIED', attempts=:a, last_error=NULL, applied_at=:at WHERE id=:id"),
                    {"a": attempts, "at": now, "id": outbox_id},
                )
            applied_count += 1
            last_outbox_id = outbox_id
            last_event_id = event_id
            _update_checkpoint(
                src_engine, direction,
                last_outbox_id=last_outbox_id,
                last_event_id=last_event_id,
                lag_ms=last_lag_ms,
                last_error=None,
            )
        except Exception as exc:
            err_msg = f"{type(exc).__name__}: {str(exc)[:400]}"
            logger.error(f"[REPL:{direction}] Event {event_id} ({table_name}#{row_pk}) failed: {err_msg}")
            last_error = err_msg
            failed_count += 1
            with src_engine.begin() as s_conn:
                s_conn.execute(
                    text("UPDATE replication_outbox SET status='FAILED', attempts=:a, last_error=:e WHERE id=:id"),
                    {"a": attempts, "e": err_msg, "id": outbox_id},
                )
            _update_checkpoint(
                src_engine, direction,
                last_outbox_id=last_outbox_id,
                last_event_id=last_event_id,
                lag_ms=last_lag_ms,
                last_error=err_msg,
            )
            # Stop at first failure to preserve strict transaction ordering across FKs.
            break

    if applied_count > 0:
        sync_postgres_sequences(tgt_engine, APP_TABLE_ORDER)

    status = (
        "CONFLICTS_REQUIRE_REVIEW" if conflict_count > 0
        else "PARTIAL_FAILURE" if failed_count > 0
        else "COMPLETED"
    )
    return {
        "status": status,
        "direction": direction,
        "applied": applied_count,
        "failed": failed_count,
        "conflicts": conflict_count,
        "last_outbox_id": last_outbox_id,
        "last_lag_ms": last_lag_ms,
        "last_error": last_error,
    }


def _pending_outbox_count(engine: Engine, source_db: str) -> int:
    try:
        with engine.connect() as conn:
            val = conn.execute(
                text("SELECT COUNT(*) FROM replication_outbox WHERE source_db = :s AND status IN ('PENDING', 'FAILED', 'CONFLICT')"),
                {"s": source_db},
            ).scalar()
            return int(val or 0)
    except Exception:
        return -1


def failback_to_primary(
    router,
    *,
    conflict_policy: Optional[str] = None,
    dry_run: bool = False,
) -> Dict[str, Any]:
    """Safely reconcile secondary -> primary and switch back ONLY after full verification.

    Never discards newer secondary data, never overwrites blindly, and keeps
    secondary active on ANY health, schema, conflict, or consistency failure.
    """
    if not router.has_secondary:
        return {"status": "ABORTED", "switched_to_primary": False, "reason": "Secondary DB not configured."}
    if router.get_active_db() != "secondary":
        return {"status": "NO_OP", "switched_to_primary": False, "reason": "Primary is already active."}

    expected_epoch = router.get_epoch()

    # 1. Keep secondary active; verify primary health + schema compatibility.
    p_health = router.check_health("primary")
    if p_health["status"] != "healthy":
        return {
            "status": "ABORTED_PRIMARY_UNHEALTHY",
            "switched_to_primary": False,
            "active_db": "secondary",
            "reason": f"Primary database is not healthy: {p_health['error']}.",
        }
    schema_diff = router.schema_drift_report()
    if not schema_diff.get("compatible"):
        return {
            "status": "ABORTED_SCHEMA_MISMATCH",
            "switched_to_primary": False,
            "active_db": "secondary",
            "schema_diff": schema_diff,
            "reason": "Primary and secondary schemas are incompatible; keeping secondary active.",
        }

    pending_before = _pending_outbox_count(router.secondary_engine, "secondary")
    if dry_run:
        return {
            "status": "DRY_RUN_READY" if pending_before >= 0 else "ABORTED",
            "switched_to_primary": False,
            "active_db": "secondary",
            "pending_secondary_changes": pending_before,
            "conflict_policy": conflict_policy or settings.DB_CONFLICT_POLICY,
        }

    # 2. Replay all changes recorded on secondary during failover back to primary.
    total_applied = 0
    while True:
        batch = replicate_pending_events(
            router,
            direction="secondary_to_primary",
            conflict_policy=conflict_policy,
            detect_conflicts=True,
        )
        total_applied += int(batch.get("applied", 0))
        if batch["status"] in {"CONFLICTS_REQUIRE_REVIEW", "PARTIAL_FAILURE", "FAILED_SCHEMA_MISMATCH"}:
            return {
                "status": f"ABORTED_{batch['status']}",
                "switched_to_primary": False,
                "active_db": "secondary",
                "applied_to_primary": total_applied,
                "batch_result": batch,
                "reason": "Secondary-to-primary sync stopped safely; keeping secondary active for recovery.",
            }
        if int(batch.get("applied", 0)) == 0:
            break

    # 3. Confirm zero pending/conflicted outbox rows remain on secondary.
    remaining = _pending_outbox_count(router.secondary_engine, "secondary")
    if remaining != 0:
        return {
            "status": "ABORTED_PENDING_EVENTS",
            "switched_to_primary": False,
            "active_db": "secondary",
            "remaining_secondary_events": remaining,
            "reason": f"{remaining} secondary outbox event(s) remain unapplied; keeping secondary active.",
        }

    # 4. Sync sequences & verify full row-count + digest consistency.
    sync_postgres_sequences(router.primary_engine, APP_TABLE_ORDER)
    consistency = verify_consistency(router.primary_engine, router.secondary_engine)
    if not consistency["consistent"]:
        return {
            "status": "ABORTED_CONSISTENCY_MISMATCH",
            "switched_to_primary": False,
            "active_db": "secondary",
            "consistency": consistency,
            "reason": "Post-sync consistency check failed; keeping secondary active.",
        }

    # 5. Switch back to primary using fencing epoch CAS guard.
    switch = router.switch_to_primary(
        expected_epoch=expected_epoch,
        reason=f"Verified failback ({total_applied} event(s) replayed, 0 conflicts, digests matched).",
    )
    return {
        "status": "COMPLETED" if switch["switched"] else "ABORTED_FENCING_CONFLICT",
        "switched_to_primary": switch["switched"],
        "active_db": router.get_active_db(),
        "epoch": router.get_epoch(),
        "applied_to_primary": total_applied,
        "consistency": consistency,
        "switch_result": switch,
    }


def export_backup_snapshot(engine: Engine, output_path: Path) -> Dict[str, Any]:
    """Export an independent JSON backup snapshot with SHA-256 integrity checksum."""
    from app.db.database import Base
    from app.models import api_key, dataset, job, replication, template, user  # noqa: F401

    tables_data: Dict[str, List[Dict[str, Any]]] = {}
    counts: Dict[str, int] = {}
    for table_name in APP_TABLE_ORDER:
        table = Base.metadata.tables[table_name]
        pk_col = list(table.primary_key.columns)[0]
        with engine.connect() as conn:
            rows = [
                _row_to_canonical_dict(table, dict(r))
                for r in conn.execute(select(table).order_by(pk_col.asc())).mappings().all()
            ]
        tables_data[table_name] = rows
        counts[table_name] = len(rows)

    payload = {
        "format": "synthgen_logical_backup_v1",
        "created_at_utc": datetime.now(timezone.utc).isoformat(),
        "dialect": engine.dialect.name,
        "row_counts": counts,
        "tables": tables_data,
    }
    raw = json.dumps(payload, indent=2, default=str).encode("utf-8")
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_bytes(raw)
    return {
        "output_path": str(output_path),
        "sha256": hashlib.sha256(raw).hexdigest(),
        "row_counts": counts,
        "bytes": len(raw),
    }
