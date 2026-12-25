"""Centralized Primary/Secondary database router with separate connection pools,
atomic transactional outbox capture, Redis-coordinated single-writer fencing,
and controlled failover state machine.

Key safety guarantees:
- Never logs database URLs, hosts with secrets, or passwords.
- Verifies that secondary points to a genuinely DISTINCT database.
- Writes outbox events atomically inside the SAME transaction as app mutations.
- Prevents split-brain using a monotonic fencing epoch stored in Redis (when configured).
- Never promotes secondary on a single transient error (threshold-gated).
"""

import enum
import json
import os
import threading
import uuid
from datetime import date, datetime, timezone
from decimal import Decimal
from typing import Any, Dict, Optional, Tuple
from urllib.parse import parse_qs, urlencode, urlparse, urlunparse

from sqlalchemy import create_engine, event, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import settings
from app.core.logging import logger
from app.db.migrations import APP_TABLE_ORDER, compare_schemas


HA_STATE_REDIS_KEY = "synthgen:db_ha_state"
_REPLICATED_TABLES = frozenset(APP_TABLE_ORDER)


def sanitise_db_url(url: str) -> str:
    """Strip PostgreSQL query params unsupported by psycopg2 (e.g. channel_binding)."""
    if url.startswith("sqlite:"):
        return url
    unsupported = {"channel_binding"}
    parsed = urlparse(url)
    qs = parse_qs(parsed.query, keep_blank_values=True)
    filtered = {k: v for k, v in qs.items() if k not in unsupported}
    return urlunparse(parsed._replace(query=urlencode(filtered, doseq=True)))


def mask_db_url(url: Optional[str]) -> str:
    """Return a safe display label with zero credentials or secrets."""
    if not url:
        return "not_configured"
    if url.startswith("sqlite:"):
        return f"sqlite ({os.path.basename(url.split('///')[-1]) or 'memory'})"
    parsed = urlparse(url)
    scheme = parsed.scheme or "db"
    db_name = (parsed.path or "").lstrip("/") or "default"
    return f"{scheme}://<redacted>/{db_name}"


def db_identity_fingerprint(url: str) -> str:
    """Normalized structural identity to detect accidental primary==secondary misconfig."""
    if url.startswith("sqlite:"):
        raw = url.split(":///", 1)[-1]
        if raw in (":memory:", ""):
            return f"sqlite:memory:{id(url)}"
        return f"sqlite:{os.path.abspath(raw)}"
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    port = parsed.port or (5432 if "postgres" in (parsed.scheme or "") else 0)
    path = (parsed.path or "").lstrip("/")
    return f"{parsed.scheme.split('+')[0]}:{host}:{port}:{path}"


def build_engine(url: str, *, pool_size: Optional[int] = None, max_overflow: Optional[int] = None) -> Engine:
    """Create an isolated SQLAlchemy engine + connection pool for a single DB."""
    clean_url = sanitise_db_url(url)
    if clean_url.startswith("sqlite"):
        eng = create_engine(
            clean_url,
            connect_args={"check_same_thread": False},
            pool_pre_ping=True,
        )

        @event.listens_for(eng, "connect")
        def _enable_sqlite_fks(dbapi_conn, _record):
            cursor = dbapi_conn.cursor()
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.close()

        return eng

    eng = create_engine(
        clean_url,
        connect_args={"connect_timeout": 10},
        pool_pre_ping=True,
        pool_recycle=300,
        pool_size=pool_size if pool_size is not None else settings.DB_POOL_SIZE,
        max_overflow=max_overflow if max_overflow is not None else settings.DB_MAX_OVERFLOW,
        pool_timeout=settings.DB_POOL_TIMEOUT_SECONDS,
    )

    @event.listens_for(eng, "begin")
    def _set_transaction_statement_timeout(connection):
        timeout_ms = max(1, settings.DB_STATEMENT_TIMEOUT_MS)
        connection.exec_driver_sql(f"SET LOCAL statement_timeout = '{timeout_ms}ms'")

    return eng


def _serialize_value(value: Any) -> Any:
    if value is None:
        return None
    if isinstance(value, enum.Enum):
        return value.value
    if isinstance(value, datetime):
        if value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc).isoformat()
        return value.astimezone(timezone.utc).isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, Decimal):
        return float(value)
    return value


