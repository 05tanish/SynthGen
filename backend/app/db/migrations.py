"""Versioned, idempotent schema migrations and drift inspection for Primary & Secondary DBs.

Safety guarantees:
- NEVER drops tables or recreates existing databases.
- Tracks applied migration versions & SHA-256 checksums independently in EACH database's
  `schema_migrations` table.
- Inspects tables, columns, data types, nullability, PKs, FKs, and indexes to detect drift.
"""

import hashlib
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List

from sqlalchemy import inspect, text
from sqlalchemy.engine import Engine

from app.core.logging import logger


APP_TABLE_ORDER: List[str] = ["users", "templates", "api_keys", "datasets", "jobs"]
REPLICATION_TABLES: List[str] = [
    "schema_migrations",
    "replication_outbox",
    "replication_checkpoints",
    "replication_conflicts",
]


@dataclass(frozen=True)
class MigrationSpec:
    version: str
    name: str
    apply_fn: Callable[[Engine], None]

    @property
    def checksum(self) -> str:
        return hashlib.sha256(f"{self.version}:{self.name}".encode("utf-8")).hexdigest()


def _ensure_all_models_imported() -> None:
    from app.models import api_key, dataset, job, replication, template, user  # noqa: F401


def _migration_001_core_tables(engine: Engine) -> None:
    _ensure_all_models_imported()
    from app.db.database import Base

    app_tables = [Base.metadata.tables[t] for t in APP_TABLE_ORDER if t in Base.metadata.tables]
    Base.metadata.create_all(bind=engine, tables=app_tables, checkfirst=True)
    # PostgreSQL OAuth compatibility: ensure users.hashed_password is nullable.
    if engine.dialect.name == "postgresql":
        with engine.begin() as conn:
            conn.execute(text("ALTER TABLE users ALTER COLUMN hashed_password DROP NOT NULL;"))


def _migration_002_replication_tables(engine: Engine) -> None:
    _ensure_all_models_imported()
    from app.db.database import Base

    repl_tables = [Base.metadata.tables[t] for t in REPLICATION_TABLES if t in Base.metadata.tables]
    Base.metadata.create_all(bind=engine, tables=repl_tables, checkfirst=True)


MIGRATIONS: List[MigrationSpec] = [
    MigrationSpec("001_core_tables", "Create core SynthGen application tables and constraints", _migration_001_core_tables),
    MigrationSpec("002_replication_tables", "Create schema_migrations, outbox, checkpoint, and conflict tables", _migration_002_replication_tables),
]


def _ensure_ledger(engine: Engine) -> None:
    _ensure_all_models_imported()
    from app.db.database import Base

    ledger = Base.metadata.tables["schema_migrations"]
    Base.metadata.create_all(bind=engine, tables=[ledger], checkfirst=True)


def get_applied_migrations(engine: Engine) -> Dict[str, Dict[str, Any]]:
    insp = inspect(engine)
    if "schema_migrations" not in insp.get_table_names():
        return {}
    with engine.connect() as conn:
        rows = conn.execute(
            text("SELECT version, name, checksum, applied_at FROM schema_migrations ORDER BY version")
        ).fetchall()
    return {
        str(r[0]): {"version": str(r[0]), "name": str(r[1]), "checksum": str(r[2]), "applied_at": str(r[3])}
        for r in rows
    }


def apply_migrations(engine: Engine, *, db_role: str = "primary") -> Dict[str, Any]:
    """Apply all pending migrations idempotently to a single database without dropping anything."""
    _ensure_ledger(engine)
    applied = get_applied_migrations(engine)
    newly_applied: List[str] = []
    skipped: List[str] = []

    for mig in MIGRATIONS:
        existing = applied.get(mig.version)
        if existing:
            if existing["checksum"] != mig.checksum:
                raise RuntimeError(
                    f"[{db_role}] Migration checksum mismatch for {mig.version}: "
                    f"recorded={existing['checksum'][:12]} expected={mig.checksum[:12]}"
                )
            skipped.append(mig.version)
            continue

        logger.info(f"[MIGRATION] Applying {mig.version} ({mig.name}) to {db_role}...")
        mig.apply_fn(engine)
        now = datetime.now(timezone.utc)
        with engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO schema_migrations (version, name, checksum, applied_at) "
                    "VALUES (:v, :n, :c, :t)"
                ),
                {"v": mig.version, "n": mig.name, "c": mig.checksum, "t": now},
            )
        newly_applied.append(mig.version)

    return {
        "db_role": db_role,
        "newly_applied": newly_applied,
        "already_applied": skipped,
        "current_version": MIGRATIONS[-1].version if MIGRATIONS else None,
        "all_applied_versions": sorted(get_applied_migrations(engine).keys()),
    }


def _normalize_col_type(type_str: str) -> str:
    t = type_str.upper().strip()
    if "INT" in t:
        return "INTEGER"
    if "CHAR" in t or "TEXT" in t or "CLOB" in t:
        return "STRING"
    if "BOOL" in t:
        return "BOOLEAN"
    if "JSON" in t:
        return "JSON"
    if "TIME" in t or "DATE" in t:
        return "DATETIME"
    if "FLOAT" in t or "DOUBLE" in t or "NUMERIC" in t or "REAL" in t:
        return "NUMERIC"
    return t


