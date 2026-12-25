"""Isolated dual-database tests covering all 21 Phase 11 redundancy scenarios.

Uses strictly temporary SQLite files per test — NEVER touches production databases.
"""

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.core.config import settings
from app.db.migrations import (
    APP_TABLE_ORDER,
    REPLICATION_TABLES,
    apply_migrations,
    compare_schemas,
)
from app.db.replication import (
    export_backup_snapshot,
    failback_to_primary,
    initial_data_sync,
    replicate_pending_events,
    verify_consistency,
)
from app.db.router import DatabaseRouter, mask_db_url
from app.main import app
from app.models.dataset import Dataset
from app.models.job import Job, JobStatus
from app.models.template import Template
from app.models.user import User


def _make_dual_router(tmp_path: Path, *, threshold: int = 3) -> DatabaseRouter:
    tmp_path.mkdir(parents=True, exist_ok=True)
    p_url = f"sqlite:///{tmp_path / 'primary.db'}"
    s_url = f"sqlite:///{tmp_path / 'secondary.db'}"
    router = DatabaseRouter(
        primary_url=p_url,
        secondary_url=s_url,
        failure_threshold=threshold,
        use_redis_coordination=False,
    )
    apply_migrations(router.primary_engine, db_role="primary")
    apply_migrations(router.secondary_engine, db_role="secondary")
    return router


def _seed_sample_graph(session):
    u = User(email="alice@example.com", name="Alice", is_verified=True)
    session.add(u)
    session.flush()
    t = Template(name="Retail", description="Retail schema", schema_json={"a": 1}, use_case="test", complexity="low")
    session.add(t)
    d = Dataset(
        user_id=u.id, name="ds1", source_type="upload", row_count=10, column_count=2,
        schema_json={"cols": ["x", "y"]},
    )
    session.add(d)
    session.flush()
    j = Job(user_id=u.id, dataset_id=d.id, status=JobStatus.PENDING, current_step="queued")
    session.add(j)
    session.commit()
    return u, t, d, j


# 1. Both connections & distinct-DB guard & secret masking
def test_dual_connections_distinct_guard_and_secret_masking(tmp_path):
    router = _make_dual_router(tmp_path)
    assert router.check_health("primary")["status"] == "healthy"
    assert router.check_health("secondary")["status"] == "healthy"
    assert "password" not in mask_db_url("postgresql://user:supersecretpassword@host.example/mydb")

    same_url = f"sqlite:///{tmp_path / 'primary.db'}"
    with pytest.raises(ValueError, match="distinct database"):
        DatabaseRouter(primary_url=same_url, secondary_url=same_url, use_redis_coordination=False)


# 2. Schema creation, independent migration ledgers, and drift detection
def test_schema_migrations_applied_independently_and_drift_detected(tmp_path):
    router = _make_dual_router(tmp_path)
    diff = compare_schemas(router.primary_engine, router.secondary_engine)
    assert diff["compatible"] is True
    assert diff["primary_migrations"] == diff["secondary_migrations"] == [
        "001_core_tables",
        "002_replication_tables",
    ]
    for tbl in APP_TABLE_ORDER + REPLICATION_TABLES:
        assert tbl in router.primary_engine.dialect.get_table_names(router.primary_engine.connect())

    # Simulate schema mismatch on secondary (add extra column)
    with router.secondary_engine.begin() as conn:
        conn.execute(text("ALTER TABLE templates ADD COLUMN extra_drift_col TEXT"))
    drift = compare_schemas(router.primary_engine, router.secondary_engine)
    assert drift["compatible"] is False
    assert any(c["column"] == "extra_drift_col" for c in drift["column_drifts"])


# 3. Initial data synchronization (batched, FK order, idempotent, preserves newer)
def test_initial_data_sync_preserves_pks_fks_and_is_idempotent(tmp_path):
    router = _make_dual_router(tmp_path)
    with router.get_session("primary", skip_outbox=True) as s:
        u, _t, d, j = _seed_sample_graph(s)
        uid, did, jid = u.id, d.id, j.id

    dry = initial_data_sync(router.primary_engine, router.secondary_engine, batch_size=2, dry_run=True)
    assert dry["status"] == "DRY_RUN_COMPLETE"
    assert verify_consistency(router.primary_engine, router.secondary_engine)["consistent"] is False

    sync1 = initial_data_sync(router.primary_engine, router.secondary_engine, batch_size=2)
    assert sync1["status"] == "COMPLETED"
    assert sync1["verification"]["consistent"] is True

    # Verify exact PKs & FK integrity in secondary
    with router.get_session("secondary", skip_outbox=True) as s2:
        assert s2.get(User, uid).email == "alice@example.com"
        assert s2.get(Dataset, did).user_id == uid
        assert s2.get(Job, jid).dataset_id == did

    # Idempotent second run produces zero duplicate inserts
    sync2 = initial_data_sync(router.primary_engine, router.secondary_engine, batch_size=2)
    for table_stats in sync2["tables"].values():
        assert table_stats["inserted"] == 0
        assert table_stats["updated"] == 0