def _serialize_instance(obj: Any) -> Tuple[Optional[str], Optional[str], Optional[Dict[str, Any]], Optional[str]]:
    table = getattr(obj, "__table__", None)
    if table is None or table.name not in _REPLICATED_TABLES:
        return None, None, None, None
    payload: Dict[str, Any] = {}
    for col in table.columns:
        payload[col.name] = _serialize_value(getattr(obj, col.name, None))
    pk_cols = [c.name for c in table.primary_key.columns]
    pk_val = payload.get(pk_cols[0]) if len(pk_cols) == 1 else {k: payload.get(k) for k in pk_cols}
    if pk_val is None:
        return table.name, None, None, None
    updated_at = payload.get("updated_at") or payload.get("created_at")
    return table.name, str(pk_val), payload, str(updated_at) if updated_at else None


def _attach_outbox_listener(session_factory: sessionmaker, router_ref: "DatabaseRouter", db_role: str) -> None:
    """Record every INSERT/UPDATE/DELETE on app tables into replication_outbox atomically."""

    @event.listens_for(session_factory, "after_flush")
    def _capture_outbox(session: Session, _flush_context) -> None:
        if not router_ref.replication_capture_enabled:
            return
        if session.info.get("skip_outbox"):
            return
        from app.models.replication import ReplicationOutbox

        # Only capture if replication_outbox table exists in this session's bind.
        if session.info.get("_outbox_missing"):
            return

        epoch = router_ref.get_epoch()
        entries = []

        for obj in session.new:
            table_name, pk, payload, row_ts = _serialize_instance(obj)
            if table_name and pk is not None:
                entries.append(
                    ReplicationOutbox(
                        event_id=uuid.uuid4().hex,
                        source_db=db_role,
                        epoch=epoch,
                        table_name=table_name,
                        operation="INSERT",
                        row_pk=pk,
                        payload_json=payload,
                        row_updated_at=row_ts,
                        status="PENDING",
                        attempts=0,
                    )
                )

        for obj in session.dirty:
            if not session.is_modified(obj, include_collections=False):
                continue
            table_name, pk, payload, row_ts = _serialize_instance(obj)
            if table_name and pk is not None:
                entries.append(
                    ReplicationOutbox(
                        event_id=uuid.uuid4().hex,
                        source_db=db_role,
                        epoch=epoch,
                        table_name=table_name,
                        operation="UPDATE",
                        row_pk=pk,
                        payload_json=payload,
                        row_updated_at=row_ts,
                        status="PENDING",
                        attempts=0,
                    )
                )

        for obj in session.deleted:
            table_name, pk, _payload, row_ts = _serialize_instance(obj)
            if table_name and pk is not None:
                entries.append(
                    ReplicationOutbox(
                        event_id=uuid.uuid4().hex,
                        source_db=db_role,
                        epoch=epoch,
                        table_name=table_name,
                        operation="DELETE",
                        row_pk=pk,
                        payload_json=None,
                        row_updated_at=row_ts,
                        status="PENDING",
                        attempts=0,
                    )
                )

        if entries:
            session.add_all(entries)