def inspect_schema(engine: Engine) -> Dict[str, Any]:
    """Capture structural snapshot of all application and replication tables."""
    insp = inspect(engine)
    table_names = sorted(insp.get_table_names())
    tables: Dict[str, Any] = {}
    for table in table_names:
        cols = {
            c["name"]: {
                "type": str(c["type"]),
                "normalized_type": _normalize_col_type(str(c["type"])),
                "nullable": bool(c.get("nullable", True)),
            }
            for c in insp.get_columns(table)
        }
        pk = insp.get_pk_constraint(table).get("constrained_columns") or []
        fks = sorted(
            [
                {
                    "columns": fk.get("constrained_columns") or [],
                    "referred_table": fk.get("referred_table"),
                    "referred_columns": fk.get("referred_columns") or [],
                }
                for fk in insp.get_foreign_keys(table)
            ],
            key=lambda x: (str(x["referred_table"]), ",".join(x["columns"])),
        )
        indexes = sorted(ix.get("name") or "" for ix in insp.get_indexes(table))
        tables[table] = {"columns": cols, "primary_key": pk, "foreign_keys": fks, "indexes": indexes}
    return {
        "dialect": engine.dialect.name,
        "migrations": get_applied_migrations(engine),
        "tables": tables,
    }


def compare_schemas(primary_engine: Engine, secondary_engine: Engine) -> Dict[str, Any]:
    """Detect schema drift, missing tables/columns, type mismatches, and migration lag."""
    p = inspect_schema(primary_engine)
    s = inspect_schema(secondary_engine)
    expected_tables = set(APP_TABLE_ORDER + REPLICATION_TABLES)

    p_tables = set(p["tables"].keys()) & expected_tables
    s_tables = set(s["tables"].keys()) & expected_tables

    missing_in_secondary = sorted(p_tables - s_tables)
    missing_in_primary = sorted(s_tables - p_tables)
    column_drifts: List[Dict[str, Any]] = []
    fk_drifts: List[Dict[str, Any]] = []

    for table in sorted(p_tables & s_tables):
        p_cols = p["tables"][table]["columns"]
        s_cols = s["tables"][table]["columns"]
        for col in sorted(set(p_cols) - set(s_cols)):
            column_drifts.append({"table": table, "column": col, "issue": "missing_in_secondary"})
        for col in sorted(set(s_cols) - set(p_cols)):
            column_drifts.append({"table": table, "column": col, "issue": "missing_in_primary"})
        for col in sorted(set(p_cols) & set(s_cols)):
            if p_cols[col]["normalized_type"] != s_cols[col]["normalized_type"]:
                column_drifts.append({
                    "table": table,
                    "column": col,
                    "issue": "type_mismatch",
                    "primary_type": p_cols[col]["type"],
                    "secondary_type": s_cols[col]["type"],
                })
        if p["tables"][table]["foreign_keys"] != s["tables"][table]["foreign_keys"]:
            fk_drifts.append({
                "table": table,
                "primary_fks": p["tables"][table]["foreign_keys"],
                "secondary_fks": s["tables"][table]["foreign_keys"],
            })

    p_versions = sorted(p["migrations"].keys())
    s_versions = sorted(s["migrations"].keys())
    migration_drift = p_versions != s_versions
    compatible = (
        not missing_in_secondary
        and not missing_in_primary
        and not column_drifts
        and not migration_drift
    )
    return {
        "compatible": compatible,
        "primary_migrations": p_versions,
        "secondary_migrations": s_versions,
        "migration_drift": migration_drift,
        "missing_tables_in_secondary": missing_in_secondary,
        "missing_tables_in_primary": missing_in_primary,
        "column_drifts": column_drifts,
        "fk_drifts": fk_drifts,
    }


def sync_postgres_sequences(engine: Engine, tables: List[str] = None) -> Dict[str, Any]:
    """Reset PostgreSQL serial/identity sequences after explicit-ID inserts."""
    if engine.dialect.name != "postgresql":
        return {"skipped": True, "reason": f"Not required for dialect '{engine.dialect.name}'."}
    updated = {}
    targets = tables or APP_TABLE_ORDER
    with engine.begin() as conn:
        for table in targets:
            res = conn.execute(
                text(
                    "SELECT pg_get_serial_sequence(:tbl, 'id'), "
                    f"COALESCE((SELECT MAX(id) FROM {table}), 0)"
                ),
                {"tbl": table},
            ).fetchone()
            seq_name, max_id = res[0], int(res[1] or 0)
            if seq_name:
                next_val = max(1, max_id)
                is_called = max_id > 0
                conn.execute(
                    text("SELECT setval(:seq, :val, :called)"),
                    {"seq": seq_name, "val": next_val, "called": is_called},
                )
                updated[table] = {"sequence": seq_name, "max_id": max_id}
    return {"skipped": False, "updated_sequences": updated}
