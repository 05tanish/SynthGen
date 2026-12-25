"""SQLAlchemy models for schema migration tracking, transactional outbox replication,
checkpoints, and failback conflict auditing.
"""

from sqlalchemy import (
    Column,
    DateTime,
    Index,
    Integer,
    JSON,
    String,
    Text,
)
from sqlalchemy.sql import func

from app.db.database import Base


class SchemaMigration(Base):
    """Independent migration version ledger stored inside EACH database."""

    __tablename__ = "schema_migrations"

    version = Column(String(64), primary_key=True)
    name = Column(String(255), nullable=False)
    checksum = Column(String(64), nullable=False)
    applied_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class ReplicationOutbox(Base):
    """Atomic transactional outbox capturing INSERT/UPDATE/DELETE changes."""

    __tablename__ = "replication_outbox"
    __table_args__ = (
        Index("ix_repl_outbox_status_id", "status", "id"),
        Index("ix_repl_outbox_table_pk", "table_name", "row_pk"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    event_id = Column(String(64), unique=True, nullable=False, index=True)
    source_db = Column(String(32), nullable=False)  # primary | secondary
    epoch = Column(Integer, nullable=False, default=1)
    table_name = Column(String(128), nullable=False)
    operation = Column(String(16), nullable=False)  # INSERT | UPDATE | DELETE
    row_pk = Column(String(128), nullable=False)
    payload_json = Column(JSON, nullable=True)  # full row snapshot for INSERT/UPDATE
    row_updated_at = Column(String(64), nullable=True)
    status = Column(String(24), nullable=False, default="PENDING")  # PENDING | APPLIED | FAILED | CONFLICT
    attempts = Column(Integer, nullable=False, default=0)
    last_error = Column(Text, nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    applied_at = Column(DateTime(timezone=True), nullable=True)


class ReplicationCheckpoint(Base):
    """Durable replication progress checkpoint per peer direction."""

    __tablename__ = "replication_checkpoints"

    peer_name = Column(String(64), primary_key=True)  # primary_to_secondary | secondary_to_primary
    last_applied_outbox_id = Column(Integer, nullable=False, default=0)
    last_applied_event_id = Column(String(64), nullable=True)
    last_applied_at = Column(DateTime(timezone=True), nullable=True)
    last_lag_ms = Column(Integer, nullable=True)
    last_error = Column(Text, nullable=True)
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False)


class ReplicationConflict(Base):
    """Audit ledger for conflicts detected during secondary-to-primary failback."""

    __tablename__ = "replication_conflicts"

    id = Column(Integer, primary_key=True, autoincrement=True)
    event_id = Column(String(64), nullable=False, index=True)
    table_name = Column(String(128), nullable=False)
    row_pk = Column(String(128), nullable=False)
    operation = Column(String(16), nullable=False)
    source_payload = Column(JSON, nullable=True)
    target_payload = Column(JSON, nullable=True)
    resolution = Column(String(64), nullable=False)  # SECONDARY_WINS | PRIMARY_WINS | UNRESOLVED
    reason = Column(Text, nullable=True)
    resolved_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