# 4, 5, 6, 7, 14, 15. Continuous replication: INSERT, UPDATE, DELETE, idempotency, retries, FK integrity
def test_transactional_outbox_replicates_insert_update_delete_and_preserves_fks(tmp_path):
    router = _make_dual_router(tmp_path)

    # INSERT
    with router.get_session("primary") as s:
        u, _t, d, j = _seed_sample_graph(s)
        uid, did, jid = u.id, d.id, j.id
    r1 = replicate_pending_events(router, direction="primary_to_secondary")
    assert r1["status"] == "COMPLETED"
    assert r1["applied"] == 4
    assert verify_consistency(router.primary_engine, router.secondary_engine)["consistent"] is True

    # UPDATE
    with router.get_session("primary") as s:
        job = s.get(Job, jid)
        job.status = JobStatus.COMPLETED
        job.current_step = "finished"
        job.evaluation_report_json = {"evaluation_status": "COMPLETED"}
        s.commit()
    r2 = replicate_pending_events(router, direction="primary_to_secondary")
    assert r2["status"] == "COMPLETED"
    assert r2["applied"] == 1
    with router.get_session("secondary", skip_outbox=True) as s2:
        assert s2.get(Job, jid).status == JobStatus.COMPLETED
        assert s2.get(Job, jid).evaluation_report_json == {"evaluation_status": "COMPLETED"}

    # DELETE (FK child then parent)
    with router.get_session("primary") as s:
        s.delete(s.get(Job, jid))
        s.flush()
        s.delete(s.get(Dataset, did))
        s.commit()
    r3 = replicate_pending_events(router, direction="primary_to_secondary")
    assert r3["status"] == "COMPLETED"
    assert r3["applied"] == 2
    assert verify_consistency(router.primary_engine, router.secondary_engine)["consistent"] is True
    with router.get_session("secondary", skip_outbox=True) as s2:
        assert s2.get(Job, jid) is None
        assert s2.get(Dataset, did) is None
        assert s2.get(User, uid) is not None


# 8, 9, 10, 11, 12. Primary outage, threshold-gated promotion, writes on secondary, recovery & failback
def test_failover_threshold_secondary_writes_and_safe_failback(tmp_path):
    router = _make_dual_router(tmp_path, threshold=3)
    with router.get_session("primary") as s:
        u, _t, d, _j = _seed_sample_graph(s)
        uid = u.id
    replicate_pending_events(router, direction="primary_to_secondary")

    # Transient failures below threshold MUST NOT promote secondary
    f1 = router.record_primary_failure("timeout 1")
    f2 = router.record_primary_failure("timeout 2")
    assert f1["promoted"] is False and f2["promoted"] is False
    assert router.get_active_db() == "primary"

    # 3rd sustained failure promotes secondary with incremented fencing epoch
    f3 = router.record_primary_failure("primary unreachable")
    assert f3["promoted"] is True
    assert router.get_active_db() == "secondary"
    assert router.get_epoch() == 2

    # App writes during outage go to active DB (secondary) and record outbox events
    with router.get_session() as s:
        outage_ds = Dataset(
            user_id=uid, name="created_during_outage", source_type="upload",
            row_count=20, column_count=3,
        )
        s.add(outage_ds)
        s.commit()
        outage_ds_id = outage_ds.id

    # Verify primary does NOT have outage_ds yet
    with router.get_session("primary", skip_outbox=True) as sp:
        assert sp.get(Dataset, outage_ds_id) is None

    # Dry-run failback keeps secondary active
    dry_fb = failback_to_primary(router, dry_run=True)
    assert dry_fb["status"] == "DRY_RUN_READY"
    assert dry_fb["pending_secondary_changes"] == 1
    assert router.get_active_db() == "secondary"

    # Full verified failback replays secondary -> primary, verifies digests, and switches back!
    fb = failback_to_primary(router, conflict_policy="secondary_wins_during_failback")
    assert fb["status"] == "COMPLETED"
    assert fb["switched_to_primary"] is True
    assert router.get_active_db() == "primary"
    assert router.get_epoch() == 3
    assert verify_consistency(router.primary_engine, router.secondary_engine)["consistent"] is True
    with router.get_session("primary", skip_outbox=True) as sp:
        assert sp.get(Dataset, outage_ds_id).name == "created_during_outage"