class DatabaseRouter:
    """Manages primary and optional secondary DB pools, failover, and fencing."""

    def __init__(
        self,
        *,
        primary_url: str,
        secondary_url: Optional[str] = None,
        primary_engine: Optional[Engine] = None,
        secondary_engine: Optional[Engine] = None,
        failure_threshold: Optional[int] = None,
        failover_enabled: Optional[bool] = None,
        use_redis_coordination: bool = True,
        replication_capture_enabled: bool = True,
    ):
        self.primary_url = primary_url
        self.secondary_url = secondary_url or None
        self.replication_capture_enabled = replication_capture_enabled
        self.use_redis_coordination = use_redis_coordination
        self.failover_enabled = (
            settings.DB_FAILOVER_ENABLED if failover_enabled is None else bool(failover_enabled)
        )
        self.failure_threshold = max(
            1, int(settings.DB_FAILOVER_FAILURE_THRESHOLD if failure_threshold is None else failure_threshold)
        )

        # Guard: secondary MUST point to a genuinely different database.
        if self.secondary_url:
            if db_identity_fingerprint(self.primary_url) == db_identity_fingerprint(self.secondary_url):
                raise ValueError(
                    "SECONDARY_DATABASE_URL must point to a distinct database, not the same database as primary."
                )

        self.primary_engine: Engine = primary_engine or build_engine(self.primary_url)
        self.secondary_engine: Optional[Engine] = (
            secondary_engine
            if secondary_engine is not None
            else (build_engine(self.secondary_url) if self.secondary_url else None)
        )

        self.primary_session_factory = sessionmaker(autocommit=False, autoflush=False, bind=self.primary_engine)
        _attach_outbox_listener(self.primary_session_factory, self, "primary")

        self.secondary_session_factory: Optional[sessionmaker] = None
        if self.secondary_engine is not None:
            self.secondary_session_factory = sessionmaker(autocommit=False, autoflush=False, bind=self.secondary_engine)
            _attach_outbox_listener(self.secondary_session_factory, self, "secondary")

        self._lock = threading.RLock()
        self._local_state: Dict[str, Any] = {
            "active_db": "primary",
            "epoch": 1,
            "consecutive_primary_failures": 0,
            "last_failover": None,
            "last_failover_reason": None,
            "last_failback": None,
            "last_failback_reason": None,
        }

        if not self.has_secondary:
            logger.warning(
                "SECONDARY_DATABASE_URL is not configured — running without database failover redundancy."
            )

    @property
    def has_secondary(self) -> bool:
        return self.secondary_engine is not None

    # ── Shared HA State & Single-Writer Fencing ──────────────────────────────

    def _read_state(self) -> Dict[str, Any]:
        if self.use_redis_coordination:
            try:
                from app.cache.redis import get_redis_client, is_redis_configured

                if is_redis_configured():
                    raw = get_redis_client().get(HA_STATE_REDIS_KEY)
                    if raw:
                        parsed = json.loads(raw) if isinstance(raw, str) else dict(raw)
                        with self._lock:
                            self._local_state = parsed
                        return dict(parsed)
            except Exception as exc:
                logger.warning(f"[DB-HA] Redis state read failed; using local state: {exc}")
        with self._lock:
            return dict(self._local_state)

    def _write_state(self, new_state: Dict[str, Any]) -> None:
        with self._lock:
            self._local_state = dict(new_state)
        if self.use_redis_coordination:
            try:
                from app.cache.redis import get_redis_client, is_redis_configured

                if is_redis_configured():
                    get_redis_client().set(HA_STATE_REDIS_KEY, json.dumps(new_state))
            except Exception as exc:
                logger.warning(
                    f"[DB-HA] Redis state write failed (single-instance local state only — "
                    f"configure Redis for multi-instance split-brain protection): {exc}"
                )

    def get_ha_state(self) -> Dict[str, Any]:
        return self._read_state()

    def get_active_db(self) -> str:
        state = self._read_state()
        active = state.get("active_db", "primary")
        if active == "secondary" and not self.has_secondary:
            return "primary"
        return active

    def get_epoch(self) -> int:
        return int(self._read_state().get("epoch", 1))

    def get_engine(self, role: Optional[str] = None) -> Engine:
        chosen = role or self.get_active_db()
        if chosen == "secondary":
            if self.secondary_engine is None:
                raise RuntimeError("Secondary database is not configured.")
            return self.secondary_engine
        return self.primary_engine

    def get_session(self, role: Optional[str] = None, *, skip_outbox: bool = False) -> Session:
        chosen = role or self.get_active_db()
        if chosen == "secondary":
            if self.secondary_session_factory is None:
                raise RuntimeError("Secondary database is not configured.")
            session = self.secondary_session_factory()
        else:
            session = self.primary_session_factory()
        if skip_outbox:
            session.info["skip_outbox"] = True
        return session

    # ── Health Checks & Controlled Failover ──────────────────────────────────

    def check_health(self, role: str) -> Dict[str, Any]:
        if role == "secondary" and not self.has_secondary:
            return {"status": "not_configured", "url_masked": "not_configured", "error": None}
        eng = self.get_engine(role)
        url_str = self.secondary_url if role == "secondary" else self.primary_url
        try:
            with eng.connect() as conn:
                conn.execute(text("SELECT 1")).fetchone()
            return {"status": "healthy", "url_masked": mask_db_url(url_str), "error": None}
        except Exception as exc:
            return {"status": "unreachable", "url_masked": mask_db_url(url_str), "error": type(exc).__name__}

    def record_primary_success(self) -> None:
        state = self._read_state()
        if state.get("consecutive_primary_failures", 0) != 0:
            state["consecutive_primary_failures"] = 0
            self._write_state(state)

    def record_primary_failure(self, reason: str) -> Dict[str, Any]:
        """Increment sustained failure count; promote secondary ONLY at threshold."""
        with self._lock:
            state = self._read_state()
            count = int(state.get("consecutive_primary_failures", 0)) + 1
            state["consecutive_primary_failures"] = count
            self._write_state(state)

        if state.get("active_db") == "secondary":
            return {"promoted": False, "reason": "Secondary is already active.", "consecutive_failures": count}
        if not self.failover_enabled or not self.has_secondary:
            return {"promoted": False, "reason": "Failover disabled or secondary not configured.", "consecutive_failures": count}
        if count < self.failure_threshold:
            return {
                "promoted": False,
                "reason": f"Transient failure ({count}/{self.failure_threshold}); awaiting sustained failure confirmation.",
                "consecutive_failures": count,
            }
        return self.promote_secondary(reason=reason)

    def promote_secondary(self, *, reason: str, verify_schema: bool = True) -> Dict[str, Any]:
        """Safely promote secondary to active writer with monotonic fencing epoch."""
        if not self.has_secondary:
            return {"promoted": False, "reason": "Secondary database is not configured."}

        sec_health = self.check_health("secondary")
        if sec_health["status"] != "healthy":
            return {"promoted": False, "reason": f"Secondary database is unreachable: {sec_health['error']}."}

        if verify_schema:
            from app.db.migrations import get_applied_migrations, MIGRATIONS

            applied = sorted(get_applied_migrations(self.secondary_engine).keys())
            expected = sorted(m.version for m in MIGRATIONS)
            if applied != expected:
                return {
                    "promoted": False,
                    "reason": f"Secondary schema mismatch (applied={applied}, expected={expected}); refusing promotion.",
                }

        with self._lock:
            state = self._read_state()
            if state.get("active_db") == "secondary":
                return {"promoted": False, "reason": "Secondary is already active.", "epoch": state["epoch"]}
            new_epoch = int(state.get("epoch", 1)) + 1
            now = datetime.now(timezone.utc).isoformat()
            state.update({
                "active_db": "secondary",
                "epoch": new_epoch,
                "last_failover": now,
                "last_failover_reason": str(reason)[:300],
            })
            self._write_state(state)

        logger.warning(f"[DB-HA] PROMOTED SECONDARY to active writer (epoch={new_epoch}, reason={reason})")
        return {"promoted": True, "active_db": "secondary", "epoch": new_epoch, "timestamp": now, "reason": reason}

    def switch_to_primary(self, *, expected_epoch: int, reason: str) -> Dict[str, Any]:
        """Switch active writer back to primary using fencing epoch CAS guard (prevents split-brain)."""
        with self._lock:
            state = self._read_state()
            current_epoch = int(state.get("epoch", 1))
            if current_epoch != int(expected_epoch):
                return {
                    "switched": False,
                    "reason": f"Fencing epoch mismatch (expected={expected_epoch}, current={current_epoch}); aborting to prevent split-brain.",
                }
            new_epoch = current_epoch + 1
            now = datetime.now(timezone.utc).isoformat()
            state.update({
                "active_db": "primary",
                "epoch": new_epoch,
                "consecutive_primary_failures": 0,
                "last_failback": now,
                "last_failback_reason": str(reason)[:300],
            })
            self._write_state(state)

        logger.info(f"[DB-HA] SWITCHED BACK TO PRIMARY (epoch={new_epoch}, reason={reason})")
        return {"switched": True, "active_db": "primary", "epoch": new_epoch, "timestamp": now, "reason": reason}

    def schema_drift_report(self) -> Dict[str, Any]:
        if not self.has_secondary:
            return {"compatible": None, "reason": "Secondary database not configured."}
        return compare_schemas(self.primary_engine, self.secondary_engine)