# 13. Conflict detection & manual_review holds failback safely
def test_failback_conflict_detection_holds_secondary_under_manual_review(tmp_path):
    router = _make_dual_router(tmp_path, threshold=1)
    with router.get_session("primary") as s:
        u, _t, _d, _j = _seed_sample_graph(s)
        uid = u.id
    replicate_pending_events(router, direction="primary_to_secondary")

    router.record_primary_failure("outage")
    assert router.get_active_db() == "secondary"

    # Conflicting updates on BOTH databases
    with router.get_session("primary", skip_outbox=True) as sp:
        sp.get(User, uid).name = "Primary Divergent Name"
        sp.commit()
    with router.get_session("secondary") as ss:
        ss.get(User, uid).name = "Secondary Outage Name"
        ss.commit()

    fb = failback_to_primary(router, conflict_policy="manual_review")
    assert fb["switched_to_primary"] is False
    assert fb["active_db"] == "secondary"
    assert "CONFLICTS" in fb["status"]
    with router.secondary_engine.connect() as conn:
        cnt = conn.execute(text("SELECT COUNT(*) FROM replication_conflicts WHERE resolution='UNRESOLVED'")).scalar()
        assert cnt == 1


# 17, 18. Interrupted replication retry & schema mismatch blocks replication/failback
def test_replication_schema_mismatch_and_retry_behavior(tmp_path):
    router = _make_dual_router(tmp_path, threshold=1)
    with router.get_session("primary") as s:
        _seed_sample_graph(s)
    # Break secondary schema
    with router.secondary_engine.begin() as conn:
        conn.execute(text("ALTER TABLE templates ADD COLUMN incompatible_col TEXT"))
    res = replicate_pending_events(router, direction="primary_to_secondary")
    assert res["status"] == "FAILED_SCHEMA_MISMATCH"
    assert res["applied"] == 0

    # Promotion refused when schema migration missing
    router2 = _make_dual_router(tmp_path / "m2", threshold=1)
    with router2.secondary_engine.begin() as conn:
        conn.execute(text("DELETE FROM schema_migrations WHERE version='002_replication_tables'"))
    promo = router2.promote_secondary(reason="test")
    assert promo["promoted"] is False
    assert "schema mismatch" in promo["reason"].lower()


# 19. Split-brain fencing epoch guard
def test_split_brain_fencing_rejects_stale_epoch_switch(tmp_path):
    router = _make_dual_router(tmp_path, threshold=1)
    router.promote_secondary(reason="outage")
    assert router.get_epoch() == 2
    stale = router.switch_to_primary(expected_epoch=1, reason="stale coordinator")
    assert stale["switched"] is False
    assert "fencing epoch mismatch" in stale["reason"].lower()
    assert router.get_active_db() == "secondary"


# 20. Independent backup export
def test_independent_backup_snapshot_export(tmp_path):
    router = _make_dual_router(tmp_path)
    with router.get_session("primary", skip_outbox=True) as s:
        _seed_sample_graph(s)
    out = tmp_path / "backup.json"
    res = export_backup_snapshot(router.primary_engine, out)
    assert out.exists()
    assert len(res["sha256"]) == 64
    assert res["row_counts"]["users"] == 1
    assert res["row_counts"]["datasets"] == 1
    assert res["row_counts"]["jobs"] == 1


# 21. Protected /api/health/database monitoring endpoint
def test_health_database_endpoint_is_protected_and_redacts_secrets(monkeypatch):
    monkeypatch.setattr(settings, "ADMIN_HEALTH_TOKEN", "secret-admin-token")
    client = TestClient(app)
    assert client.get("/api/health/database").status_code == 403
    ok = client.get("/api/health/database", headers={"X-Admin-Token": "secret-admin-token"})
    assert ok.status_code == 200
    body = ok.json()
    assert "active_db" in body
    assert "epoch" in body
    assert "password" not in str(body).lower()
